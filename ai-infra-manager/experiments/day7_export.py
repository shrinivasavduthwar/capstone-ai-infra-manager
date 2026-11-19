"""Day 7 live test: copy the run's database rows to experiments/results/ (read-only on the DB).

    python -m experiments.day7_export <TRACE_START epoch>

Writes day7_actions.json (every action request from TRACE_START - 10 min to the end + 1 h, incl.
refused and teardown ones) and day7_passes.jsonl (the loop_passes rows: summary + timings, the
dashboard's replay source).
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.db import Action, LoopPass, get_session

R = Path(__file__).parent / "results"


def iso(t):
    return t.isoformat() if t else None


def main(trace_start: float):
    t0 = datetime.fromtimestamp(trace_start, timezone.utc) - timedelta(minutes=10)
    t1 = datetime.fromtimestamp(trace_start, timezone.utc) + timedelta(hours=5, minutes=30)
    with get_session() as s:
        acts = s.query(Action).filter(Action.ts >= t0, Action.ts <= t1).order_by(Action.id).all()
        rows = [{"id": a.id, "ts": iso(a.ts), "decision_id": a.decision_id, "action": a.action, "params": a.params,
                 "requested_by": a.requested_by, "mode": a.mode, "dry_run": a.dry_run, "status": a.status,
                 "message": a.message, "verified": a.verified, "before": a.before, "after": a.after,
                 "s3_key": a.s3_key} for a in acts]
        passes = s.query(LoopPass).filter(LoopPass.ts >= t0, LoopPass.ts <= t1).order_by(LoopPass.id).all()
        with open(R / "day7_passes.jsonl", "w") as f:
            for p in passes:
                f.write(json.dumps({"id": p.id, "ts": iso(p.ts), "decision_id": p.decision_id, "policy": p.policy,
                                    "mode": p.mode, "pass_ms": p.pass_ms, "decide_ms": p.decide_ms,
                                    "summary": p.summary}, default=str) + "\n")
    (R / "day7_actions.json").write_text(json.dumps(rows, indent=1, default=str))
    print(f"day7_actions.json: {len(rows)} actions; day7_passes.jsonl: {len(passes)} passes")


if __name__ == "__main__":
    main(float(sys.argv[1]))
