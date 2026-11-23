"""Recompute the full 10-min forecast curve for every recorded forecast in the exported replays.

Read-only: Prometheus (port-forward on localhost:9090) and the replay files. For each `forecast.updated` event with
a usable forecast it re-runs the SAME live function the loop ran (`ml.forecast_night3.predict_live`: same model as
recorded for that pass, same trust gate, same thresholds, same compressed-day length and trace origin as that run)
at the pass's own `made_at`, on the traffic history Prometheus still holds.

A run's curves are written into its replay file ONLY if every recomputed pass matches the recorded one: exactly the
same peak time (peak_in_s) and a peak value within 1 % of the recorded one. Otherwise nothing is written for that
run and the mismatches are printed. The curve is labelled `curveSource = "recomputed_offline"` with the model and
the run's largest peak difference (`curveMaxDiffRps`); the UI shows that number in its caption.

    .venv/bin/python scripts/recompute_forecast_curves.py [--write] [run ...]
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
REPLAYS = ROOT / "experiments" / "replays"

# compressed-day length and trace origin each run's loop used (experiments/results/day7_state.env,
# day7r_state.txt, experiments/day7_live.sh / day7_retest.sh DAY_S=3600; pilot: experiments/pilot.py).
# The origin only feeds the LSTM's time-of-day input; seasonal naive does not use it.
RUN_CFG = {
    "day7_forecast_scaleup": {"day_s": 3600, "origin": 1795117182},
    "day7r_bad_version": {"day_s": 3600, "origin": 1795168757},
    "day7r_brute_force": {"day_s": 3600, "origin": 1795168757},
    "day7c_memory_leak": {"day_s": 3600, "origin": 1795168757},
}
DEFAULT_CFG = {"day_s": 3600, "origin": None}
REL_TOL = 0.01          # peak value within 1 % of the recorded one (peak time must match exactly)


def recompute(run: str, write: bool) -> dict:
    from core.config import settings
    from ml import forecast_night3 as f3

    path = REPLAYS / f"{run}.json"
    rep = json.loads(path.read_text())
    cfg = RUN_CFG.get(run, DEFAULT_CFG)
    settings.forecast_day_seconds = cfg["day_s"]
    if cfg["origin"] is not None:
        settings.forecast_day_origin_epoch = float(cfg["origin"])
    evs = [e for e in rep["events"] if e.get("type") == "forecast.updated" and e["data"].get("usable")]
    rows, curves = [], {}
    for e in evs:
        d = e["data"]
        now = datetime.fromisoformat(d["madeAt"])
        r = f3.predict_live(now=now, model=d["model"])
        # acceptance: the peak TIME exactly, the peak VALUE within 1 % of the recorded one (the LSTM's inputs include
        # CPU / p95 series that Prometheus returns very slightly differently today; seasonal naive matches exactly)
        ok = (r.get("usable") and r["peak_in_s"] == d["peakInS"]
              and abs(r["rps_peak"] - d["peak"]) <= max(0.0051, REL_TOL * abs(d["peak"])))
        rows.append({"made_at": d["madeAt"], "model": d["model"], "rec_peak": d["peak"], "rec_peak_in_s": d["peakInS"],
                     "new_peak": r.get("rps_peak"), "new_peak_in_s": r.get("peak_in_s"), "match": bool(ok),
                     "rec_trusted": d.get("trusted"), "new_trusted": r.get("trusted")})
        if ok:
            curves[d["madeAt"]] = r["rps"]
    bad = [x for x in rows if not x["match"]]
    diffs = [abs(x["new_peak"] - x["rec_peak"]) for x in rows if x["new_peak"] is not None]
    out = {"run": run, "passes": len(rows), "matched": len(rows) - len(bad),
           "max_peak_diff_rps": round(max(diffs), 3) if diffs else None,
           "peak_time_mismatches": sum(1 for x in rows if x["new_peak_in_s"] != x["rec_peak_in_s"]),
           "mismatches": bad[:3],
           "trusted_differs": sum(1 for x in rows if x["rec_trusted"] is not None and x["rec_trusted"] != x["new_trusted"])}
    out["max_peak_diff_pct"] = (round(100 * max(abs(x["new_peak"] - x["rec_peak"]) / abs(x["rec_peak"])
                                              for x in rows if x["new_peak"] is not None and x["rec_peak"]), 3)
                                if diffs else None)
    if write and rows and not bad:
        maxd = round(max(diffs), 2) if diffs else 0.0
        for e in evs:
            e["data"]["curve"] = curves[e["data"]["madeAt"]]
            e["data"]["curveStepS"] = 15
            e["data"]["curveSource"] = "recomputed_offline"
            e["data"]["curveModel"] = e["data"]["model"]
            e["data"]["curveMaxDiffRps"] = maxd            # run-level: largest |recomputed - recorded| peak
        rep["meta"]["forecast_curve"] = (f"recomputed offline with the live forecaster (ml.forecast_night3.predict_live, "
                                        f"same model / trust gate / config); every pass's peak time matched and its "
                                        f"peak value is within {maxd} req/s (max {out['max_peak_diff_pct']} %) of the "
                                        f"recorded one")
        path.write_text(json.dumps(rep, separators=(",", ":")))
        out["written"] = True
    else:
        out["written"] = False
    return out


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    runs = args or sorted(p.stem for p in REPLAYS.glob("*.json"))
    for run in runs:
        print(json.dumps(recompute(run, "--write" in sys.argv)), flush=True)
