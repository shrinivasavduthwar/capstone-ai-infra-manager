"""Forecaster comparison on the Night 3 TEST days (10-11 = 2026-11-12, 11-13; never a reserved day).

    python -m experiments.analysis_forecasters   -> docs/analysis/forecasters.json + forecasters.csv

The same windows and metrics as ml.forecast_night3.evaluate (the Night 3 / Day 5 evaluation): every origin whose
40 targets (10 min, 15-s steps) are in the test days; MAE over all steps; MAE at 10 min; overload early warning at the
measured 2 / 3 / 4-pod capacities (precision, recall, mean lead before the crossing); flash-sale warning lead.
Models: seasonal naive (yesterday's values; the live forecaster), the Night 3 LSTM (live until 2026-11-20), the
demand-only LSTM (plan c, candidate c2), and a moving average of the last 5 min. No model is trained or tuned here.
"""
from __future__ import annotations

import csv
import json

import numpy as np

from ml import forecast_demand_only as fdo
from ml import forecast_night3 as f3

OUT = f3.ROOT / "docs" / "analysis"
SHOW = ("seasonal_naive", "lstm_night3", "lstm_demand_only", "moving_average")


def main():
    df = f3.load()
    net, meta = f3.load_model()
    dnet, dmeta = fdo.load_model()
    res = f3.evaluate(df, "test", {"lstm_night3": lambda x, s: f3.predict(net, meta, x, s),
                                   "lstm_demand_only": fdo.pred_fn(dnet, dmeta)})
    rows = []
    for m in SHOW:
        r = res[m]
        ew = r["early_warning"]["all thresholds"]
        leads = [f["lead_s"] for f in r["flash_sale"]]
        rows.append({"model": m, "mae": r["errors"]["mae"], "rmse": r["errors"]["rmse"], "mae_at_10min": r["errors"]["mae_at_10min"],
                     "overload_precision": ew["precision"], "overload_recall": ew["recall"],
                     "overload_onsets_warned": f"{ew['onsets_warned']}/{ew['onsets']}", "overload_mean_lead_s": ew["mean_lead_s"],
                     "flash_sales_warned": f"{sum(1 for x in leads if x)}/{len(leads)}",
                     "flash_mean_lead_s": round(float(np.mean([x for x in leads if x])), 1) if any(leads) else None})
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "forecasters.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (OUT / "forecasters.json").write_text(json.dumps({"split": "Night 3 test days 10-11 (2026-11-12, 11-13)",
                                                      "windows": res["_windows"], "table": rows,
                                                      "detail": {m: res[m] for m in SHOW}}, indent=1, default=str))
    for r in rows:
        print(r)


if __name__ == "__main__":
    main()
