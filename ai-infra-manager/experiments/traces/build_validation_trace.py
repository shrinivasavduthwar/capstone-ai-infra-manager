"""Validation schedule for the final protocol (docs/final_protocol.md section 2): Night 3 VALIDATION days only.

    python experiments/traces/build_validation_trace.py   -> experiments/traces/validation_trace.json

  day 0 = W (2026-11-10): forecaster warm-up (candidates only; b starts at D)
  day 1 = D (2026-11-11): MEASURED, + the same spike as the pilot (trace hour 18.0, +120 req/s, 20 / 150 / 30 s, cap 330)
  tail  = the first 20 min of 2026-11-10 again (MEASURED, 80 steps): 11-12 is a Night 3 test day and is not used
Never a reserved day (2026-11-14..21). Same compression as night3_trace.json (60 min per day, 15-s steps).
"""
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent
SRC, OUT = HERE / "night3_trace.json", HERE / "validation_trace.json"
W_DAY, D_DAY = "2026-11-10", "2026-11-11"
TAIL_STEPS = 80                                  # 20 min of 15-s steps
SPIKE_HOUR, EXTRA, UP, HOLD, DOWN, CAP = 18.0, 120.0, 20, 150, 30, 330.0
RESERVED = {f"2026-11-{d}" for d in range(14, 22)}


def main():
    src = json.loads(SRC.read_text())
    per_day = src["day_minutes"] * 60 // src["step_s"]
    days = src["days"]
    iw, idd = days.index(W_DAY), days.index(D_DAY)
    assert not {W_DAY, D_DAY} & RESERVED
    x = np.asarray(src["target_rps"], float).reshape(len(days), per_day)
    fl = np.asarray(src["flash_rps"], float).reshape(len(days), per_day)
    target = np.concatenate([x[iw], x[idd], x[iw][:TAIL_STEPS]])
    flash = np.concatenate([fl[iw], fl[idd], fl[iw][:TAIL_STEPS]])
    t = np.arange(len(target)) * src["step_s"]
    start = per_day * src["step_s"] + SPIKE_HOUR / 24 * src["day_minutes"] * 60
    rel = t - start
    shape = np.where((rel >= 0) & (rel <= UP + HOLD + DOWN),
                     np.minimum(np.clip(rel / UP, 0, 1), np.clip((UP + HOLD + DOWN - rel) / DOWN, 0, 1)), 0.0)
    spike = EXTRA * shape
    total = np.minimum(target + spike, np.maximum(target, CAP))
    out = {k: src[k] for k in ("source", "source_url", "licence", "downloaded", "day_minutes", "step_s", "flash", "noise")
           if k in src}
    out.update({"built_from": f"night3_trace.json days {W_DAY} (W), {D_DAY} (D), first 20 min of {W_DAY} (tail)",
                "days": [W_DAY, D_DAY], "warmup_days": 1, "tail": {"steps": TAIL_STEPS, "from_day": W_DAY},
                "spike": {"day_index": 1, "at_trace_hour": SPIKE_HOUR, "starts_at_s": start, "extra_rps": EXTRA,
                          "up_s": UP, "hold_s": HOLD, "down_s": DOWN, "cap_rps": CAP},
                "target_rps": [round(float(v), 2) for v in total], "flash_rps": [round(float(v), 2) for v in flash],
                "spike_rps": [round(float(v), 2) for v in spike]})
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    d = total[: 2 * per_day].reshape(2, per_day)
    print(f"wrote {OUT.name}: {len(total)} steps; W max {d[0].max():.0f}, D max {d[1].max():.0f} req/s, "
          f"tail max {total[2 * per_day:].max():.0f}; spike at D + {SPIKE_HOUR / 24 * 60:.1f} min")


if __name__ == "__main__":
    main()
