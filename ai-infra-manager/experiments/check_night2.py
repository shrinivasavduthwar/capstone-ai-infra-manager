"""Offline checks for the mixed_night2 shape and the STOP_AT fail-safe (no cluster needed).

Runs inside the same Locust image as the cluster:
    docker run --rm -v "$PWD/experiments:/x" -w /x --entrypoint python locustio/locust:2.47.0 check_night2.py
"""

import os
import sys
import time

os.environ.update({"LOAD_SHAPE": "mixed_night2", "PEAK_USERS": "540", "BASE_USERS": "81",
                   "NORMAL_BASE_USERS": "15", "NORMAL_PEAK_USERS": "150", "SEED": "11",
                   "NIGHT_MINUTES": "660"})
import locustfile as lf  # noqa: E402

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


# ---- schedule (full night) ----
plan = lf.night2_schedule(11, 660, 15, 150, 81, 540)
kinds = [s["kind"] for s in plan]
total = sum(s["length"] for s in plan)
over = sum(s["length"] for s in plan if s["kind"] == "overload")
check(total == 660 * 60, f"total length {total / 60:.0f} min == 660")
check(abs(over / total - 0.40) < 0.01, f"overload share {over / total:.3f} ~ 0.40")
check(kinds[0] == kinds[-1] == "normal", "starts and ends with a normal segment")
check(all(a != b for a, b in zip(kinds, kinds[1:])), "normal and overload strictly alternate")
check(sum(1 for s in plan if s["shape"] == "spike") == 5, "5 single spikes")
check(all(20 * 60 <= s["length"] <= 40 * 60 for s in plan if s["kind"] == "normal"), "normal segments 20-40 min")
check(all(0.61 <= s["strength"] <= 1.0 for s in plan if s["kind"] == "overload"), "overload strength 0.61-1.0")
check(plan == lf.night2_schedule(11, 660, 15, 150, 81, 540), "same seed -> same schedule")

# ---- simulate the shape tick over the whole night ----
shape = lf.Shape()
clock = {"t": 0.0}
shape.get_run_time = lambda: clock["t"]
users, start = [], 0
seg_max = {}
while clock["t"] < 660 * 60:
    u, _ = shape.tick()
    users.append(u)
    seg_max[shape.plan_index] = max(seg_max.get(shape.plan_index, 0), u)
    clock["t"] += 15
normal_max = max(seg_max[i] for i, s in enumerate(plan) if s["kind"] == "normal")
over_peaks = [seg_max[i] for i, s in enumerate(plan) if s["kind"] == "overload"]
cap_users = round(225.79 * 1.594)                 # users at measured server capacity (4 pods)
check(normal_max <= 152, f"normal max {normal_max} users <= 150 (+noise) ~ 94 req/s < 2-pod capacity")
check(min(over_peaks) >= cap_users - 2, f"every overload segment peaks >= server capacity ({min(over_peaks)} >= {cap_users})")
check(max(over_peaks) <= 542, f"overload peak max {max(over_peaks)} <= 540 (+noise)")
for i, s in enumerate(plan):
    if s["shape"] == "spike":
        check(seg_max[i] >= 0.9 * (81 + (540 - 81) * s["strength"]), f"spike {i} reaches its peak ({seg_max[i]} users)")

# ---- 10-minute test schedule ----
short = lf.night2_schedule(11, 10, 15, 150, 81, 540)
check(abs(sum(s["length"] for s in short) - 600) <= 30, f"test schedule ~600 s ({sum(s['length'] for s in short)})")

# ---- STOP_AT fail-safe ----
lf.STOP_AT = time.time() - 1
u, _ = shape.tick()
check(u == 0, "after STOP_AT the shape returns 0 users (and keeps running)")

print("\nALL OK" if not failures else f"\n{len(failures)} FAILED")
sys.exit(1 if failures else 0)
