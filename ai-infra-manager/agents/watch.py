"""Detection watcher: runs the three agents (same code as run_once, read-only) every
INTERVAL seconds and logs when each failure is first detected and when it resolves.

    python -m agents.watch --out experiments/results/watch.jsonl [--interval 15]

One JSON line per pass: time, monitoring status, open failures, NEW detections (with the
pass time = detection time), resolved failures, recovery's top proposal, and the
deployment state (to see whether Kubernetes healed things by itself). Stop with Ctrl+C
or kill. It changes nothing: no actions are executed.
"""

import json
import signal
import sys
import time
from datetime import datetime, timezone

from agents import monitoring, recovery
from agents.failure import FailureAgent, collect_observation
from core.metrics import get_current_metrics


def one_pass(agent: FailureAgent) -> dict:
    started = datetime.now(timezone.utc)
    snapshot = get_current_metrics()
    obs = collect_observation()
    observed = datetime.now(timezone.utc)          # data is at least this fresh: use it as the pass time
    mon = monitoring.run(snapshot)
    fail = agent.run(obs, observed)
    rec = recovery.run(fail)
    ctx = fail.findings["context"]
    pods = [{"pod": p["metadata"]["name"], "phase": p["status"].get("phase"),
             "restarts": sum(c.get("restartCount", 0) for c in p["status"].get("containerStatuses", []))}
            for p in obs["pods"]]
    return {
        "time": observed.isoformat(),
        "pass_started": started.isoformat(),
        "monitoring": mon.status,
        "monitoring_problems": mon.findings["problems"],
        "failure_status": fail.status,
        "open": [f"{f['type']}:{f['target']}" for f in fail.findings["failures"]],
        "new": [{"type": f["type"], "target": f["target"], "severity": f["severity"],
                 "first_seen": f["first_seen"], "evidence": f["evidence"]}
                for f in fail.findings["failures"] if f["new"]],
        "resolved": fail.findings["resolved"],
        "proposal": rec.proposed_action,
        "proposals": [{"action": p["action"], "params": p["params"], "confidence": p["confidence"],
                       "reasons": p["reasons"], "followup": p["followup"]} for p in rec.findings["proposals"]],
        "state": {"desired": ctx["replicas_spec"], "available": ctx["replicas_available"],
                  "image": ctx["current_image"], "pods": pods,
                  "nodes": [(n["metadata"]["name"],
                             next((c["status"] for c in n["status"]["conditions"] if c["type"] == "Ready"), "?"))
                            for n in obs["nodes"]],
                  "asg": [i["InstanceId"] for i in obs["asg_instances"]]},
        "pass_seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 2),
    }


def main():
    args = sys.argv[1:]
    out = args[args.index("--out") + 1] if "--out" in args else "experiments/results/watch.jsonl"
    interval = float(args[args.index("--interval") + 1]) if "--interval" in args else 15.0
    agent = FailureAgent()                      # fresh memory: every failure in this run is "new" once
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"watching every {interval:.0f} s -> {out}", flush=True)
    with open(out, "a") as f:
        while True:
            t0 = time.time()
            try:
                line = one_pass(agent)
            except Exception as e:                 # a failed pass is logged, the watch continues
                line = {"time": datetime.now(timezone.utc).isoformat(), "error": f"{type(e).__name__}: {e}"}
            f.write(json.dumps(line, default=str) + "\n")
            f.flush()
            for n in line.get("new", []):
                print(f"{line['time']} NEW {n['severity']} {n['type']} {n['target']}", flush=True)
            for r in line.get("resolved", []):
                print(f"{line['time']} RESOLVED {r['type']} {r['target']}", flush=True)
            time.sleep(max(0.0, interval - (time.time() - t0)))


if __name__ == "__main__":
    main()
