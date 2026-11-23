"""Build the Results page data (frontend/src/data/results.json) from the experiment result files. READ-ONLY input.

    python scripts/build_results.py          (run before `npm run build`; the Dockerfile build uses the committed JSON)

Inputs: experiments/results/pilot_*/pilot_report.json (+ planb_samples.csv for the per-method timelines). The final
runs (Nov 26) drop in the same way: any experiments/results/<kind>_<run>/pilot_report.json with methods a/b/c.
The headline sentence is generated from the numbers by fixed rules (no LLM). Prices: the report's own
price_worker_usd_per_hour. Only scenarios that exist in the files are listed.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "experiments" / "results"
OUT = ROOT / "frontend" / "src" / "data" / "results.json"

METHODS = {
    "a": {"name": "Threshold + ASG target tracking", "short": "Threshold + ASG", "ours": False,
          "detail": "every 30 s: CPU / requested > 80 % → +1 pod, < 40 % for 5 min → −1; nodes: AWS ASG target tracking on server CPU 70 %"},
    "b": {"name": "HPA + ASG target tracking", "short": "HPA + ASG", "ours": False,
          "detail": "Kubernetes HPA (CPU 80 % of requests, min 3, max 10) + the same AWS target tracking"},
    "c": {"name": "Our system (hybrid_p1)", "short": "Ours", "ours": True,
          "detail": "the in-cluster agent loop, hybrid_p1, seasonal-naive forecaster, autonomous"},
}
# plain words; the trace is a recorded Wikipedia day compressed to 60 min with the trace builder's flash sale
# (docs/pilot_protocol.md), replayed after a warm-up day
SCENARIO = {"pilot": "Recorded daily traffic (with a flash sale) + one injected spike"}


def best_baseline(m: dict) -> str:
    """Best baseline = least SLA time; ties -> cheaper worker cost. Every Results card compares Ours with it."""
    base = {k: v for k, v in m.items() if k != "c"}
    return min(base, key=lambda k: (base[k]["sla_violation_s"], base[k]["web_worker_usd"]))


def headline(m: dict, repeats: int) -> str:
    c = m["c"]
    bk = best_baseline(m)
    b = m[bk]
    if c["sla_violation_s"] == b["sla_violation_s"]:
        sla = f"matched the best baseline ({METHODS[bk]['short']}) on SLA ({c['sla_violation_s']} s over target)"
    elif c["sla_violation_s"] < b["sla_violation_s"]:
        sla = f"spent less time over target than the best baseline ({METHODS[bk]['short']}): {c['sla_violation_s']} s vs {b['sla_violation_s']} s"
    else:
        sla = f"spent more time over target than the best baseline ({METHODS[bk]['short']}): {c['sla_violation_s']} s vs {b['sla_violation_s']} s"
    pc, pb = c["actions"]["pod_changes"], b["actions"]["pod_changes"]
    if pc <= 0.5 * pb:
        stab = f"with far fewer pod changes ({pc} vs {pb})"
    elif pc < pb:
        stab = f"with fewer pod changes ({pc} vs {pb})"
    elif pc == pb:
        stab = f"with the same number of pod changes ({pc})"
    else:
        stab = f"with more pod changes ({pc} vs {pb})"
    pct = round(100 * (c["web_worker_usd"] - b["web_worker_usd"]) / b["web_worker_usd"])
    cost = ("at about the same worker cost" if pct == 0 else
            f"at about {abs(pct)}% {'higher' if pct > 0 else 'lower'} worker cost")
    runs = "one repeat" if repeats == 1 else f"{repeats} repeats"
    return f"In the pilot ({runs}), our system {sla}, {stab}, {cost}."


def timelines(d: Path) -> dict:
    f = d / "planb_samples.csv"
    if not f.exists():
        return {}
    out: dict[str, list] = {}
    t0: dict[str, str] = {}
    from datetime import datetime
    for r in csv.DictReader(open(f)):
        m, ph = r.get("method"), r.get("phase")
        if ph != "D" or m not in METHODS:
            continue
        t = datetime.fromisoformat(r["time"])
        t0.setdefault(m, r["time"])
        mins = (t - datetime.fromisoformat(t0[m])).total_seconds() / 60
        p95 = float(r["p95"]) * 1000 if r.get("p95") else None
        spec = float(r["replicas_spec"]) if r.get("replicas_spec") else None
        rps = float(r["rps"]) if r.get("rps") else None
        out.setdefault(m, []).append([round(mins, 2), None if p95 is None else round(p95), spec, None if rps is None else round(rps, 1)])
    return out


def main():
    runs = []
    for rep in sorted(RES.glob("*_*/pilot_report.json")):
        d = rep.parent
        j = json.loads(rep.read_text())
        meth = j.get("methods") or {}
        if not all(k in meth for k in METHODS):
            continue
        kind = d.name.split("_", 1)[0]
        repeats = 1
        runs.append({
            "run": d.name.split("_", 1)[1], "kind": kind, "source": str(rep.relative_to(ROOT)).replace("\\", "/"),
            "badge": f"{kind.capitalize()} run ({repeats} repeat{'s' if repeats > 1 else ''})", "repeats": repeats,
            "scenario": SCENARIO.get(kind, kind), "price_worker_usd_per_hour": j.get("price_worker_usd_per_hour"),
            "methods": meth, "best_baseline": best_baseline(meth), "headline": headline(meth, repeats),
            "timelines": timelines(d),
            "measured_day_minutes": round(max(m["samples"] for m in meth.values()) * 15 / 60),
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"methods": METHODS, "runs": runs,
                               "note": "built by scripts/build_results.py from experiments/results (read-only)"}, indent=1))
    for r in runs:
        print(r["run"], "->", r["headline"])


if __name__ == "__main__":
    main()
