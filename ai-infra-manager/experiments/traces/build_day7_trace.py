"""Day 7 live autonomous test schedule (offline, deterministic).

Four consecutive Night 4 days (night4_trace.json days 8-11 = real days 2026-10-21 .. 10-24, NOT the
reserved final-experiment days 2026-11-14 .. 11-21), same compression (60 min per day, 15-s steps,
flash sale at 12:30 trace time):
  day 0 (2026-10-21)  forecaster warm-up only (web fixed at 8 pods, no agent)
  days 1-3            measured: agent autonomous (hybrid_p1), web starts at 3 pods

Plus ONE random spike (seed 7) to test the safety override: in a measured day, at a random trace time
between 08:00 and 22:00 (not within 1.5 trace hours of the flash sale), +SPIKE_EXTRA req/s,
ramp 20 s up, hold 150 s, ramp 30 s down; the total is capped at MAX_TOTAL. The spike is not in the
history of any earlier day, so the forecaster cannot anticipate it.

    python experiments/traces/build_day7_trace.py   -> experiments/traces/day7_trace.json
"""
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
SRC, OUT = HERE / "night4_trace.json", HERE / "day7_trace.json"
FIRST_DAY, DAYS = 8, 4
SEED = 7
SPIKE_EXTRA, SPIKE_UP_S, SPIKE_HOLD_S, SPIKE_DOWN_S = 120.0, 20, 150, 30
MAX_TOTAL = 330.0


def main():
    src = json.loads(SRC.read_text())
    per_day = src["day_minutes"] * 60 // src["step_s"]
    step = src["step_s"]
    sl = slice(FIRST_DAY * per_day, (FIRST_DAY + DAYS) * per_day)
    target = np.array(src["target_rps"][sl], dtype=float)
    rng = np.random.default_rng(SEED)
    flash_h = src["flash"]["at_trace_hour"]
    while True:
        day = int(rng.integers(1, DAYS))                    # a measured day (1..3)
        hour = float(rng.uniform(8.0, 22.0))
        if abs(hour - flash_h) >= 1.5:
            break
    start_s = day * per_day * step + hour / 24 * src["day_minutes"] * 60
    t = np.arange(len(target)) * step
    rel = t - start_s
    up = np.clip(rel / SPIKE_UP_S, 0, 1)
    down = np.clip((SPIKE_UP_S + SPIKE_HOLD_S + SPIKE_DOWN_S - rel) / SPIKE_DOWN_S, 0, 1)
    shape = np.where((rel >= 0) & (rel <= SPIKE_UP_S + SPIKE_HOLD_S + SPIKE_DOWN_S), np.minimum(up, down), 0.0)
    spike = SPIKE_EXTRA * shape
    total = np.minimum(target + spike, np.maximum(target, MAX_TOTAL))
    out = {k: src[k] for k in ("source", "source_url", "licence", "downloaded", "day_minutes", "step_s",
                               "base_peak_rps", "views_per_rps", "flash", "noise", "min_rps")}
    out.update({
        "built_from": "night4_trace.json days 8-11", "days": src["days"][FIRST_DAY:FIRST_DAY + DAYS],
        "warmup_days": 1,
        "spike": {"seed": SEED, "day_index": day, "at_trace_hour": round(hour, 3), "starts_at_s": round(start_s, 1),
                  "extra_rps": SPIKE_EXTRA, "up_s": SPIKE_UP_S, "hold_s": SPIKE_HOLD_S, "down_s": SPIKE_DOWN_S,
                  "cap_rps": MAX_TOTAL},
        "target_rps": [round(float(v), 2) for v in total],
        "base_rps": src["base_rps"][sl], "flash_rps": src["flash_rps"][sl],
        "spike_rps": [round(float(v), 2) for v in spike],
    })
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"wrote {OUT}: {len(total)} steps = {len(total) * step / 3600:.1f} h, days {out['days']}")
    print(f"spike: day {day} ({out['days'][day]}), trace hour {hour:.2f} = {start_s:.0f} s after step 0 "
          f"({start_s / 60:.1f} min), peak {total[(rel >= 0) & (shape > 0)].max():.1f} req/s")
    for d in range(DAYS):
        r = total[d * per_day:(d + 1) * per_day]
        print(f"  day {d} {out['days'][d]} min {r.min():.1f} max {r.max():.1f} mean {r.mean():.1f}")


if __name__ == "__main__":
    main()
