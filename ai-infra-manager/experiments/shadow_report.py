"""Summarise a shadow run of the agent loop (recommend mode) against a load run.

    python -m experiments.shadow_report experiments/results/shadow_night2.jsonl LOCUST_LOG > report.md

LOCUST_LOG: the Locust pod log (its "segment" JSON lines say which segment was normal/overload).
Only measured values from the loop's own JSON lines are used.
"""

import json
import sys
from collections import Counter
from datetime import datetime


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def segment_at(segs, t):
    cur = None
    for s in segs:
        if when(s["time"]) <= t:
            cur = s
    return cur


def main(path, locust_log):
    passes = [json.loads(l) for l in open(path) if l.strip()]
    segs = [json.loads(l) for l in open(locust_log) if '"event": "segment"' in l]
    out = ["# Shadow run: agent loop in recommend mode", "",
           f"Source: `{path}` ({len(passes)} passes, {passes[0]['time'][11:19]}Z to {passes[-1]['time'][11:19]}Z). "
           "Nothing was executed: every non-wait decision was stored as a recommendation.", ""]
    statuses = Counter((p.get("action") or {}).get("status", "none (wait)") for p in passes)
    out += ["## Outcome counts", "", "| decision | passes |", "|---|---|"]
    for k, v in Counter((p["decision"]["action"], json.dumps(p["decision"]["params"])) for p in passes).most_common():
        out.append(f"| {k[0]} {k[1]} | {v} |")
    out += ["", f"Action statuses: {dict(statuses)}", ""]
    out += ["## Timeline", "", "| time (UTC) | load segment | req/s | p95 | pods (spec/avail) | decision |",
            "|---|---|---|---|---|---|"]
    for p in passes:
        t = when(p["time"])
        s = segment_at(segs, t)
        seg = f"{s['kind']} {s['shape']} {s['strength']}" if s else "-"
        d = p["demand"]
        p95 = f"{d['p95'] * 1000:.0f} ms" if d.get("p95") is not None else "n/a"
        rps = f"{d['rps_1m']:.1f}" if d.get("rps_1m") is not None else "n/a"
        st = p["state"]
        out.append(f"| {p['time'][11:19]} | {seg} | {rps} | {p95} | {st.get('replicas_spec')}/"
                   f"{st.get('replicas_available')} | {p['decision']['action']} {p['decision']['params'] or ''} |")
    errors = [p for p in passes if p.get("errors")]
    out += ["", f"Passes with collector errors: {len(errors)}"]
    for p in errors[:5]:
        out.append(f"- {p['time'][11:19]}Z: {p['errors']}")
    print("\n".join(out))


if __name__ == "__main__":
    main(*sys.argv[1:3])
