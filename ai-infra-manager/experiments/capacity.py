"""Capacity test: for each replica count, step Locust users up until p95 > 300 ms
(two samples in a row) or 5xx errors appear, and record the last point inside the SLA.

    python -m experiments.capacity 1 2 3 4

Needs: Locust pinned to a worker (experiments/overload.sh isolate), the cycler at 0,
Prometheus on localhost:9090. Writes results/capacity_samples.csv (every 15 s sample)
and results/capacity.csv (one row per replica count). All values are measured.
"""

import csv
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from core.metrics import QUERIES, prom_value

RESULTS = Path(__file__).resolve().parent / "results"
SLA = 0.30
STEP_SECONDS = 75
SAMPLE_SECONDS = 15
Q = {
    "request_rate": QUERIES["request_rate"],
    "p95": QUERIES["p95_latency"],
    "web_cpu_cores": QUERIES["cpu_cores"],
    "cpu_util": QUERIES["cpu_util"],
    "server_cpu_busy": QUERIES["node_cpu_busy"],
    "errors_5xx": 'sum(rate(http_requests_total{namespace="demo",status="5xx"}[1m]))',
    "locust_cpu": 'sum(rate(container_cpu_usage_seconds_total{namespace="loadgen",pod=~"locust-.*",container!=""}[1m]))',
    "replicas_available": QUERIES["replicas"],
}


def sh(cmd: str) -> str:
    return subprocess.run(cmd, shell=True, check=True, capture_output=True, text=True).stdout


def locust_users() -> int | None:
    out = sh("kubectl -n loadgen logs deploy/locust --tail=50 2>/dev/null || true")
    steps = [json.loads(l) for l in out.splitlines() if '"step"' in l]
    return steps[-1]["users"] if steps else None


def run(replicas: int, writer) -> dict:
    # First attempt (10R, +5R) hit the time cap at 1 replica still inside the SLA
    # (38.9 req/s, p95 0.229 s at 55 users), so steps are bigger now.
    start_users, step_users, max_users = 20 * replicas, 10 * replicas, 150 * replicas
    print(f"\n=== {replicas} replica(s): users {start_users} +{step_users} every {STEP_SECONDS} s", flush=True)
    sh(f"kubectl -n demo scale deploy/web --replicas={replicas}")
    sh("kubectl -n demo rollout status deploy/web --timeout=180s")
    sh("kubectl -n loadgen set env deploy/locust LOAD_SHAPE=step SPAWN_RATE=10 "
       f"STEP_START={start_users} STEP_USERS={step_users} STEP_SECONDS={STEP_SECONDS} MAX_USERS={max_users}")
    sh("kubectl -n loadgen scale deploy/locust --replicas=1")
    sh("kubectl -n loadgen rollout status deploy/locust --timeout=180s")
    started, samples, over, reason = time.time(), [], 0, "max time"
    time.sleep(45)                                   # let the first step reach the 1-minute windows
    while time.time() - started < 12 * 60:
        try:
            row = {"time": datetime.now(timezone.utc).isoformat(), "replicas": replicas, "users": locust_users()}
            row.update({k: prom_value(q) for k, q in Q.items()})
        except Exception as e:                      # e.g. port-forward dropped: skip this sample
            print(f"  sample failed: {type(e).__name__}", flush=True)
            time.sleep(SAMPLE_SECONDS)
            continue
        samples.append(row)
        writer.writerow(row)
        p95 = row["p95"] or 0
        print(f"  {row['time'][11:19]} users={row['users']} rps={row['request_rate'] or 0:.1f} "
              f"p95={p95:.3f} cores={row['web_cpu_cores'] or 0:.2f} server_busy={row['server_cpu_busy'] or 0:.2f} "
              f"5xx={row['errors_5xx'] or 0:.2f} locust_cpu={row['locust_cpu'] or 0:.2f}", flush=True)
        over = over + 1 if p95 > SLA else 0
        if over >= 2:
            reason = "p95 > 300 ms twice in a row"
            break
        if (row["errors_5xx"] or 0) > 0.5:
            reason = "5xx errors"
            break
        if row["users"] == max_users and time.time() - started > STEP_SECONDS * (max_users - start_users) / step_users + 90:
            reason = "max users reached"
            break
        time.sleep(SAMPLE_SECONDS)
    sh("kubectl -n loadgen scale deploy/locust --replicas=0")

    first_bad = next((i for i, s in enumerate(samples) if (s["p95"] or 0) > SLA), len(samples))
    ok = [s for s in samples[:first_bad] if s["p95"] is not None]
    best = max(ok, key=lambda s: s["request_rate"] or 0) if ok else None
    bad = samples[first_bad] if first_bad < len(samples) else None
    return {
        "replicas": replicas,
        "max_rps_within_sla": round(best["request_rate"], 2) if best else None,
        "rps_per_pod": round(best["request_rate"] / replicas, 2) if best else None,
        "users_at_max": best["users"] if best else None,
        "p95_at_max": round(best["p95"], 3) if best else None,
        "web_cpu_cores_at_max": round(best["web_cpu_cores"], 3) if best else None,
        "cpu_util_vs_request_at_max": round(best["cpu_util"], 3) if best else None,
        "server_cpu_busy_at_max": round(best["server_cpu_busy"], 3) if best else None,
        "first_violation_rps": round(bad["request_rate"], 2) if bad else None,
        "first_violation_p95": round(bad["p95"], 3) if bad else None,
        "server_cpu_busy_max": round(max(s["server_cpu_busy"] or 0 for s in samples), 3),
        "node_saturated": max(s["server_cpu_busy"] or 0 for s in samples) >= 0.90,
        "locust_cpu_max": round(max(s["locust_cpu"] or 0 for s in samples), 3),
        "stop_reason": reason,
    }


def main():
    counts = [int(a) for a in sys.argv[1:]] or [1, 2, 3, 4]
    if min(counts) < 1:
        raise SystemExit("guardrail: at least 1 replica")
    RESULTS.mkdir(exist_ok=True)
    with open(RESULTS / "capacity_samples.csv", "a", newline="") as f:
        writer = csv.DictWriter(f, ["time", "replicas", "users", *Q], lineterminator="\n")
        if f.tell() == 0:
            writer.writeheader()
        rows = []
        for r in counts:
            rows.append(run(r, writer))
            f.flush()
            print("  ->", rows[-1], flush=True)
            time.sleep(60)                          # cool down between replica counts
    with open(RESULTS / "capacity.csv", "w", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print("\nwrote results/capacity.csv")


if __name__ == "__main__":
    main()
