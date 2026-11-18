"""ARCHIVED (Night 2 result, not used live since 2026-11-18; the live forecaster is
ml/forecast_night3.predict_live). Kept to reproduce day5_ml.md case 2.

Demand forecast 10 minutes ahead (40 steps of 15 s) from the last 30 minutes (120 steps).

Targets: request_rate (req/s) and cpu_cores (web pods). Models, all evaluated on the SAME test
windows (night2 22:00-04:24, see ml/dataset.py):
  last_value      the current value for every future step
  moving_average  mean of the last 5 minutes
  linear_trend    least-squares line over the last 10 minutes, extrapolated (extra baseline)
  lstm            PyTorch LSTM, CPU only (2 layers x 64, dropout 0.2, weight decay 1e-4; predicts the
                  CHANGE from the current value (v2; v1 predicted absolute values); inputs: request_rate, cpu_cores,
                  replicas_spec, p95_latency, node_cpu_busy; outputs 40 x 2 values)

Served vs offered load: under saturation the measured request_rate is the load the server SERVED
(closed-loop Locust users wait for each answer, so they send less when it is slow). The model
learns and predicts served load; errors are reported separately for saturated samples, and the
early-warning event uses the measured SLA capacity, which served load does reach under overload.

Early warning ("demand will exceed current capacity within 10 min"), evaluated only at moments
when demand is still below the capacity of the current replica count (CAPACITY_RPS, measured):
  alarm(t) = max forecast request_rate over the next 40 steps >= capacity(replicas_spec(t))
  truth(t) = max actual  request_rate over the next 40 steps >= capacity(replicas_spec(t))
  precision / recall over those moments; lead time = onset - first alarm in the 10 min before
  each onset (onset = first sample at/above capacity after >= 2 min below it).

    python -m ml.forecast train      # trains, evaluates, saves ml/models/forecast_lstm.pt + .json
    python -m ml.forecast eval       # evaluates the saved model again (writes the results JSON)
    python -m ml.forecast predict    # live: last 30 min from Prometheus -> forecast (read-only)
"""
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import torch
from torch import nn

from ml import dataset

N_IN, N_OUT = 120, 40
FEATURES = ["request_rate", "cpu_cores", "replicas_spec", "p95_latency", "node_cpu_busy"]
TARGETS = ["request_rate", "cpu_cores"]
MODEL_PT = dataset.ROOT / "ml" / "models" / "forecast_lstm.pt"
MODEL_META = dataset.ROOT / "ml" / "models" / "forecast_lstm.json"
RESULTS_JSON = dataset.ROOT / "experiments" / "results" / "day5_forecast.json"
SEED = 7


class LSTMForecaster(nn.Module):
    def __init__(self, n_features=len(FEATURES), hidden=64, layers=2, n_out=N_OUT, n_targets=len(TARGETS)):
        super().__init__()
        self.lstm = nn.LSTM(n_features, hidden, num_layers=layers, batch_first=True, dropout=0.2)
        self.head = nn.Linear(hidden, n_out * n_targets)
        self.n_out, self.n_targets = n_out, n_targets

    def forward(self, x):
        out, _ = self.lstm(x)
        return self.head(out[:, -1]).view(-1, self.n_out, self.n_targets)


# ---------------- data ----------------

def clip_inputs(a: np.ndarray) -> np.ndarray:
    a = a.copy()
    a[..., FEATURES.index("p95_latency")] = np.minimum(a[..., FEATURES.index("p95_latency")], 2.0)
    return a


def arrays(df, split):
    starts = dataset.windows(df, split, N_IN, N_OUT)
    X = clip_inputs(df[FEATURES].to_numpy(dtype=np.float32))
    Y = df[TARGETS].to_numpy(dtype=np.float32)
    xi = starts[:, None] + np.arange(N_IN)
    yi = starts[:, None] + N_IN + np.arange(N_OUT)
    return X[xi], Y[yi], starts


def scaler(x_train, y_train):
    return {"x_mean": x_train.reshape(-1, x_train.shape[-1]).mean(0).tolist(),
            "x_std": (x_train.reshape(-1, x_train.shape[-1]).std(0) + 1e-6).tolist(),
            "y_mean": y_train.reshape(-1, y_train.shape[-1]).mean(0).tolist(),
            "y_std": (y_train.reshape(-1, y_train.shape[-1]).std(0) + 1e-6).tolist()}


def norm_x(x, s):
    return (x - np.array(s["x_mean"], dtype=np.float32)) / np.array(s["x_std"], dtype=np.float32)


def denorm_y(y, s):
    return y * np.array(s["y_std"], dtype=np.float32) + np.array(s["y_mean"], dtype=np.float32)


# ---------------- models ----------------

def last_value(x_raw):
    cur = x_raw[:, -1, [FEATURES.index(t) for t in TARGETS]]
    return np.repeat(cur[:, None, :], N_OUT, axis=1)


def moving_average(x_raw, steps=20):
    avg = x_raw[:, -steps:, [FEATURES.index(t) for t in TARGETS]].mean(1)
    return np.repeat(avg[:, None, :], N_OUT, axis=1)


def linear_trend(x_raw, steps=40):
    y = x_raw[:, -steps:, [FEATURES.index(t) for t in TARGETS]]          # (n, steps, 2)
    t = np.arange(steps, dtype=np.float32) - (steps - 1) / 2
    slope = (y * t[None, :, None]).sum(1) / (t ** 2).sum()
    level = y.mean(1) + slope * (steps - 1) / 2                           # value at the last step
    future = np.arange(1, N_OUT + 1, dtype=np.float32)
    return np.maximum(0, level[:, None, :] + slope[:, None, :] * future[None, :, None])


TIDX = [FEATURES.index(t) for t in TARGETS]


def lstm_predict(model, x_raw, s, batch=1024):
    """Residual mode (v2): the network predicts the change from the current value."""
    model.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(x_raw), batch):
            xb = x_raw[i:i + batch]
            y = denorm_y(model(torch.from_numpy(norm_x(xb, s))).numpy(), s)
            if s.get("residual"):
                y = y + xb[:, -1, TIDX][:, None, :]
            out.append(y)
    return np.maximum(0, np.concatenate(out))


def train(df, epochs=40, patience=6, log=print):
    torch.manual_seed(SEED)
    np.random.seed(SEED)
    torch.set_num_threads(max(1, torch.get_num_threads()))
    xtr, ytr, _ = arrays(df, "train")
    xva, yva, _ = arrays(df, "val")
    # v2: learn the change from the current value (v1 learned absolute values and lost to last_value)
    ytr = ytr - xtr[:, -1, TIDX][:, None, :]
    yva = yva - xva[:, -1, TIDX][:, None, :]
    s = {**scaler(xtr, ytr), "residual": True}
    Xtr = torch.from_numpy(norm_x(xtr, s))
    Ytr = torch.from_numpy((ytr - np.array(s["y_mean"], dtype=np.float32)) / np.array(s["y_std"], dtype=np.float32))
    Xva = torch.from_numpy(norm_x(xva, s))
    Yva = torch.from_numpy((yva - np.array(s["y_mean"], dtype=np.float32)) / np.array(s["y_std"], dtype=np.float32))
    model = LSTMForecaster()
    opt = torch.optim.Adam(model.parameters(), lr=1e-3, weight_decay=1e-4)
    loss_fn = nn.MSELoss()
    best, best_state, bad, history = float("inf"), None, 0, []
    for epoch in range(1, epochs + 1):
        model.train()
        perm = torch.randperm(len(Xtr))
        t0, total = time.time(), 0.0
        for i in range(0, len(perm), 128):
            b = perm[i:i + 128]
            opt.zero_grad()
            loss = loss_fn(model(Xtr[b]), Ytr[b])
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            total += loss.item() * len(b)
        model.eval()
        with torch.no_grad():
            val = loss_fn(model(Xva), Yva).item()
        history.append({"epoch": epoch, "train_mse": round(total / len(Xtr), 5), "val_mse": round(val, 5),
                        "seconds": round(time.time() - t0, 1)})
        log(f"epoch {epoch:2d} train {total / len(Xtr):.4f} val {val:.4f} ({time.time() - t0:.1f} s)")
        if val < best - 1e-4:
            best, best_state, bad = val, {k: v.clone() for k, v in model.state_dict().items()}, 0
        else:
            bad += 1
            if bad >= patience:
                break
    model.load_state_dict(best_state)
    return model, s, {"train_windows": len(xtr), "val_windows": len(xva), "history": history,
                      "best_val_mse": round(best, 5)}


# ---------------- evaluation ----------------

def errors(pred, y, mask=None):
    if mask is not None:
        pred, y = pred[mask], y[mask]
    if len(y) == 0:
        return None
    out = {}
    for j, name in enumerate(TARGETS):
        e = pred[:, :, j] - y[:, :, j]
        e10 = e[:, -1]
        out[name] = {"mae": round(float(np.abs(e).mean()), 3), "rmse": round(float(np.sqrt((e ** 2).mean())), 3),
                     "mae_at_10min": round(float(np.abs(e10).mean()), 3),
                     "rmse_at_10min": round(float(np.sqrt((e10 ** 2).mean())), 3)}
    out["windows"] = int(len(y))
    return out


def early_warning(pred, df, starts):
    """See the module docstring. Uses only origins where demand is below current capacity."""
    rps = df["request_rate"].to_numpy()
    spec = df["replicas_spec"].to_numpy()
    origin = starts + N_IN - 1
    cap = np.array([dataset.capacity_rps(spec[i]) for i in origin])
    cur = rps[origin]
    fut = np.stack([rps[o + 1:o + 1 + N_OUT] for o in origin])
    below = cur < cap
    truth = fut.max(1) >= cap
    alarm = pred[:, :, 0].max(1) >= cap
    tp = int((alarm & truth & below).sum())
    fp = int((alarm & ~truth & below).sum())
    fn = int((~alarm & truth & below).sum())
    # onsets: first sample at/above capacity after >= 8 samples (2 min) below, inside the evaluated rows
    t_of = df["timestamp"].to_numpy()
    by_origin = {int(o): k for k, o in enumerate(origin)}
    leads, missed, onsets = [], 0, 0
    over = np.array([rps[i] >= dataset.capacity_rps(spec[i]) for i in range(len(rps))])
    blocks = df["block"].to_numpy()
    for i in range(8, len(rps)):
        if over[i] and not over[i - 8:i].any() and blocks[i] == blocks[i - 8] and i - 1 in by_origin:
            onsets += 1
            ks = [by_origin.get(o) for o in range(i - N_OUT, i)]
            first = next((o for o, k in zip(range(i - N_OUT, i), ks) if k is not None and alarm[k] and below[k]), None)
            if first is None:
                missed += 1
            else:
                leads.append(float(t_of[i] - t_of[first]))
    return {"origins_below_capacity": int(below.sum()), "positives": int((truth & below).sum()),
            "tp": tp, "fp": fp, "fn": fn,
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / (tp + fn), 3) if tp + fn else None,
            "onsets": onsets, "onsets_warned": onsets - missed,
            "mean_lead_s": round(float(np.mean(leads)), 1) if leads else None,
            "median_lead_s": round(float(np.median(leads)), 1) if leads else None}


def evaluate(model, s, df, split="test"):
    x, y, starts = arrays(df, split)
    period = df["period"].to_numpy()
    sat = df["saturated"].to_numpy()
    hz = starts[:, None] + N_IN + np.arange(N_OUT)
    overload = (period[hz] == "overload_spike").any(1)
    saturated = sat[hz].any(1)
    preds = {"last_value": last_value(x), "moving_average": moving_average(x), "linear_trend": linear_trend(x)}
    if model is not None:
        preds["lstm"] = lstm_predict(model, x, s)
    out = {}
    for name, p in preds.items():
        out[name] = {"all": errors(p, y), "normal": errors(p, y, ~overload),
                     "overload_spike": errors(p, y, overload), "saturated": errors(p, y, saturated),
                     "early_warning": early_warning(p, df, starts)}
    # per-horizon MAE for the LSTM (used as the live confidence margin)
    if model is not None:
        out["lstm"]["mae_by_step"] = [round(float(v), 3) for v in np.abs(preds["lstm"][:, :, 0] - y[:, :, 0]).mean(0)]
    return out


def save(model, s, info, val_eval):
    MODEL_PT.parent.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), MODEL_PT)
    lv = val_eval["last_value"]["all"]["request_rate"]["mae"]
    lstm = val_eval["lstm"]["all"]["request_rate"]["mae"]
    meta = {"features": FEATURES, "targets": TARGETS, "n_in": N_IN, "n_out": N_OUT, "step_s": dataset.STEP,
            "scaler": s, "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "data": "night1 + overload1 + night2<20:00 (train), night2 20:00-22:00 (val)", **info,
            "val_mae_rps_by_step": val_eval["lstm"]["mae_by_step"],
            "val_mae_rps": lstm, "val_mae_rps_last_value": lv,
            "beats_last_value_on_val": bool(lstm < lv)}
    MODEL_META.write_text(json.dumps(meta, indent=1))
    return meta


def load():
    meta = json.loads(MODEL_META.read_text())
    model = LSTMForecaster()
    model.load_state_dict(torch.load(MODEL_PT, map_location="cpu", weights_only=True))
    model.eval()
    return model, meta


# ---------------- live ----------------

def predict(now: datetime | None = None) -> dict:
    """Read the last 30 min from Prometheus (read-only) and forecast the next 10 min.
    usable = model exists, it beat last_value on validation, and the input window is complete
    and fresh. demand_peak_conservative = forecast peak - validation MAE at that step."""
    from core.metrics import QUERIES, _query_range
    model, meta = load()
    end = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    start = end - timedelta(seconds=dataset.STEP * (N_IN - 1))
    cols = {f: _query_range(QUERIES[f], start, end, dataset.STEP) for f in FEATURES}
    stamps = sorted(set().union(*cols.values()))[-N_IN:]
    rows = [[cols[f].get(t) for f in FEATURES] for t in stamps]
    missing = sum(v is None for r in rows for v in r)
    complete = len(stamps) >= int(0.95 * N_IN) and missing <= 0.05 * N_IN * len(FEATURES)
    fresh = bool(stamps) and end.timestamp() - stamps[-1] <= 60
    out = {"made_at": end.isoformat(), "model": "lstm", "horizon_s": N_OUT * dataset.STEP,
           "input_points": len(stamps), "missing_values": missing, "complete": complete, "fresh": fresh,
           "beats_last_value_on_val": meta["beats_last_value_on_val"]}
    if len(stamps) < N_IN // 2:
        return {**out, "usable": False, "why": "not enough recent data"}
    x = np.array(rows, dtype=np.float32)
    for j in range(x.shape[1]):                                   # forward/back fill gaps per feature
        col = x[:, j]
        mask = np.isnan(col)
        if mask.all():
            col[:] = 0.0
        elif mask.any():
            idx = np.where(~mask, np.arange(len(col)), 0)
            np.maximum.accumulate(idx, out=idx)
            col[:] = col[idx]
            col[np.isnan(col)] = col[~np.isnan(col)][0]
    if len(x) < N_IN:
        x = np.concatenate([np.repeat(x[:1], N_IN - len(x), 0), x])
    pred = lstm_predict(model, clip_inputs(x)[None], meta["scaler"])[0]
    rps = pred[:, 0]
    k = int(rps.argmax())
    margin = meta["val_mae_rps_by_step"][k]
    out.update(rps=[round(float(v), 2) for v in rps], cpu_cores=[round(float(v), 3) for v in pred[:, 1]],
               rps_now=round(float(x[-1, 0]), 2), rps_peak=round(float(rps[k]), 2), peak_in_s=(k + 1) * dataset.STEP,
               val_mae_at_peak=margin, demand_peak_conservative=round(max(0.0, float(rps[k]) - margin), 2))
    out["usable"] = bool(complete and fresh and meta["beats_last_value_on_val"])
    if not out["usable"]:
        out["why"] = ", ".join(w for w, ok in (("input window incomplete", complete), ("data not fresh", fresh),
                                               ("model did not beat last_value on validation",
                                                meta["beats_last_value_on_val"])) if not ok)
    return out


def main(argv):
    cmd = argv[0] if argv else "train"
    if cmd == "predict":
        print(json.dumps(predict(), indent=1))
        return
    df = dataset.load_all()
    if cmd == "train":
        t0 = time.time()
        model, s, info = train(df)
        info["train_seconds"] = round(time.time() - t0, 1)
        val_eval = evaluate(model, s, df, "val")
        meta = save(model, s, info, val_eval)
    else:
        model, meta = load()
        s = meta["scaler"]
    test_eval = evaluate(model, s, df, "test")
    RESULTS_JSON.write_text(json.dumps({"meta": {k: v for k, v in meta.items() if k not in ("scaler",)},
                                        "test": test_eval}, indent=1))
    for name, r in test_eval.items():
        a, ew = r["all"]["request_rate"], r["early_warning"]
        print(f"{name:15s} rps MAE {a['mae']:7.2f} RMSE {a['rmse']:7.2f} @10min MAE {a['mae_at_10min']:7.2f} | "
              f"warn P {ew['precision']} R {ew['recall']} onsets {ew['onsets_warned']}/{ew['onsets']} "
              f"lead {ew['mean_lead_s']} s")
    print(f"wrote {RESULTS_JSON}")


if __name__ == "__main__":
    main(sys.argv[1:])
