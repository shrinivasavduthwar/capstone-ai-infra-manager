"""Day 5: validation-split results for every forecaster (used for model choices, NOT the test
split), and the LSTM's spread over 3 training seeds (v2 residual) on val and test.

    python -m experiments.day5_forecast_extra    -> experiments/results/day5_forecast_extra.json
"""
import json

import numpy as np
import torch

from ml import dataset, forecast

OUT = dataset.ROOT / "experiments" / "results" / "day5_forecast_extra.json"


def short(ev):
    return {name: {"mae": r["all"]["request_rate"]["mae"], "rmse": r["all"]["request_rate"]["rmse"],
                   "mae_10min": r["all"]["request_rate"]["mae_at_10min"],
                   "warn_precision": r["early_warning"]["precision"], "warn_recall": r["early_warning"]["recall"],
                   "onsets": f"{r['early_warning']['onsets_warned']}/{r['early_warning']['onsets']}",
                   "mean_lead_s": r["early_warning"]["mean_lead_s"]}
            for name, r in ev.items() if isinstance(r, dict) and "all" in r}


def main():
    df = dataset.load_all()
    model, meta = forecast.load()
    out = {"val_saved_model": short(forecast.evaluate(model, meta["scaler"], df, "val")), "seeds": {}}
    for seed in (7, 11, 23):
        forecast.SEED = seed
        m, s, info = forecast.train(df, log=lambda *_: None)
        out["seeds"][seed] = {"epochs": len(info["history"]),
                              "val": short(forecast.evaluate(m, s, df, "val"))["lstm"],
                              "test": short(forecast.evaluate(m, s, df, "test"))["lstm"]}
        print(seed, out["seeds"][seed])
    OUT.write_text(json.dumps(out, indent=1))
    print(json.dumps(out["val_saved_model"], indent=1))


if __name__ == "__main__":
    main()
