"""Candidate c2 (final protocol section 6): the demand-only LSTM (plan c, ml/forecast_longterm.py) as a LIVE forecaster.

    python -m ml.forecast_demand_only calibrate     per-step margins + trust-gate thresholds, Night 3 VALIDATION only

Inputs = request rate + time of day (sin, cos) + yesterday's values for the 40 future steps; no CPU / p95 / node
features, so the controller cannot shift its inputs (Day 7 finding). The model file is the one plan c selected on its
own validation weeks (`ml/models/forecast_longterm_demand_only.pt`, trained on 2025-11 .. 2026-08 pageviews); it is not
retrained here.

Calibration (fixed rule, the same as the live models': `forecast_night3.margins` / `trust_calibrate`):
  margins   = per-step MAE on the Night 3 VALIDATION days (8-9 = 2026-11-10, 11-11 trace days; not reserved days)
  thresholds = 99th percentile of error_ratio / pattern_dev on those validation origins, rounded up
Written to a NEW file (`experiments/results/c2_demand_only_calibration.json`); `night3_forecast_margins.json` and
`forecast_trust_calibration.json` are result files and stay untouched. Train / test days are not used to choose.
"""
from __future__ import annotations

import json
import sys

import numpy as np

from ml import forecast_night3 as f3

MODEL = "lstm_demand_only"
MODEL_PT = f3.ROOT / "ml" / "models" / "forecast_longterm_demand_only.pt"
CALIB_JSON = f3.ROOT / "experiments" / "results" / "c2_demand_only_calibration.json"
DEMAND = [0, 4, 5]                       # request_rate, sin, cos within forecast_night3.FEATS (= forecast_longterm)


def load_model():
    import torch
    ck = torch.load(MODEL_PT, weights_only=False)
    net = f3.Net(True, n_feat=3)
    net.load_state_dict(ck["state"])
    net.eval()
    return net, ck["meta"]


def pred_fn(net, meta):
    """Same as forecast_longterm.predictor (copied so the live loop does not import scipy): x has the full
    forecast_night3.FEATS columns; only the demand columns are used."""
    import torch
    mu, sd, rs = np.array(meta["mu"], np.float32), np.array(meta["sd"], np.float32), meta["rs"]

    def f(x, seas):
        x = x[:, :, DEMAND]
        last = x[:, -1, 0:1]
        with torch.no_grad():
            p = net(torch.from_numpy((x - mu) / sd), torch.from_numpy((seas - last) / rs)).numpy()
        return np.maximum(0, p * rs + last)
    return f


def margins() -> list[float]:
    """Per-step validation MAE (40 values), from the calibration file."""
    return json.loads(CALIB_JSON.read_text())["margins"]


def thresholds() -> tuple[float, float]:
    c = json.loads(CALIB_JSON.read_text())["trust"]["chosen"]
    return c["max_error_ratio"], c["max_pattern_dev"]


def calibrate() -> dict:
    df = f3.load()
    net, meta = load_model()
    fn = pred_fn(net, meta)
    x, y, seas = f3.windows(df, f3.origins(df, "val"))
    m = np.abs(fn(x, seas) - y).mean(0)
    sn = np.abs(seas - y).mean(0)
    res = {}
    for split in ("train", "val"):
        st = f3.trust_stats(df, f3.origins(df, split), fn, m)
        res[split] = {"origins": len(st),
                      **{f"{c}_p{q}": round(float(np.percentile(st[c], q)), 3)
                         for c in ("error_ratio", "pattern_dev") for q in (50, 90, 95, 99)}}
    v = res["val"]
    res["chosen"] = {"max_error_ratio": float(np.ceil(v["error_ratio_p99"] * 10) / 10),
                     "max_pattern_dev": float(np.ceil(v["pattern_dev_p99"] * 100) / 100),
                     "rule": "99th percentile on Night 3 validation days, rounded up (same rule as the live models)"}
    out = {"model": MODEL, "model_file": str(MODEL_PT.relative_to(f3.ROOT)), "split": "Night 3 val (days 8-9) only",
           "unit": "req/s", "margins": [round(float(v), 3) for v in m],
           "compare_seasonal_naive_val": {"mae_mean": round(float(sn.mean()), 3), "mae_at_10min": round(float(sn[-1]), 3)},
           "val_mae_mean": round(float(m.mean()), 3), "val_mae_at_10min": round(float(m[-1]), 3), "trust": res,
           "train_days_note": "train origins reported for reference only (Night 3 days 1-7 were never used by plan c)"}
    CALIB_JSON.write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["calibrate"]:
        o = calibrate()
        print(json.dumps({k: o[k] for k in ("val_mae_mean", "val_mae_at_10min", "compare_seasonal_naive_val")}),
              json.dumps(o["trust"]["chosen"]))
    else:
        print(__doc__)
