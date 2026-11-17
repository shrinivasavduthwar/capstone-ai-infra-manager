"""Check the Night 3 trace replay in the Locust image (the locustfile needs locust):

    docker run --rm -v "$PWD/experiments":/mnt/exp:ro -e TRACE_FILE=/mnt/exp/traces/night3_trace.json \
      --entrypoint python locustio/locust:2.47.0 /mnt/exp/check_night3.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import locustfile as lf  # noqa: E402

tr = lf.load_trace(os.environ["TRACE_FILE"])
rps, step = tr["target_rps"], tr["step_s"]
ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(f"{'OK  ' if cond else 'FAIL'} {name} {detail}")


v, k = lf.trace_target(tr, 0)
check("t=0 is the first step", (v, k) == (rps[0], 0), f"{v} {k}")
v, k = lf.trace_target(tr, 7.5)
check("linear between steps", abs(v - (rps[0] + rps[1]) / 2) < 1e-9 and k == 0, f"{v:.3f}")
v, k = lf.trace_target(tr, -30)
check("before the start -> first value", v == rps[0])
v, k = lf.trace_target(tr, (len(rps) - 1) * step + 1)
check("after the end -> None (Locust goes to 0 users)", v is None)
v, k = lf.trace_target(tr, 3600 * 5 + 1875)
check("day 5 flash sale ramp at the same position", k == 5 * 240 + 125, f"step {k} rps {v:.1f}")
check("WAIT_MODE default keeps the old think time", lf.WAIT_MODE == "think")
print("ALL OK" if ok else "SOME CHECKS FAILED")
sys.exit(0 if ok else 1)
