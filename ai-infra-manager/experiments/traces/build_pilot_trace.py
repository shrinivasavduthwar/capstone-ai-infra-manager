"""Pilot schedule: two consecutive Night 4 days (never a reserved day; not the Day 7 days 10-21..24).

    python experiments/traces/build_pilot_trace.py   -> experiments/traces/pilot_trace.json

  day 0 = W (2026-10-14, Wed): forecaster warm-up, web fixed at 8 pods + one web worker, no autoscaler
  day 1 = D (2026-10-15, Thu): MEASURED, the method under test controls scaling from 3 pods / no web worker
Plus ONE spike in D, identical for every method: trace hour 18.0, +120 req/s, up 20 s / hold 150 s / down 30 s,
total capped at 330 req/s (same shape as the Day 7 spike). Same compression as night4_trace.json (60 min per day).
"""
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
SRC, OUT = HERE / "night4_trace.json", HERE / "pilot_trace.json"
FIRST_DAY, DAYS = 1, 2
SPIKE_HOUR, EXTRA, UP, HOLD, DOWN, CAP = 18.0, 120.0, 20, 150, 30, 330.0


def main():
    src = json.loads(SRC.read_text())
    per_day = src["day_minutes"] * 60 // src["step_s"]
    sl = slice(FIRST_DAY * per_day, (FIRST_DAY + DAYS) * per_day)
    target = np.array(src["target_rps"][sl], dtype=float)
    t = np.arange(len(target)) * src["step_s"]
    start = 1 * per_day * src["step_s"] + SPIKE_HOUR / 24 * src["day_minutes"] * 60
    rel = t - start
    shape = np.where((rel >= 0) & (rel <= UP + HOLD + DOWN),
                     np.minimum(np.clip(rel / UP, 0, 1), np.clip((UP + HOLD + DOWN - rel) / DOWN, 0, 1)), 0.0)
    spike = EXTRA * shape
    total = np.minimum(target + spike, np.maximum(target, CAP))
    out = {k: src[k] for k in ("source", "source_url", "licence", "downloaded", "day_minutes", "step_s", "flash", "noise")}
    out.update({"built_from": "night4_trace.json days 1-2", "days": src["days"][FIRST_DAY:FIRST_DAY + DAYS],
                "warmup_days": 1, "spike": {"day_index": 1, "at_trace_hour": SPIKE_HOUR, "starts_at_s": start,
                                            "extra_rps": EXTRA, "up_s": UP, "hold_s": HOLD, "down_s": DOWN, "cap_rps": CAP},
                "target_rps": [round(float(v), 2) for v in total], "flash_rps": src["flash_rps"][sl],
                "spike_rps": [round(float(v), 2) for v in spike]})
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    d = total.reshape(DAYS, per_day)
    print(f"wrote {OUT}: days {out['days']}, max W {d[0].max():.0f} D {d[1].max():.0f} req/s, spike at {start:.0f} s")


if __name__ == "__main__":
    main()
