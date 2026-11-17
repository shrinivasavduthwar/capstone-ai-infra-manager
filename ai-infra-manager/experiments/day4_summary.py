"""Summarise one Day 4 live scenario from the loop's JSONL (measured values only).

    python -m experiments.day4_summary experiments/results/day4_a.jsonl [--reasons HH:MM:SS ...]

Prints every pass with an action (status + message), every verification event, failures seen,
and the full decision reasons for the passes given with --reasons (default: every executed action).
"""
import json
import sys


def main(path, reason_times=None):
    passes = [json.loads(l) for l in open(path) if l.strip()]
    print(f"{len(passes)} passes {passes[0]['time'][11:19]}Z - {passes[-1]['time'][11:19]}Z")
    print("\n## actions")
    for p in passes:
        a = p.get("action")
        if a:
            d = p["decision"]
            print(f"  {p['time'][11:19]} {d['action']} {d['params']} -> {a['status']}: {a['message'][:150]}")
    print("\n## verification")
    for p in passes:
        for v in p.get("verification") or []:
            print(f"  {p['time'][11:19]} action {v['action_id']} {v['action']} {v['params']} worse={v['worse']} "
                  f"revert={v.get('revert', '-')} before={v['before']} after={v['after']}")
    print("\n## failures (first time each type was seen)")
    seen = set()
    for p in passes:
        for f in p.get("failures") or []:                # "severity type target"
            if f not in seen:
                seen.add(f)
                print(f"  {p['time'][11:19]} {f}")
    print("\n## monitoring problems (first time)")
    seen = set()
    for p in passes:
        for pr in (p.get("monitoring") or {}).get("problems", []):
            k = pr if isinstance(pr, str) else json.dumps(pr)[:80]
            if k not in seen:
                seen.add(k)
                print(f"  {p['time'][11:19]} {k[:140]}")
    wanted = set(reason_times or [p["time"][11:19] for p in passes if p.get("action")])
    print("\n## decision reasons")
    for p in passes:
        if p["time"][11:19] in wanted:
            d = p["decision"]
            print(f"\n  {p['time'][11:19]} {d['action']} {d['params']}")
            for r in d["reasons"]:
                print(f"    - {r}")


if __name__ == "__main__":
    args = sys.argv[1:]
    main(args[0], args[2:] if len(args) > 1 and args[1] == "--reasons" else None)
