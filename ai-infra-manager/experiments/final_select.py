"""The fixed selection rule of docs/final_protocol.md section 6 (decided 2026-11-25, before validation).

    python -m experiments.final_select experiments/results/pilot_<validation run>   -> experiments/results/final_selection.json

Input: that run's pilot_report.json (experiments/pilot_report.py), window D + 20-min tail ("D_tail").
  1. eligible = candidate run completed and SLA seconds <= b's SLA seconds
  2. among the eligible: lowest worker cost; if two are within 3 % on worker cost (|x - y| <= 0.03 x the lower), the
     lower p95 max; then the lower id (c0 < c1 < c1b)
  3. none eligible: c1 if its SLA seconds equal c0's, else c0
The output records every input number, each step and the choice. It never edits the run's own files.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

CANDIDATES = ("c0", "c1", "c1b")            # the id order is the last tie-break
BASELINE = "b"
COST_TIE = 0.03


def primary(v: dict) -> dict | None:
    return v.get("D_tail") or None


def select(report: dict) -> dict:
    ms = report["methods"]
    steps = []
    if BASELINE not in ms or primary(ms[BASELINE]) is None:
        raise ValueError("b's D + tail window is missing: the rule cannot be applied")
    b_sla = primary(ms[BASELINE])["sla_violation_s"]
    rows = {}
    for c in CANDIDATES:
        w = primary(ms[c]) if c in ms else None
        rows[c] = None if w is None else {"sla_violation_s": w["sla_violation_s"], "web_worker_usd": w["web_worker_usd"],
                                          "web_worker_hours": w["web_worker_hours"], "p95_max_ms": w["p95_max_ms"]}
    eligible = [c for c in CANDIDATES if rows[c] is not None and rows[c]["sla_violation_s"] <= b_sla]
    steps.append(f"b SLA seconds (D + tail) = {b_sla}; eligible (completed and SLA <= b): {eligible or 'none'}")
    if eligible:
        cheapest = min(eligible, key=lambda c: (rows[c]["web_worker_usd"], CANDIDATES.index(c)))
        lo = rows[cheapest]["web_worker_usd"]
        tied = [c for c in eligible if rows[c]["web_worker_usd"] - lo <= COST_TIE * lo]
        steps.append(f"lowest worker cost: {cheapest} (${lo:.4f}); within 3 %: {tied}")
        if len(tied) > 1:
            choice = min(tied, key=lambda c: (rows[c]["p95_max_ms"], CANDIDATES.index(c)))
            steps.append(f"tie-break on p95 max: " + ", ".join(f"{c} {rows[c]['p95_max_ms']} ms" for c in tied) + f" -> {choice}")
        else:
            choice = cheapest
    else:
        c0, c1 = rows.get("c0"), rows.get("c1")
        choice = "c1" if c0 and c1 and c1["sla_violation_s"] == c0["sla_violation_s"] else "c0"
        steps.append(f"no eligible candidate: c1 if its SLA seconds equal c0's, else c0 -> {choice}")
    return {"rule": "docs/final_protocol.md section 6 (fixed 2026-11-25)", "window": "D + 20-min tail",
            "baseline": {"method": BASELINE, "sla_violation_s": b_sla, "web_worker_usd": primary(ms[BASELINE])["web_worker_usd"]},
            "candidates": rows, "steps": steps, "choice": choice}


def main(run_dir: str):
    d = Path(run_dir)
    out = select(json.loads((d / "pilot_report.json").read_text()))
    out["source"] = str(d / "pilot_report.json")
    target = Path(__file__).resolve().parent / "results" / "final_selection.json"
    if target.exists():
        raise SystemExit(f"{target} exists: the selection is made once (delete it only to void it, and say why)")
    target.write_text(json.dumps(out, indent=1))
    print("\n".join(out["steps"]), f"\nchoice: {out['choice']}", sep="")


if __name__ == "__main__":
    main(sys.argv[1])
