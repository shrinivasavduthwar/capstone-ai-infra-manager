"""Summarise fault tests from experiments/results/fault_log.csv and watch_<fault>.jsonl.

    python -m experiments.fault_analysis            markdown table + details

Detection time = time of the first watcher pass that reported the failure type minus the
fault START time printed by faults.sh. The watcher polls every 15 s and a pass takes
~4-5 s, so detection times have about 15-20 s resolution.
"""

import csv
import json
from datetime import datetime
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results"


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def analyse(row):
    start, end = when(row["start_utc"]), when(row["end_utc"])
    reset = when(row["reset_utc"]) if row["reset_utc"] else None
    path = RESULTS / (row.get("watch_file") or f"watch_{row['fault']}.jsonl")
    passes = [json.loads(l) for l in open(path)] if path.exists() else []
    passes = [p for p in passes if "error" not in p]
    first, proposal_at_first, first_monitoring = {}, None, None
    for p in passes:
        t = when(p["time"])
        if t < start:
            continue
        for n in p["new"]:
            if n["type"] not in first:
                first[n["type"]] = {"detected": t, "seconds": round((t - start).total_seconds()),
                                    "target": n["target"], "evidence": n["evidence"]}
                if proposal_at_first is None:
                    proposal_at_first = p["proposals"]
        if first_monitoring is None and p["monitoring"] != "normal" and t <= (reset or end):
            first_monitoring = {"seconds": round((t - start).total_seconds()), "status": p["monitoring"],
                                "problems": p["monitoring_problems"]}
    window = [p for p in passes if start <= when(p["time"]) <= (reset or end)]
    dipped = any(p["state"]["available"] < p["state"]["desired"] for p in window)
    healed_before_reset = bool(window) and window[-1]["state"]["available"] >= window[-1]["state"]["desired"] \
        and not window[-1]["open"]
    after = [p for p in passes if reset and when(p["time"]) > reset]
    clear_after_reset = next((round((when(p["time"]) - reset).total_seconds()) for p in after if not p["open"]), None)
    max_restarts = max((sum(x["restarts"] for x in p["state"]["pods"]) for p in window), default=0)
    return {"fault": row["fault"] + (" (run 1)" if "-run1" in path.name else ""), "start": start, "first": first, "proposals": proposal_at_first or [],
            "monitoring": first_monitoring, "dipped": dipped, "healed_before_reset": healed_before_reset,
            "clear_after_reset_s": clear_after_reset, "max_restarts": max_restarts, "passes": len(passes)}


def main():
    rows = list(csv.DictReader(open(RESULTS / "fault_log.csv")))
    results = [analyse(r) for r in rows]
    print("| fault | detected | type(s) | detection time | top proposal | self-healed before reset |")
    print("|---|---|---|---|---|---|")
    for r in results:
        types = ", ".join(r["first"]) or "-"
        secs = ", ".join(f"{v['seconds']} s" for v in r["first"].values()) or "-"
        top = r["proposals"][0] if r["proposals"] else None
        prop = f"{top['action']} {top['params'] or ''}".strip() if top else "-"
        print(f"| {r['fault']} | {'yes' if r['first'] else 'no'} | {types} | {secs} | {prop} | "
              f"{'yes' if r['healed_before_reset'] else 'no'} |")
    for r in results:
        print(f"\n### {r['fault']} (start {r['start']:%H:%M:%S}Z, {r['passes']} watcher passes)")
        for t, v in r["first"].items():
            print(f"- {t} on {v['target']} after {v['seconds']} s: {json.dumps(v['evidence'])[:300]}")
        for p in r["proposals"]:
            print(f"- proposal {p['action']} {p['params']} (conf {p['confidence']}): {' | '.join(p['reasons'])}")
            if p.get("followup"):
                print(f"  followup: {p['followup']}")
        if r["monitoring"]:
            m = r["monitoring"]
            print(f"- monitoring first non-normal after {m['seconds']} s: {m['status']} {m['problems']}")
        print(f"- replicas dipped: {r['dipped']}; max total restarts: {r['max_restarts']}; "
              f"failures clear {r['clear_after_reset_s']} s after reset")


if __name__ == "__main__":
    main()
