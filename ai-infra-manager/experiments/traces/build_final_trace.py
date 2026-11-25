"""Final-run schedule (docs/final_protocol.md section 2): the RESERVED days, three repeats in one file.

    python experiments/traces/build_final_trace.py download   fetch the reserved days (2026-11-27, user's go only)
    python experiments/traces/build_final_trace.py            -> experiments/traces/final_trace.json
    python experiments/traces/build_final_trace.py --dry-run OUT
        the same code on SUBSTITUTE days (each reserved day -> the same weekday one week earlier, 2026-11-07..13,
        Night 3 days in the Night 3 raw file); writes OUT only, never final_trace.json, and reads no reserved hour.

Layout: one block of THREE whole compressed days per repeat (W, D, the next day), so a repeat's block starts at
offset_s = 3 x 3600 x index and Locust's day / position logging stays meaningful:
  r1: W 2026-11-16, D 2026-11-17 (+ spike), tail = first 20 min of 2026-11-18
  r2: W 2026-11-18, D 2026-11-19 (+ spike), tail = first 20 min of 2026-11-20
  r3: W 2026-11-14, D 2026-11-15 (+ spike), tail = first 20 min of 2026-11-16
Compression and flash sale exactly as night3 (build_trace.py: 60 min per day, 15-s steps, PCHIP through mid-hour
values, one scale for all days, AR(1) noise), computed ONCE on the continuous 7 days 11-14..11-20 (noise seed 8), then
cut into the blocks: a day that appears twice (11-16, 11-18) is identical in both. The spike is the pilot's (D hour
18.0, +120 req/s, 20 / 150 / 30 s, cap 330). The builder checks completeness (every hour present) and prints no
traffic values of the reserved days (protocol: they are not looked at before the final runs).
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator

import build_trace as bt

HERE = Path(__file__).parent
FIRST, NDAYS = "2026-11-14", 7
RAW = HERE / "wikimedia_de_hourly_2026-11-13T23_2026-11-21T00.json"
URL = bt.API + "2026111323/2026112100"
OUT = HERE / "final_trace.json"
REPEATS = {"r1": ("2026-11-16", "2026-11-17", "2026-11-18"), "r2": ("2026-11-18", "2026-11-19", "2026-11-20"),
           "r3": ("2026-11-14", "2026-11-15", "2026-11-16")}
TAIL_STEPS = 80
SPIKE_HOUR, EXTRA, UP, HOLD, DOWN, CAP = 18.0, 120.0, 20, 150, 30, 330.0
SEED = 8
RESERVED = {f"2026-11-{d}" for d in range(14, 22)}
SUBSTITUTE_SHIFT = timedelta(days=-7)               # dry run: same weekday, Night 3 days 11-07..11-13


def days_list(first=FIRST, n=NDAYS):
    t0 = datetime.strptime(first, "%Y-%m-%d")
    return [(t0 + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(n)]


def hourly(dry_run: bool) -> tuple[dict, datetime]:
    """{hour: views} for the 7 days (+ the edge hours if present) and the first hour. Dry run: the substitute week
    from the Night 3 raw file, with every reserved hour removed before anything else touches it."""
    if dry_run:
        items = json.loads((HERE / bt.PRESETS["night3"]["raw"]).read_text())["items"]
        hours = {datetime.strptime(i["timestamp"], "%Y%m%d%H"): i["views"] for i in items}
        hours = {h: v for h, v in hours.items() if h.strftime("%Y-%m-%d") not in RESERVED}
        return hours, datetime.strptime(FIRST, "%Y-%m-%d") + SUBSTITUTE_SHIFT
    if not RAW.exists():
        raise SystemExit(f"{RAW.name} missing: run `python experiments/traces/build_final_trace.py download` first")
    items = json.loads(RAW.read_text())["items"]
    return {datetime.strptime(i["timestamp"], "%Y%m%d%H"): i["views"] for i in items}, datetime.strptime(FIRST, "%Y-%m-%d")


def complete(hours: dict, t0: datetime) -> list[str]:
    """Missing hours of the 7 days (the builder refuses to run with any)."""
    return [(t0 + timedelta(hours=h)).strftime("%Y-%m-%dT%H") for h in range(NDAYS * 24)
            if t0 + timedelta(hours=h) not in hours]


def compress(hours: dict, t0: datetime) -> dict:
    """build_trace.main's rules on the continuous 7 days -> per-day arrays (target, base, flash)."""
    xs, ys = [], []
    for h in range(-1, NDAYS * 24 + 1):
        t = t0 + timedelta(hours=h)
        if t in hours:
            xs.append(h + 0.5)
            ys.append(hours[t])
    curve = PchipInterpolator(xs, ys)
    per_day = bt.DAY_MINUTES * 60 // bt.STEP_S
    n = NDAYS * per_day
    views = curve(np.arange(n) * (24.0 / per_day))
    sec_in_day = (np.arange(n) % per_day) * bt.STEP_S
    rel = sec_in_day - bt.FLASH_AT_HOUR / 24 * bt.DAY_MINUTES * 60
    up = np.clip(rel / bt.FLASH_RAMP_S, 0, 1)
    down = np.clip((bt.FLASH_RAMP_S * 2 + bt.FLASH_HOLD_S - rel) / bt.FLASH_RAMP_S, 0, 1)
    flash = bt.FLASH_EXTRA * np.where((rel >= 0) & (rel <= 2 * bt.FLASH_RAMP_S + bt.FLASH_HOLD_S), np.minimum(up, down), 0.0)
    unit = views / views.max()
    scale_rps = min(bt.BASE_PEAK, float(np.min((bt.MAX_TOTAL - flash) / unit)))
    base = unit * scale_rps
    rng = np.random.default_rng(SEED)
    noise = np.zeros(n)
    eps = rng.normal(0, bt.NOISE_SD * np.sqrt(1 - bt.NOISE_PHI ** 2), n)
    for k in range(1, n):
        noise[k] = bt.NOISE_PHI * noise[k - 1] + eps[k]
    target = np.maximum(bt.MIN_RPS, (base + flash) * (1 + noise))
    names = days_list()
    return {"per_day": per_day, "views_per_rps": round(views.max() / scale_rps, 2),
            "days": {d: (target[i * per_day:(i + 1) * per_day], base[i * per_day:(i + 1) * per_day],
                         flash[i * per_day:(i + 1) * per_day]) for i, d in enumerate(names)}}


def spike_shape(per_day: int) -> np.ndarray:
    """+EXTRA req/s in the block's day 1 (D) at SPIKE_HOUR; zero elsewhere (3 days per block)."""
    t = np.arange(3 * per_day) * bt.STEP_S
    rel = t - (per_day * bt.STEP_S + SPIKE_HOUR / 24 * bt.DAY_MINUTES * 60)
    return EXTRA * np.where((rel >= 0) & (rel <= UP + HOLD + DOWN),
                            np.minimum(np.clip(rel / UP, 0, 1), np.clip((UP + HOLD + DOWN - rel) / DOWN, 0, 1)), 0.0)


def build(dry_run: bool = False) -> dict:
    hours, t0 = hourly(dry_run)
    missing = complete(hours, t0)
    if missing:
        raise SystemExit(f"incomplete source: {len(missing)} hours missing, first {missing[:3]}")
    c = compress(hours, t0)
    per_day = c["per_day"]
    sp = spike_shape(per_day)
    target, flash, spike, days, reps = [], [], [], [], {}
    for i, (r, (w, d, nxt)) in enumerate(REPEATS.items()):
        blk = np.concatenate([c["days"][x][0] for x in (w, d, nxt)])
        tot = np.minimum(blk + sp, np.maximum(blk, CAP))
        target += [round(float(v), 2) for v in tot]
        flash += [round(float(v), 2) for x in (w, d, nxt) for v in c["days"][x][2]]
        spike += [round(float(v), 2) for v in sp]
        days += [w, d, nxt]
        reps[r] = {"offset_s": i * 3 * per_day * bt.STEP_S, "w": w, "d": d, "tail_from": nxt, "tail_steps": TAIL_STEPS}
    out = {"source": "Wikimedia Analytics Pageviews API, de.wikipedia, all-access, agent=user, hourly",
           "source_url": URL, "licence": "CC0 1.0 (Wikimedia pageview data)",
           "downloaded": datetime.fromtimestamp(RAW.stat().st_mtime).strftime("%Y-%m-%d") if not dry_run else None,
           "day_minutes": bt.DAY_MINUTES, "step_s": bt.STEP_S, "base_peak_rps": bt.BASE_PEAK,
           "views_per_rps": c["views_per_rps"],
           "flash": {"at_trace_hour": bt.FLASH_AT_HOUR, "extra_rps": bt.FLASH_EXTRA, "ramp_s": bt.FLASH_RAMP_S,
                     "hold_s": bt.FLASH_HOLD_S},
           "noise": {"sd": bt.NOISE_SD, "phi": bt.NOISE_PHI, "seed": SEED}, "min_rps": bt.MIN_RPS,
           "built_from": "build_final_trace.py: 7 continuous days 2026-11-14..20, blocks of 3 days per repeat",
           "days": days, "warmup_days": 1, "repeats": reps,
           "spike": {"day_index_in_block": 1, "at_trace_hour": SPIKE_HOUR, "extra_rps": EXTRA, "up_s": UP,
                     "hold_s": HOLD, "down_s": DOWN, "cap_rps": CAP},
           "target_rps": target, "flash_rps": flash, "spike_rps": spike}
    if dry_run:
        out["dry_run"] = {"substitute_days": days_list((datetime.strptime(FIRST, "%Y-%m-%d") + SUBSTITUTE_SHIFT)
                                                       .strftime("%Y-%m-%d")),
                          "note": "NOT the final trace: same weekdays one week earlier (Night 3 days)"}
    return out


def download():
    """The reserved days, once (2026-11-27, after the user's go). Generic client name, nothing personal sent."""
    import requests
    r = requests.get(URL, headers={"User-Agent": "capstone-trace-builder/1.0"}, timeout=60)
    r.raise_for_status()
    n = len(r.json().get("items", []))
    RAW.write_bytes(r.content)
    print(f"wrote {RAW.name}: {n} hourly items ({len(r.content)} bytes)")


def main(argv):
    if argv[:1] == ["download"]:
        return download()
    dry = argv[:1] == ["--dry-run"]
    out_path = Path(argv[1]) if dry else OUT
    if dry and out_path.resolve() == OUT.resolve():
        raise SystemExit("a dry run never writes final_trace.json")
    out = build(dry)
    out_path.write_text(json.dumps(out, separators=(",", ":")))
    t = np.asarray(out["target_rps"])
    print(f"wrote {out_path} ({out_path.stat().st_size} bytes): {len(t)} steps, repeats "
          f"{ {r: v['offset_s'] for r, v in out['repeats'].items()} }, max <= cap {CAP:.0f}: {bool(t.max() <= CAP)}"
          + (" [DRY RUN, substitute days]" if dry else ""))


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    main(sys.argv[1:])
