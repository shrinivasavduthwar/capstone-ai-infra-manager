"""Night 3 forecasting (trace replay, predictable demand): choose on validation, test ONCE.

Data: ml/data/collection_night3.csv (15 s, 2,881 rows from trace_start). Row i = schedule step i:
compressed day = i // 240, position in the day = (i % 240) / 240. The models forecast the
MEASURED request rate (what the agents see); with WAIT_MODE=throughput served ~= offered (checked
against Locust's target lines, below). The offered schedule is used for that check only.

Splits (whole compressed days): train days 0-7 (2026-11-02..09), val days 8-9 (11-10, 11-11),
test days 10-11 (11-12, 11-13). A window belongs to the split of its 40 target steps; its 120-step
input may reach back into earlier days (past data only, no targets of another split).

Models: last_value, moving_average (5 min), linear_trend (10 min), seasonal_naive (the value one
compressed day = 240 steps earlier, for every future step), and two LSTM variants, both residual
(predict the change from the current value), with time of day (sin/cos of the position):
  lstm_tod           inputs per step: request_rate, cpu_cores, p95, server CPU, sin, cos
  lstm_tod_seasonal  + the seasonal values for the 40 future steps fed to the output layer
Each variant x 3 seeds; the variant and seed with the lowest VALIDATION request-rate MAE wins.

Early warning: thresholds = measured server capacity for 2, 3, 4 pods (105.9, 157.3, 225.8 req/s;
replicas were fixed at 8, so "current capacity" is never crossed). At origins below a threshold:
alarm = forecast max over the next 10 min >= threshold; truth = actual max >= threshold.
Flash sale (12:30 trace time = step 125 of each day, +90 req/s): at each origin in the 10 min before
its start, does the forecast show a rise of >= 45 req/s (half the extra) above the current value
inside the horizon? lead = how long before the start that first happens (and stays so until the start).

    python -m ml.forecast_night3 select     # train + validation only; saves the chosen model
    python -m ml.forecast_night3 test       # the chosen model + baselines on test, ONCE
    python -m ml.forecast_night3 margins    # per-step VALIDATION MAE (live error margin)
    python -m ml.forecast_night3 predict [seasonal_naive]   # live forecast (used by the agent loop)
"""
import json
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import torch
from torch import nn

from ml import dataset

ROOT = dataset.ROOT
CSV = ROOT / "ml" / "data" / "collection_night3.csv"
TRACE = ROOT / "experiments" / "traces" / "night3_trace.json"
SELECT_JSON = ROOT / "experiments" / "results" / "night3_forecast_select.json"
TEST_JSON = ROOT / "experiments" / "results" / "night3_forecast_test.json"
MODEL_PT = ROOT / "ml" / "models" / "forecast_night3.pt"
DAY, N_IN, N_OUT = 240, 120, 40
SPLIT_DAYS = {"train": range(0, 8), "val": range(8, 10), "test": range(10, 12)}
BASE = ["request_rate", "cpu_cores", "p95_latency", "node_cpu_busy"]
THRESHOLDS = {"2 pods": 105.89, "3 pods": 157.27, "4 pods": 225.79}
FLASH_STEP, FLASH_RISE = 125, 45.0
SEEDS = (7, 11, 23)


def load() -> pd.DataFrame:
    df = pd.read_csv(CSV).reset_index(drop=True)
    num = df.select_dtypes("number").columns
    df[num] = df[num].ffill().bfill()
    df["p95_latency"] = df["p95_latency"].clip(upper=2.0)
    df["step"] = np.arange(len(df))
    df["day"] = df["step"] // DAY
    pos = (df["step"] % DAY) / DAY
    df["sin"], df["cos"] = np.sin(2 * np.pi * pos), np.cos(2 * np.pi * pos)
    tr = json.loads(TRACE.read_text())
    n = min(len(df), len(tr["target_rps"]))
    df["offered"] = np.nan
    df.loc[: n - 1, "offered"] = tr["target_rps"][:n]
    return df


def origins(df, split):
    """Last input index t of each window whose targets t+1..t+40 are all in `split`'s days."""
    days = set(SPLIT_DAYS[split])
    out = []
    for t in range(max(N_IN - 1, DAY + N_OUT - 1 if split != "train" else N_IN - 1), len(df) - N_OUT):
        if all((t + h) // DAY in days for h in (1, N_OUT)):
            out.append(t)
    return np.array(out)


FEATS = BASE + ["sin", "cos"]


def windows(df, ts):
    X = df[FEATS].to_numpy(np.float32)
    y = df["request_rate"].to_numpy(np.float32)
    xi = ts[:, None] - N_IN + 1 + np.arange(N_IN)
    yi = ts[:, None] + 1 + np.arange(N_OUT)
    seas = np.where(yi - DAY >= 0, y[np.clip(yi - DAY, 0, None)], y[ts][:, None])
    return X[xi], y[yi], seas


# ---------------- baselines ----------------

def baselines(x, seas):
    r = x[:, :, 0]
    last = np.repeat(r[:, -1:], N_OUT, 1)
    ma = np.repeat(r[:, -20:].mean(1, keepdims=True), N_OUT, 1)
    t = np.arange(40, dtype=np.float32) - 19.5
    slope = (r[:, -40:] * t).sum(1) / (t ** 2).sum()
    lvl = r[:, -40:].mean(1) + slope * 19.5
    lt = np.maximum(0, lvl[:, None] + slope[:, None] * np.arange(1, N_OUT + 1))
    return {"last_value": last, "moving_average": ma, "linear_trend": lt, "seasonal_naive": seas}


# ---------------- LSTM ----------------

class Net(nn.Module):
    def __init__(self, seasonal: bool, n_feat=len(FEATS), hidden=64):
        super().__init__()
        self.seasonal = seasonal
        self.lstm = nn.LSTM(n_feat, hidden, num_layers=2, batch_first=True, dropout=0.2)
        self.head = nn.Linear(hidden + (N_OUT if seasonal else 0), N_OUT)

    def forward(self, x, s):
        h = self.lstm(x)[0][:, -1]
        return self.head(torch.cat([h, s], 1) if self.seasonal else h)


def fit(df, seasonal, seed, epochs=60, patience=8):
    torch.manual_seed(seed)
    np.random.seed(seed)
    xtr, ytr, str_ = windows(df, origins(df, "train"))
    xva, yva, sva = windows(df, origins(df, "val"))
    mu, sd = xtr.reshape(-1, xtr.shape[-1]).mean(0), xtr.reshape(-1, xtr.shape[-1]).std(0) + 1e-6
    lt, lv = xtr[:, -1, 0:1], xva[:, -1, 0:1]
    rs = float((ytr - lt).std()) + 1e-6
    prep = lambda x, s, last: (torch.from_numpy((x - mu) / sd), torch.from_numpy((s - last) / rs))
    Xtr, Str = prep(xtr, str_, lt)
    Xva, Sva = prep(xva, sva, lv)
    Ytr = torch.from_numpy((ytr - lt) / rs)
    net = Net(seasonal)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
    best, state, bad = 1e18, None, 0
    for ep in range(epochs):
        net.train()
        perm = torch.randperm(len(Xtr))
        for i in range(0, len(perm), 64):
            b = perm[i:i + 64]
            opt.zero_grad()
            loss = nn.functional.mse_loss(net(Xtr[b], Str[b]), Ytr[b])
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()
        net.eval()
        with torch.no_grad():
            pred = net(Xva, Sva).numpy() * rs + lv
        mae = float(np.abs(pred - yva).mean())
        if mae < best - 1e-3:
            best, state, bad = mae, {k: v.clone() for k, v in net.state_dict().items()}, 0
        else:
            bad += 1
            if bad >= patience:
                break
    net.load_state_dict(state)
    return net, {"mu": mu.tolist(), "sd": sd.tolist(), "rs": rs, "seasonal": seasonal, "seed": seed,
                 "epochs": ep + 1, "val_mae": round(best, 3)}


def predict(net, meta, x, seas):
    mu, sd, rs = np.array(meta["mu"], np.float32), np.array(meta["sd"], np.float32), meta["rs"]
    last = x[:, -1, 0:1]
    with torch.no_grad():
        p = net(torch.from_numpy((x - mu) / sd), torch.from_numpy((seas - last) / rs)).numpy()
    return np.maximum(0, p * rs + last)


# ---------------- metrics ----------------

def errors(p, y):
    e = p - y
    return {"mae": round(float(np.abs(e).mean()), 2), "rmse": round(float(np.sqrt((e ** 2).mean())), 2),
            "mae_at_10min": round(float(np.abs(e[:, -1]).mean()), 2)}


def early_warning(p, y, cur, ts):
    out = {}
    tot = {"tp": 0, "fp": 0, "fn": 0, "leads": [], "onsets": 0, "warned": 0}
    for name, thr in THRESHOLDS.items():
        below = cur < thr
        truth, alarm = y.max(1) >= thr, p.max(1) >= thr
        tp, fp, fn = int((alarm & truth & below).sum()), int((alarm & ~truth & below).sum()), int((~alarm & truth & below).sum())
        # onsets: actual crosses the threshold after >= 2 min below it
        series = np.concatenate([cur, y[-1, :]])          # actual values at origins (consecutive)
        leads, onsets = [], 0
        pos = {int(t): k for k, t in enumerate(ts)}
        for k in range(8, len(cur)):
            if cur[k] >= thr and (cur[k - 8:k] < thr).all() and ts[k] - ts[k - 8] == 8:
                onsets += 1
                first = next((j for j in range(max(0, k - N_OUT), k) if alarm[j] and below[j]
                              and all(alarm[m] for m in range(j, k))), None)
                if first is not None:
                    leads.append((k - first) * 15)
        out[name] = {"precision": round(tp / (tp + fp), 3) if tp + fp else None,
                     "recall": round(tp / (tp + fn), 3) if tp + fn else None, "tp": tp, "fp": fp, "fn": fn,
                     "onsets": onsets, "onsets_warned": len(leads),
                     "mean_lead_s": round(float(np.mean(leads)), 1) if leads else None}
        tot["tp"] += tp; tot["fp"] += fp; tot["fn"] += fn; tot["leads"] += leads
        tot["onsets"] += onsets; tot["warned"] += len(leads)
    out["all thresholds"] = {"precision": round(tot["tp"] / (tot["tp"] + tot["fp"]), 3) if tot["tp"] + tot["fp"] else None,
                             "recall": round(tot["tp"] / (tot["tp"] + tot["fn"]), 3) if tot["tp"] + tot["fn"] else None,
                             "onsets": tot["onsets"], "onsets_warned": tot["warned"],
                             "mean_lead_s": round(float(np.mean(tot["leads"])), 1) if tot["leads"] else None}
    return out


def flash(p, y, cur, ts, split):
    """Per flash sale in the split: lead time of the first (and then continuous) warning of a
    >= 45 req/s rise, and forecast vs actual peak 5 min before the start."""
    res = []
    pos = {int(t): k for k, t in enumerate(ts)}
    for d in SPLIT_DAYS[split]:
        start = d * DAY + FLASH_STEP
        ks = [pos.get(start - j) for j in range(N_OUT, 0, -1)]      # origins 40..1 steps before
        rises = [bool(k is not None and p[k].max() - cur[k] >= FLASH_RISE) for k in ks]
        lead = None
        for i in range(len(rises)):
            if all(rises[i:]):
                lead = (N_OUT - i) * 15
                break
        k5 = pos.get(start - 20)
        res.append({"day": d, "lead_s": lead,
                    "forecast_peak_5min_before": round(float(p[k5].max()), 1) if k5 is not None else None,
                    "actual_peak": round(float(y[k5].max()), 1) if k5 is not None else None,
                    "value_5min_before": round(float(cur[k5]), 1) if k5 is not None else None})
    return res


def evaluate(df, split, models):
    ts = origins(df, split)
    x, y, seas = windows(df, ts)
    cur = x[:, -1, 0]
    preds = {**baselines(x, seas), **{k: f(x, seas) for k, f in models.items()}}
    return {name: {"errors": errors(p, y), "early_warning": early_warning(p, y, cur, ts),
                   "flash_sale": flash(p, y, cur, ts, split)} for name, p in preds.items()} | \
           {"_windows": int(len(ts))}


def served_vs_offered(df):
    d = df.dropna(subset=["offered"])
    lag = min(range(0, 9), key=lambda k: float(np.abs(d["request_rate"].iloc[k:].to_numpy() -
                                                      d["offered"].iloc[:len(d) - k].to_numpy()).mean()))
    m = d["request_rate"].iloc[lag:].to_numpy(), d["offered"].iloc[:len(d) - lag].to_numpy()
    return {"best_lag_steps": lag, "mae": round(float(np.abs(m[0] - m[1]).mean()), 2),
            "mean_served": round(float(m[0].mean()), 2), "mean_offered": round(float(m[1].mean()), 2),
            "served_over_offered": round(float(m[0].sum() / m[1].sum()), 4)}


def select():
    df = load()
    t0, runs = time.time(), []
    best = None
    for seasonal in (False, True):
        for seed in SEEDS:
            net, meta = fit(df, seasonal, seed)
            runs.append({k: meta[k] for k in ("seasonal", "seed", "epochs", "val_mae")})
            print(runs[-1], flush=True)
            if best is None or meta["val_mae"] < best[1]["val_mae"]:
                best = (net, meta)
    net, meta = best
    name = "lstm_tod_seasonal" if meta["seasonal"] else "lstm_tod"
    val = evaluate(df, "val", {name: lambda x, s: predict(net, meta, x, s)})
    MODEL_PT.parent.mkdir(parents=True, exist_ok=True)
    torch.save({"state": net.state_dict(), "meta": meta}, MODEL_PT)
    out = {"chosen": {"model": name, **{k: meta[k] for k in ("seed", "epochs", "val_mae")}},
           "candidates": runs, "train_seconds": round(time.time() - t0, 1),
           "windows": {s: int(len(origins(df, s))) for s in SPLIT_DAYS},
           "served_vs_offered": served_vs_offered(df), "val": val,
           "selected_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    SELECT_JSON.write_text(json.dumps(out, indent=1))
    show("VALIDATION", val)
    print("chosen:", out["chosen"], "| served vs offered:", out["served_vs_offered"])


def test():
    if TEST_JSON.exists():
        sys.exit(f"{TEST_JSON} exists: the test set was already used once")
    df = load()
    ck = torch.load(MODEL_PT, weights_only=False)
    net = Net(ck["meta"]["seasonal"])
    net.load_state_dict(ck["state"])
    net.eval()
    name = json.loads(SELECT_JSON.read_text())["chosen"]["model"]
    res = evaluate(df, "test", {name: lambda x, s: predict(net, ck["meta"], x, s)})
    TEST_JSON.write_text(json.dumps({"model": name, "tested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     "test": res}, indent=1))
    show("TEST", res)


# ---------------- live (used by the agent loop) ----------------

MARGINS_JSON = ROOT / "experiments" / "results" / "night3_forecast_margins.json"
MIN_DAY_MEAN_RPS = 10.0      # Night 3 training data: 17-302 req/s, daily means 112-135


def margins():
    """Per-step VALIDATION MAE of the chosen LSTM and of seasonal naive (no test data), used live
    as the error margin: conservative demand = forecast peak - MAE at that step."""
    df = load()
    ck = torch.load(MODEL_PT, weights_only=False)
    net = Net(ck["meta"]["seasonal"])
    net.load_state_dict(ck["state"])
    net.eval()
    x, y, seas = windows(df, origins(df, "val"))
    out = {"lstm_night3": np.abs(predict(net, ck["meta"], x, seas) - y).mean(0),
           "seasonal_naive": np.abs(seas - y).mean(0)}
    MARGINS_JSON.write_text(json.dumps({"split": "val (days 8-9)", "unit": "req/s",
                                        **{k: [round(float(v), 3) for v in a] for k, a in out.items()}}, indent=1))
    print({k: (round(float(a[0]), 2), round(float(a[-1]), 2)) for k, a in out.items()})


def fetch_history(end, steps):
    """Last `steps` samples (15 s) of the model inputs from Prometheus (read-only)."""
    from datetime import timedelta
    from core.metrics import QUERIES, _query_range
    start = end - timedelta(seconds=15 * (steps - 1))
    cols = {f: _query_range(QUERIES[f], start, end, 15) for f in BASE}
    stamps = sorted(set().union(*cols.values()))
    return pd.DataFrame([{"timestamp": t, **{f: cols[f].get(t) for f in BASE}} for t in stamps])


def trust_check(rr: np.ndarray, X: np.ndarray, pred_fn, margins, day: int = DAY) -> dict:
    """Is the forecaster right NOW? Two checks on the last N_OUT steps (10 min), past data only:

    error_ratio  backtest: the same model, run as of 10 min ago, against what then happened; its MAE divided
                 by the mean validation MAE (the live margin). High = the model is currently wrong.
    pattern_dev  mean |last 10 min - the same 10 min one compressed day earlier| / max(10, recent level).
                 High = demand is not following the daily pattern the model (seasonal input) relies on.

    rr: request rate, X: model input features (FEATS), both 15-s steps ending NOW, length >= day + N_OUT."""
    n = len(rr)
    if n < day + N_OUT or n < N_IN + N_OUT:
        return {"trusted": False, "why_untrusted": f"not enough history to check the recent forecast error "
                                                   f"({n} of {day + N_OUT} samples)"}
    t0 = n - 1 - N_OUT                                         # "now" 10 min ago
    x0 = X[t0 - N_IN + 1: t0 + 1][None].astype(np.float32)
    seas0 = rr[t0 + 1 - day: t0 + 1 - day + N_OUT][None].astype(np.float32)
    pred0 = np.asarray(pred_fn(x0, seas0))[0]
    actual = rr[t0 + 1:]
    err = float(np.abs(pred0 - actual).mean())
    ratio = err / float(np.mean(margins))
    recent, ago = rr[-N_OUT:], rr[-N_OUT - day: -day]
    dev = float(np.abs(recent - ago).mean() / max(10.0, float(recent.mean())))
    return {"backtest_mae": round(err, 2), "error_ratio": round(ratio, 2), "pattern_dev": round(dev, 3)}


def judge_trust(t: dict, max_ratio: float, max_dev: float) -> dict:
    if "error_ratio" not in t:
        return t
    why = []
    if t["error_ratio"] > max_ratio:
        why.append(f"recent forecast error {t['backtest_mae']:.1f} req/s = {t['error_ratio']:.1f}x the validation "
                   f"MAE (limit {max_ratio:g}x)")
    if t["pattern_dev"] > max_dev:
        why.append(f"demand is not following the daily pattern (deviation {t['pattern_dev']:.0%} from the same "
                   f"time one day earlier, limit {max_dev:.0%})")
    return {**t, "trusted": not why, "why_untrusted": "; ".join(why) or None}


def predict_live(now: datetime | None = None, fetch=fetch_history, model: str | None = None,
                 loader=None) -> dict:
    """Forecast the next 10 min from Prometheus. Needs ONE compressed day of history (240
    samples): the seasonal input and seasonal naive use the value one day earlier. Less history
    -> usable=False, why="... reactive only" (the decision agent then scales on current demand)."""
    from core.config import settings
    model = model or settings.forecaster
    day_s, origin = settings.forecast_day_seconds, settings.forecast_day_origin_epoch
    day = int(day_s // 15)
    end = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    hist = fetch(end, day + N_OUT)              # + 10 min: the trust check backtests the model 10 min ago
    out = {"model": model, "made_at": end.isoformat(), "horizon_s": N_OUT * 15, "history_points": len(hist),
           "history_needed": day}
    vals = hist.dropna(subset=["request_rate"]) if len(hist) else hist
    span = float(vals["timestamp"].iloc[-1] - vals["timestamp"].iloc[0]) if len(vals) > 1 else 0.0
    if len(vals) < 0.95 * day or span < (day - 1) * 15 * 0.95:
        return {**out, "usable": False,
                "why": f"less than one compressed day of history ({len(vals)} of {day} samples, "
                       f"{span / 60:.0f} of {day_s / 60:.0f} min): no forecast, reactive only"}
    if end.timestamp() - float(vals["timestamp"].iloc[-1]) > 60:
        return {**out, "usable": False, "why": "data not fresh: no forecast, reactive only"}
    day_mean = float(vals["request_rate"].astype(float).mean())
    if day_mean < MIN_DAY_MEAN_RPS:
        # Night 3 trained on 17-302 req/s; on an idle hour the LSTM still draws its learned daily
        # shape (measured 2026-11-18: 70 req/s peak forecast from 0 req/s) -> no forecast.
        return {**out, "usable": False,
                "why": f"past day's demand {day_mean:.1f} req/s is below the range the model was trained on "
                       f"(>= {MIN_DAY_MEAN_RPS:g}): no forecast, reactive only"}
    hf = hist.sort_values("timestamp").reset_index(drop=True)
    hf[BASE] = hf[BASE].astype(float).ffill().bfill().fillna(0.0)  # e.g. no p95 when there is no traffic
    hf["p95_latency"] = hf["p95_latency"].clip(upper=2.0)
    pos = ((hf["timestamp"] - origin) % day_s) / day_s
    hf["sin"], hf["cos"] = np.sin(2 * np.pi * pos), np.cos(2 * np.pi * pos)
    h = hf.tail(day).reset_index(drop=True)
    seas = h["request_rate"].to_numpy(np.float32)[:N_OUT][None, :]          # one day before t+1..t+40
    x = h[FEATS].to_numpy(np.float32)[-N_IN:][None, :]
    if model == "seasonal_naive":
        pred_fn = lambda xx, ss: ss                                         # noqa: E731
    elif model == "lstm_demand_only":                                       # candidate c2
        from ml import forecast_demand_only as fdo
        net, meta = (loader or fdo.load_model)()
        pred_fn = fdo.pred_fn(net, meta)
    else:
        net, meta = (loader or load_model)()
        pred_fn = lambda xx, ss: predict(net, meta, xx, ss)                 # noqa: E731
    pred = np.asarray(pred_fn(x, seas))[0]
    if not np.isfinite(pred).all():
        return {**out, "usable": False, "why": "forecast not finite: no forecast, reactive only"}
    if model == "lstm_demand_only":
        from ml import forecast_demand_only as fdo
        m = fdo.margins()                                                   # c2: its own validation margins
    else:
        m = json.loads(MARGINS_JSON.read_text())[model]
    k = int(pred.argmax())
    rps_now = float(x[0, -1, 0])
    # contiguous recent history only (a gap would shift the "one day earlier" alignment)
    steps = hf["timestamp"].diff().iloc[-(day + N_OUT) + 1:] if len(hf) >= day + N_OUT else None
    if steps is None or (steps > 20).any():
        trust = {"trusted": False, "why_untrusted": "not enough contiguous history to check the recent forecast "
                                                    f"error ({len(hf)} of {day + N_OUT} samples)"}
    else:
        tail = hf.tail(day + N_OUT)
        trust = judge_trust(trust_check(tail["request_rate"].to_numpy(np.float32), tail[FEATS].to_numpy(np.float32),
                                        pred_fn, m, day),
                            *settings.forecast_trust_thresholds[model])
    return {**out, "usable": True, "rps": [round(float(v), 2) for v in pred], "rps_now": round(rps_now, 2),
            "rps_peak": round(float(pred[k]), 2), "peak_in_s": (k + 1) * 15, "val_mae_at_peak": m[k],
            "demand_peak_conservative": round(max(0.0, float(pred[k]) - m[k]), 2),
            "complete": True, "fresh": True, **trust}


TRUST_JSON = ROOT / "experiments" / "results" / "forecast_trust_calibration.json"


def trust_stats(df: pd.DataFrame, ts, pred_fn, margins) -> pd.DataFrame:
    """trust_check at every origin t (t = "now") of a recorded run, past data only."""
    rr, X = df["request_rate"].to_numpy(np.float32), df[FEATS].to_numpy(np.float32)
    rows = []
    for t in ts:
        if t + 1 < DAY + N_OUT:
            continue
        r = trust_check(rr[: t + 1], X[: t + 1], pred_fn, margins)
        rows.append({"t": int(t), **r})
    return pd.DataFrame(rows)


def trust_calibrate():
    """Choose the trust-gate thresholds PER MODEL on Night 3 VALIDATION days (8-9) only: the 99th percentile of
    each statistic there, rounded up, so the gate keeps the forecast on ~99 % of normal validation origins. Train
    days are reported for reference. Nothing else (test days, Night 4, Day 7 live data) is used to choose."""
    df = load()
    net, meta = load_model()
    fns = {"lstm_night3": lambda x, s: predict(net, meta, x, s), "seasonal_naive": lambda x, s: s}
    out = {}
    for model, pred_fn in fns.items():
        m = json.loads(MARGINS_JSON.read_text())[model]
        res = {}
        for split in ("train", "val"):
            st = trust_stats(df, origins(df, split), pred_fn, m)
            res[split] = {"origins": len(st),
                          **{f"{c}_p{q}": round(float(np.percentile(st[c], q)), 3)
                             for c in ("error_ratio", "pattern_dev") for q in (50, 90, 95, 99)},
                          **{f"{c}_max": round(float(st[c].max()), 3) for c in ("error_ratio", "pattern_dev")}}
        v = res["val"]
        res["chosen"] = {"max_error_ratio": float(np.ceil(v["error_ratio_p99"] * 10) / 10),
                         "max_pattern_dev": float(np.ceil(v["pattern_dev_p99"] * 100) / 100),
                         "rule": "99th percentile on Night 3 validation days, rounded up"}
        out[model] = res
    TRUST_JSON.write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v["chosen"] for k, v in out.items()}, indent=1))


def load_model():
    ck = torch.load(MODEL_PT, weights_only=False)
    net = Net(ck["meta"]["seasonal"])
    net.load_state_dict(ck["state"])
    net.eval()
    return net, ck["meta"]


def show(title, res):
    print(f"== {title} ({res['_windows']} windows)")
    for name, r in res.items():
        if name.startswith("_"):
            continue
        e, w = r["errors"], r["early_warning"]["all thresholds"]
        fl = [f["lead_s"] for f in r["flash_sale"]]
        print(f"{name:18s} MAE {e['mae']:6.2f} RMSE {e['rmse']:6.2f} @10min {e['mae_at_10min']:6.2f} | "
              f"warn P {w['precision']} R {w['recall']} onsets {w['onsets_warned']}/{w['onsets']} lead {w['mean_lead_s']} | "
              f"flash lead s {fl}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "select"
    if cmd == "predict":
        print(json.dumps({k: v for k, v in predict_live(model=sys.argv[2] if len(sys.argv) > 2 else None).items()
                          if k != "rps"}, indent=1))
    else:
        {"select": select, "test": test, "margins": margins, "trust": trust_calibrate}[cmd]()
