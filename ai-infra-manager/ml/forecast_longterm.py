"""Plan (c): offline forecasting on ~11 months of real Wikipedia traffic, demand-only (controller-invariant) LSTM.

    python -m ml.forecast_longterm download     hourly de.wikipedia pageviews 2025-11-01 .. 2026-10-11 (CC0 API)
    python -m ml.forecast_longterm select       train 3 seeds on TRAIN, choose on VALIDATION (baselines too)
    python -m ml.forecast_longterm test         the chosen model + baselines on the FRESH TEST set, ONCE

Data never used here (not downloaded): Night 4 days 2026-10-13..24 and its warm-up 10-12, the DST change
10-25..11-01, Night 3 days 2026-11-02..13, the reserved final-experiment days 2026-11-14..21.
Splits (fixed before training, whole weeks, local Europe/Berlin days; the spring DST day is handled in local hours):
  train 2025-11-03 .. 2026-08-16 | validation 2026-08-17 .. 2026-09-13 | fresh test 2026-09-14 .. 2026-10-11
Transform = experiments/traces/build_trace.py (60 min per day, 15-s steps, PCHIP through mid-hour values, one scale
for the whole series: base peak 270 req/s, + flash sale 90 req/s at 12:30 trace time, base + flash <= 290, AR(1)
noise sd 0.03 seed 5, min 3 req/s), so the numbers compare with Night 3 / Night 4 (day5_ml.md).
Models: last value, moving average, linear trend, seasonal naive (daily) and seasonal naive weekly (7 days before),
and the demand-only LSTM: inputs = request rate + time of day (sin, cos) only, + the seasonal input (yesterday's
values for the 40 future steps); no CPU / p95 / node features (they shift when the controller moves pods: Day 7).
The live Night 3 LSTM needs those cluster features, which pageview data does not have, so it is not evaluated here.
Metrics as Night 3 (forecast_night3.evaluate): MAE / RMSE / MAE at 10 min, early warning P/R/lead at the measured
2/3/4-pod capacities, flash-sale lead. Does not change the live forecaster.
"""
import json
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import torch
from scipy.interpolate import PchipInterpolator

from ml import forecast_night3 as f3

ROOT = f3.ROOT
RAW = ROOT / "ml" / "data" / "wikimedia_de_hourly_2025-11-01_2026-10-11.json"
OUT = ROOT / "experiments" / "results"
SELECT_JSON, TEST_JSON = OUT / "longterm_forecast_select.json", OUT / "longterm_forecast_test.json"
MODEL_PT = ROOT / "ml" / "models" / "forecast_longterm_demand_only.pt"
API = "https://wikimedia.org/api/rest_v1/metrics/pageviews/aggregate/de.wikipedia/all-access/user/hourly/"
FIRST, LAST = date(2025, 11, 1), date(2026, 10, 11)
SPLITS = {"train": (date(2025, 11, 3), date(2026, 8, 16)), "val": (date(2026, 8, 17), date(2026, 9, 13)),
          "test": (date(2026, 9, 14), date(2026, 10, 11))}
BERLIN = ZoneInfo("Europe/Berlin")
DEMAND = [0, 4, 5]                    # request_rate, sin, cos within forecast_night3.FEATS
SEEDS = (7, 11, 23)


def download():
    """Hourly views, month by month (generic User-Agent, no personal data)."""
    items, start = [], datetime(2025, 10, 31, 22, tzinfo=timezone.utc)      # covers local 2025-11-01 00:00
    end = datetime(2026, 10, 11, 22, tzinfo=timezone.utc)                    # local 2026-10-11 24:00 (CEST)
    while start < end:
        stop = min(end, start + timedelta(days=30))
        url = API + f"{start:%Y%m%d%H}/{(stop - timedelta(hours=1)):%Y%m%d%H}"
        req = urllib.request.Request(url, headers={"User-Agent": "ai-infra-manager-research/1.0 (academic project)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            items += json.loads(r.read())["items"]
        start = stop
        time.sleep(1)
    RAW.write_text(json.dumps({"source": "Wikimedia Analytics Pageviews API, de.wikipedia, all-access, agent=user, hourly",
                               "licence": "CC0 1.0", "downloaded": datetime.now(timezone.utc).isoformat(),
                               "items": [{"timestamp": i["timestamp"], "views": i["views"]} for i in items]}))
    print(f"{len(items)} hours -> {RAW}")


def local_hourly() -> tuple[list[date], np.ndarray]:
    """24 local-hour values per local day (DST spring day: the missing hour = mean of its neighbours)."""
    items = json.loads(RAW.read_text())["items"]
    by_local = {}
    for i in items:
        t = datetime.strptime(i["timestamp"], "%Y%m%d%H").replace(tzinfo=timezone.utc).astimezone(BERLIN)
        by_local.setdefault((t.date(), t.hour), []).append(i["views"])
    days = [FIRST + timedelta(days=k) for k in range((LAST - FIRST).days + 1)]
    out = np.zeros((len(days), 24))
    for d_i, d in enumerate(days):
        for h in range(24):
            v = by_local.get((d, h))
            out[d_i, h] = np.mean(v) if v else np.nan
        row = out[d_i]
        if np.isnan(row).any():
            idx = np.arange(24)
            row[np.isnan(row)] = np.interp(idx[np.isnan(row)], idx[~np.isnan(row)], row[~np.isnan(row)])
    return days, out


def frame() -> tuple[pd.DataFrame, list[date]]:
    days, hourly = local_hourly()
    flat = hourly.reshape(-1)
    curve = PchipInterpolator(np.arange(len(flat)) + 0.5, flat, extrapolate=True)
    spd = f3.DAY
    n = len(days) * spd
    views = curve(np.arange(n) * (24.0 / spd))
    sec = (np.arange(n) % spd) * 15
    start = 12.5 / 24 * 3600
    rel = sec - start
    shape = np.where((rel >= 0) & (rel <= 150), np.minimum(np.clip(rel / 30, 0, 1), np.clip((150 - rel) / 30, 0, 1)), 0.0)
    flash = 90.0 * shape
    unit = views / views.max()
    scale = min(270.0, float(np.min((290.0 - flash) / unit)))
    rng = np.random.default_rng(5)
    noise = np.zeros(n)
    eps = rng.normal(0, 0.03 * np.sqrt(1 - 0.9 ** 2), n)
    for k in range(1, n):
        noise[k] = 0.9 * noise[k - 1] + eps[k]
    rr = np.maximum(3.0, (unit * scale + flash) * (1 + noise))
    df = pd.DataFrame({"request_rate": rr.astype(np.float32), "cpu_cores": 0.0, "p95_latency": 0.0, "node_cpu_busy": 0.0})
    df["step"] = np.arange(n)
    df["day"] = df["step"] // spd
    pos = (df["step"] % spd) / spd
    df["sin"], df["cos"] = np.sin(2 * np.pi * pos), np.cos(2 * np.pi * pos)
    for name, (a, b) in SPLITS.items():
        f3.SPLIT_DAYS[name] = range(days.index(a), days.index(b) + 1)
    return df, days


def fit(df, seed, epochs=40, patience=6):
    """forecast_night3.fit with demand-only inputs (3 features)."""
    torch.manual_seed(seed)
    np.random.seed(seed)
    torch.set_num_threads(4)
    xtr, ytr, s_tr = f3.windows(df, f3.origins(df, "train"))
    xva, yva, s_va = f3.windows(df, f3.origins(df, "val"))
    xtr, xva = xtr[:, :, DEMAND], xva[:, :, DEMAND]
    mu, sd = xtr.reshape(-1, 3).mean(0), xtr.reshape(-1, 3).std(0) + 1e-6
    lt, lv = xtr[:, -1, 0:1], xva[:, -1, 0:1]
    rs = float((ytr - lt).std()) + 1e-6
    Xtr, Str = torch.from_numpy((xtr - mu) / sd), torch.from_numpy((s_tr - lt) / rs)
    Xva, Sva = torch.from_numpy((xva - mu) / sd), torch.from_numpy((s_va - lv) / rs)
    Ytr = torch.from_numpy((ytr - lt) / rs)
    net = f3.Net(True, n_feat=3)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4)
    best, state, bad, ep = 1e18, None, 0, 0
    for ep in range(epochs):
        t0 = time.time()
        net.train()
        perm = torch.randperm(len(Xtr))
        for i in range(0, len(perm), 128):
            b = perm[i:i + 128]
            opt.zero_grad()
            loss = torch.nn.functional.mse_loss(net(Xtr[b], Str[b]), Ytr[b])
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            opt.step()
        net.eval()
        with torch.no_grad():
            mae = float(np.abs(net(Xva, Sva).numpy() * rs + lv - yva).mean())
        print(f"seed {seed} epoch {ep + 1}: val MAE {mae:.3f} ({time.time() - t0:.0f} s)", flush=True)
        if mae < best - 1e-3:
            best, state, bad = mae, {k: v.clone() for k, v in net.state_dict().items()}, 0
        else:
            bad += 1
            if bad >= patience:
                break
    net.load_state_dict(state)
    return net, {"mu": mu.tolist(), "sd": sd.tolist(), "rs": rs, "seed": seed, "epochs": ep + 1, "val_mae": round(best, 3)}


def predictor(net, meta):
    mu, sd, rs = np.array(meta["mu"], np.float32), np.array(meta["sd"], np.float32), meta["rs"]

    def f(x, seas):
        x = x[:, :, DEMAND]
        last = x[:, -1, 0:1]
        with torch.no_grad():
            p = net(torch.from_numpy((x - mu) / sd), torch.from_numpy((seas - last) / rs)).numpy()
        return np.maximum(0, p * rs + last)
    return f


def weekly(df, split):
    ts = f3.origins(df, split)
    y = df["request_rate"].to_numpy(np.float32)
    yi = ts[:, None] + 1 + np.arange(f3.N_OUT)
    return lambda x, s: y[np.clip(yi - 7 * f3.DAY, 0, None)]


def select():
    df, days = frame()
    runs = []
    for seed in SEEDS:
        net, meta = fit(df, seed)
        runs.append((meta["val_mae"], seed, net, meta))
    runs.sort(key=lambda r: r[0])
    _, seed, net, meta = runs[0]
    res = f3.evaluate(df, "val", {"lstm_demand_only": predictor(net, meta), "seasonal_naive_weekly": weekly(df, "val")})
    ranking = sorted(((v["errors"]["mae"], k) for k, v in res.items() if not k.startswith("_")))
    chosen = ranking[0][1]
    torch.save({"state": net.state_dict(), "meta": meta}, MODEL_PT)
    out = {"chosen_on_validation": chosen, "lstm_seed_val_mae": {r[1]: r[3]["val_mae"] for r in runs},
           "lstm_best_seed": seed, "lstm_epochs": meta["epochs"], "validation": res,
           "days": {k: [str(a), str(b)] for k, (a, b) in SPLITS.items()}, "n_days": len(days)}
    SELECT_JSON.write_text(json.dumps(out, indent=1, default=str))
    f3.show("VALIDATION (choice)", res)
    print("chosen on validation:", chosen)


def test():
    if TEST_JSON.exists():
        sys.exit(f"{TEST_JSON} exists: the fresh test set is evaluated ONCE")
    sel = json.loads(SELECT_JSON.read_text())
    df, _ = frame()
    ck = torch.load(MODEL_PT, weights_only=False)
    net = f3.Net(True, n_feat=3)
    net.load_state_dict(ck["state"])
    net.eval()
    res = f3.evaluate(df, "test", {"lstm_demand_only": predictor(net, ck["meta"]), "seasonal_naive_weekly": weekly(df, "test")})
    TEST_JSON.write_text(json.dumps({"chosen_on_validation": sel["chosen_on_validation"], "test": res}, indent=1, default=str))
    f3.show("FRESH TEST (once)", res)


if __name__ == "__main__":
    {"download": download, "select": select, "test": test}[sys.argv[1] if len(sys.argv) > 1 else "select"]()
