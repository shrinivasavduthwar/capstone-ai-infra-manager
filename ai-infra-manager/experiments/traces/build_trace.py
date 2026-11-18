"""Build a replay schedule (Night 3, Night 4) from a real public traffic trace (offline, deterministic).
Night 4 (preset night4): the same rules on 12 UNSEEN days, 2026-10-13..24 (see PRESETS).


Source: Wikimedia Analytics Pageviews API, hourly aggregate page views of German Wikipedia
(de.wikipedia, all-access, agent=user), 2026-11-02 00:00 to 2026-11-15 23:00 UTC, downloaded
2026-11-18 from
  https://wikimedia.org/api/rest_v1/metrics/pageviews/aggregate/de.wikipedia/all-access/user/hourly/2026110200/2026111523
Licence: Wikimedia pageview data is published under CC0 1.0 (public domain dedication).
Window chosen after the end of daylight saving time (2026-10-25) so the UTC daily curve does not
shift by an hour; 336 hours, no gaps (checked).

Replay (Night 3): the 12 real days 2026-11-02 .. 2026-11-13, each compressed to DAY_MINUTES real
minutes (one trace hour = 2.5 real minutes), sampled every 15 s:
  base(t)  = monotone cubic (PCHIP) interpolation through the hourly values (placed at mid-hour),
             scaled (one factor for all days) so the largest base <= BASE_PEAK and base + flash
             <= MAX_TOTAL req/s everywhere (the weekend midday base is high)
  flash(t) = a recurring "flash sale" at the same compressed time every day: trace time
             FLASH_AT_HOUR (UTC), +FLASH_EXTRA req/s, 30 s ramp up, 90 s hold, 30 s ramp down
  noise    = smooth multiplicative AR(1) noise, sd NOISE_SD, seed SEED
  target   = max(MIN_RPS, (base + flash) * (1 + noise))
The output (night3_trace.json) is the ground-truth OFFERED load: Locust replays it, the
evaluation uses it, the agents never see it.

    python experiments/traces/build_trace.py night3   -> experiments/traces/night3_trace.json
    python experiments/traces/build_trace.py night4   -> experiments/traces/night4_trace.json
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator

HERE = Path(__file__).parent
API = "https://wikimedia.org/api/rest_v1/metrics/pageviews/aggregate/de.wikipedia/all-access/user/hourly/"
# One preset per night. first_hour_utc = the UTC hour where compressed day 0 starts. The day frame
# is Night 3's: UTC hours of CET days (local = UTC+1). October is CEST (local = UTC+2), so its
# days start one UTC hour earlier (23:00 the evening before): the local daily curve then sits at
# the same compressed time (checked: every day peaks at frame hour 20, trough at 3).
PRESETS = {
    "night3": {"raw": "wikimedia_de_hourly_2026-11-02_2026-11-15.json", "out": "night3_trace.json",
               "first_hour_utc": "2026-11-02T00", "frame_shift_h": 0, "seed": 3, "downloaded": "2026-11-18",
               "url": API + "2026110200/2026111523"},
    "night4": {"raw": "wikimedia_de_hourly_2026-10-12T23_2026-10-24T22.json", "out": "night4_trace.json",
               "first_hour_utc": "2026-10-12T23", "frame_shift_h": 1, "seed": 4, "downloaded": "2026-11-18",
               "url": API + "2026101223/2026102422"},
}
DAYS = 12
DAY_MINUTES = 60
STEP_S = 15
BASE_PEAK = 270.0
FLASH_AT_HOUR, FLASH_EXTRA = 12.5, 90.0          # 12:30 trace time
MAX_TOTAL = 290.0                               # base + flash never above this (before noise)
FLASH_RAMP_S, FLASH_HOLD_S = 30, 90
NOISE_SD, NOISE_PHI = 0.03, 0.9           # noise seed: per preset
MIN_RPS = 3.0


def main(name="night3"):
    p = PRESETS[name]
    RAW, OUT, SEED = HERE / p["raw"], HERE / p["out"], p["seed"]
    items = json.loads(RAW.read_text())["items"]
    t0 = datetime.strptime(p["first_hour_utc"], "%Y-%m-%dT%H")
    hours = {datetime.strptime(i["timestamp"], "%Y%m%d%H"): i["views"] for i in items}
    # hourly values at mid-hour, one extra hour on each side for the interpolation edges
    xs, ys = [], []
    for h in range(-1, DAYS * 24 + 1):
        t = t0 + timedelta(hours=h)
        if t in hours:
            xs.append(h + 0.5)
            ys.append(hours[t])
    curve = PchipInterpolator(xs, ys)
    steps_per_day = DAY_MINUTES * 60 // STEP_S
    n = DAYS * steps_per_day
    trace_hour = np.arange(n) * (24.0 / steps_per_day)                  # trace hours since FIRST_DAY 00:00
    views = curve(trace_hour)
    # flash sale (real seconds within the compressed day)
    sec_in_day = (np.arange(n) % steps_per_day) * STEP_S
    start = FLASH_AT_HOUR / 24 * DAY_MINUTES * 60
    rel = sec_in_day - start
    up = np.clip(rel / FLASH_RAMP_S, 0, 1)
    down = np.clip((FLASH_RAMP_S * 2 + FLASH_HOLD_S - rel) / FLASH_RAMP_S, 0, 1)
    flash_shape = np.where((rel >= 0) & (rel <= 2 * FLASH_RAMP_S + FLASH_HOLD_S), np.minimum(up, down), 0.0)
    flash = FLASH_EXTRA * flash_shape
    # one scale for all days: largest base <= BASE_PEAK and base + flash <= MAX_TOTAL everywhere
    unit = views / views.max()
    scale_rps = min(BASE_PEAK, float(np.min((MAX_TOTAL - flash) / unit)))
    base = unit * scale_rps
    scale = scale_rps / views.max()
    rng = np.random.default_rng(SEED)
    noise = np.zeros(n)
    eps = rng.normal(0, NOISE_SD * np.sqrt(1 - NOISE_PHI ** 2), n)
    for k in range(1, n):
        noise[k] = NOISE_PHI * noise[k - 1] + eps[k]
    target = np.maximum(MIN_RPS, (base + flash) * (1 + noise))
    days = [(t0 + timedelta(hours=p["frame_shift_h"], days=d)).strftime("%Y-%m-%d") for d in range(DAYS)]
    out = {"source": "Wikimedia Analytics Pageviews API, de.wikipedia, all-access, agent=user, hourly",
           "source_url": p["url"],
           "licence": "CC0 1.0 (Wikimedia pageview data)", "downloaded": p["downloaded"],
           "days": days, "day_minutes": DAY_MINUTES, "step_s": STEP_S, "base_peak_rps": BASE_PEAK,
           "views_per_rps": round(1 / scale, 2),
           **({"first_hour_utc": p["first_hour_utc"], "frame_shift_h": p["frame_shift_h"]} if name != "night3" else {}),
           "flash": {"at_trace_hour": FLASH_AT_HOUR, "extra_rps": FLASH_EXTRA, "ramp_s": FLASH_RAMP_S,
                     "hold_s": FLASH_HOLD_S, "starts_at_s_in_day": start},
           "noise": {"sd": NOISE_SD, "phi": NOISE_PHI, "seed": SEED}, "min_rps": MIN_RPS,
           "target_rps": [round(float(v), 2) for v in target],
           "base_rps": [round(float(v), 2) for v in base],
           "flash_rps": [round(float(v), 2) for v in flash]}
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    per_day = target.reshape(DAYS, steps_per_day)
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes): {n} steps of {STEP_S} s = {n * STEP_S / 3600:.1f} h, "
          f"{DAYS} days x {DAY_MINUTES} min")
    for d, row in zip(days, per_day):
        base_row = base.reshape(DAYS, steps_per_day)[days.index(d)]
        print(f"  {d} {datetime.strptime(d, '%Y-%m-%d'):%a} min {row.min():6.1f} max {row.max():6.1f} "
              f"base peak {base_row.max():6.1f} mean {row.mean():6.1f} req/s")
    print(f"overall max {target.max():.1f}, mean {target.mean():.1f} req/s; total requests {target.sum() * STEP_S / 1e6:.2f} M")


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else "night3")
