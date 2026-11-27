"""Build the Results page data (frontend/src/data/results.json) from the experiment result files. READ-ONLY input.

    python scripts/build_results.py          (run before `npm run build`; the Dockerfile build uses the committed JSON)

Main result: the FINAL runs (experiments/results/pilot_final/final_stats.json, written by experiments/final_stats.py:
3 repeats per method on the reserved days, D and D + 20-min tail, mean / sd / 95 % CI / per-repeat values, paired
differences vs b = HPA + ASG). Older single runs (selectable): pilot1 (a / b / c) and val1 (b + the Ours candidates
c0 / c1 / c1b) from their pilot_report.json. Headlines are generated from the numbers by fixed rules (no LLM).
Prices: the report's own price_worker_usd_per_hour. Nothing here is typed in by hand.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "experiments" / "results"
OUT = ROOT / "frontend" / "src" / "data" / "results.json"

METHODS = {
    "a": {"name": "Threshold + ASG target tracking", "short": "Threshold + ASG", "ours": False,
          "detail": "every 30 s: CPU / requested > 80 % → +1 pod, < 40 % for 5 min → −1; nodes: AWS ASG target tracking on server CPU 70 %"},
    "b": {"name": "HPA + ASG target tracking", "short": "HPA + ASG", "ours": False,
          "detail": "Kubernetes HPA (CPU 80 % of requests, min 3, max 10) + the same AWS target tracking"},
    "c": {"name": "Our system (hybrid_p1, frozen c1b)", "short": "Ours", "ours": True,
          "detail": "the in-cluster agent loop, hybrid_p1, seasonal-naive forecaster, autonomous (final: frozen candidate c1b)"},
    "c0": {"name": "Ours, candidate c0", "short": "Ours c0", "ours": True, "detail": "validation candidate c0"},
    "c1": {"name": "Ours, candidate c1", "short": "Ours c1", "ours": True, "detail": "validation candidate c1"},
    "c1b": {"name": "Ours, candidate c1b", "short": "Ours c1b", "ours": True, "detail": "validation candidate c1b"},
}
WINDOWS = {"D": "measured day (60 min)", "D_tail": "measured day + 20-min tail"}
METRICS = ["sla_violation_s", "p95_median_ms", "p95_max_ms", "web_worker_usd", "web_worker_hours", "pod_changes",
           "worker_changes"]
SCENARIO = {"pilot1": "Pilot: recorded daily traffic (with a flash sale) + one injected spike",
            "val1": "Validation: choosing the final version of Ours (validation days)"}


def pct(x: float, base: float) -> int | None:
    return None if not base else round(100 * (x - base) / base)


def final_headline(win: dict, paired: dict, wname: str, d_cost_diffs: list) -> str:
    """Fixed rules on the final numbers. Mentions SLA, cost (with the D-window spread across repeats), pod and node
    changes, every one compared with b = HPA + ASG."""
    c, b = win["c"], win["b"]
    sla_d = list(paired["c-b"]["sla_violation_s"]["values"].values())
    if all(v == 0 for v in sla_d):
        sla = (f"Ours matched HPA + ASG on SLA ({c['sla_violation_s']['mean']:g} s over the target on average, the same "
               f"as the baseline in every repeat)")
    elif paired["c-b"]["sla_violation_s"]["mean"] < 0:
        sla = f"Ours spent less time over the target than HPA + ASG ({c['sla_violation_s']['mean']:g} vs {b['sla_violation_s']['mean']:g} s)"
    else:
        sla = f"Ours spent more time over the target than HPA + ASG ({c['sla_violation_s']['mean']:g} vs {b['sla_violation_s']['mean']:g} s)"
    p = pct(c["web_worker_usd"]["mean"], b["web_worker_usd"]["mean"])
    word = "lower" if p < 0 else "higher" if p > 0 else "the same"
    cost = (f"at {abs(p)}% {word} worker cost (${c['web_worker_usd']['mean']:.4f} vs ${b['web_worker_usd']['mean']:.4f})"
            if p else "at the same worker cost")
    spread = ", ".join(f"{'−' if v < 0 else '+'}${abs(v):.4f}" for v in d_cost_diffs)
    lo, hi = min(abs(v) for v in d_cost_diffs), max(abs(v) for v in d_cost_diffs)
    var = (f"; in the measured day alone the saving varied a lot across repeats ({spread})"
           if hi > 0 and (lo == 0 or hi / lo >= 3) else f"; in the measured day alone: {spread} per repeat")
    pc, pb = c["pod_changes"]["mean"], b["pod_changes"]["mean"]
    pods = (f"far fewer pod changes ({pc:.3g} vs {pb:.3g})" if pc <= 0.5 * pb else
            f"fewer pod changes ({pc:.3g} vs {pb:.3g})" if pc < pb else
            f"the same pod changes ({pc:.3g})" if pc == pb else f"more pod changes ({pc:.3g} vs {pb:.3g})")
    nc, nb = c["worker_changes"]["mean"], b["worker_changes"]["mean"]
    nodes = (f"more node changes ({nc:.3g} vs {nb:.3g})" if nc > nb else
             f"fewer node changes ({nc:.3g} vs {nb:.3g})" if nc < nb else f"the same node changes ({nc:.3g})")
    return f"Final runs, 3 repeats ({WINDOWS[wname]}): {sla}, {cost}{var}. It made {pods} but {nodes}."


def final_block() -> dict | None:
    f = RES / "pilot_final" / "final_stats.json"
    if not f.exists():
        return None
    s = json.loads(f.read_text())
    rep = json.loads((RES / "pilot_final" / "pilot_report.json").read_text())
    pm, pd_ = s["per_method"], s["paired_vs_b"]
    d_cost = [round(v, 4) for v in pd_["D"]["c-b"]["web_worker_usd"]["values"].values()]
    windows = {}
    for w in WINDOWS:
        per = {m: {k: pm[w][m][k] for k in METRICS} | {"candidates": pm[w][m].get("candidates")} for m in ("a", "b", "c")}
        paired = {k: {mm: pd_[w][k][mm] for mm in METRICS} for k in ("a-b", "c-b")}
        windows[w] = {"per_method": per, "paired": paired, "headline": final_headline(per, paired, w, d_cost)}
    return {"run": "final", "source": "experiments/results/pilot_final/final_stats.json",
            "badge": "Final runs (3 repeats, reserved days)", "repeats": 3, "excluded": s.get("excluded") or {},
            "order": [r["entry"] for r in s["rows"] if r["window"] == "D"],
            "price_worker_usd_per_hour": rep.get("price_worker_usd_per_hour"),
            "bootstrap": s.get("bootstrap"), "windows": windows}


def timelines(d: Path, methods: list) -> dict:
    f = d / "planb_samples.csv"
    if not f.exists():
        return {}
    out: dict[str, list] = {}
    t0: dict[str, str] = {}
    for r in csv.DictReader(open(f)):
        m, ph = r.get("method"), r.get("phase")
        if ph != "D" or m not in methods:
            continue
        t = datetime.fromisoformat(r["time"])
        t0.setdefault(m, r["time"])
        mins = (t - datetime.fromisoformat(t0[m])).total_seconds() / 60
        p95 = float(r["p95"]) * 1000 if r.get("p95") else None
        out.setdefault(m, []).append([round(mins, 2), None if p95 is None else round(p95)])
    return out


def single(m: dict, w: str) -> dict:
    x = m if w == "D" else m.get("D_tail") or {}
    a = x.get("actions") or {}
    return {"sla_violation_s": x.get("sla_violation_s"), "p95_median_ms": x.get("p95_median_ms"),
            "p95_max_ms": x.get("p95_max_ms"), "web_worker_usd": x.get("web_worker_usd"),
            "web_worker_hours": x.get("web_worker_hours"), "pod_changes": a.get("pod_changes"),
            "worker_changes": a.get("worker_changes")}


def older_headline(name: str, per: dict, w: str) -> str:
    keys = list(per)
    ours = [k for k in keys if METHODS[k]["ours"]]
    sla = {k: per[k]["sla_violation_s"] for k in keys}
    if name == "val1":
        cheapest = min(ours, key=lambda k: (per[k]["sla_violation_s"], per[k]["web_worker_usd"]))
        return (f"Validation run (1 repeat each, {WINDOWS[w]}): time over target {', '.join(f'{METHODS[k]['short']} {sla[k]} s' for k in keys)}; "
                f"cheapest Ours candidate {cheapest} (${per[cheapest]['web_worker_usd']:.4f} vs HPA + ASG "
                f"${per['b']['web_worker_usd']:.4f}). The fixed rule (D + tail) chose c1b, which was frozen for the final runs.")
    c, b = per["c"], per["b"]
    p = pct(c["web_worker_usd"], b["web_worker_usd"])
    return (f"Pilot run (1 repeat, {WINDOWS[w]}): Ours {c['sla_violation_s']} s over target vs HPA + ASG {b['sla_violation_s']} s, "
            f"{c['pod_changes']} vs {b['pod_changes']} pod changes, worker cost {'+' if p > 0 else '−' if p < 0 else ''}{abs(p)}%. "
            f"An early check of the setup, not the result.")


def older_runs() -> list:
    out = []
    for name, keys in (("pilot1", ["a", "b", "c"]), ("val1", ["b", "c0", "c1", "c1b"])):
        d = RES / f"pilot_{name}"
        f = d / "pilot_report.json"
        if not f.exists():
            continue
        j = json.loads(f.read_text())
        meth = j["methods"]
        if not all(k in meth for k in keys):
            continue
        windows = {}
        for w in WINDOWS:
            per = {k: single(meth[k], w) for k in keys}
            if any(v["web_worker_usd"] is None for v in per.values()):
                continue                                    # pilot1 has no D + tail numbers
            windows[w] = {"per_method": per, "headline": older_headline(name, per, w)}
        out.append({"run": name, "source": str(f.relative_to(ROOT)).replace("\\", "/"),
                    "badge": "Pilot run (1 repeat)" if name == "pilot1" else "Validation run (1 repeat)",
                    "scenario": SCENARIO[name], "methods": keys,
                    "price_worker_usd_per_hour": j.get("price_worker_usd_per_hour"),
                    "windows": windows, "timelines": timelines(d, keys)})
    return out


FAULT_TITLES = {"brute-force": "A password-guessing attack", "broken-deploy": "A bad version is deployed",
                "memory-leak": "A memory leak", "stop-node": "A machine stops"}
FAULT_DONE = {"brute-force": "first 403 to the attacker's address",
              "broken-deploy": "all app copies available on the good version",
              "memory-leak": "all app copies available on the good version, no new OOM for 3 min",
              "stop-node": "all app copies available again"}


def replay_name(fault: str, cond: str) -> str:
    return f"final_{fault.replace('-', '_')}_{cond}"


def final_faults() -> dict | None:
    """Fault phase of the final run (protocol section 9): per fault Ours vs plain Kubernetes, from final_stats.json
    (recovery time, SLA s and unavailable pod-seconds over the 10-min window), the injection detail and Ours' own
    audited actions from planb_events.jsonl / db_actions.csv."""
    d = RES / "pilot_final"
    f = d / "final_stats.json"
    if not f.exists():
        return None
    s = json.loads(f.read_text())
    ev = [json.loads(line) for line in open(d / "planb_events.jsonl")]
    start = {e["slot"]: e["time"] for e in ev if e.get("event") == "fault_start"}
    inj = {e["slot"]: e.get("detail") for e in ev if e.get("event") == "fault_injected"}
    flagged = {e["slot"] for e in ev if e.get("event") in ("fault_contaminated", "fault_slot_error", "fault_slot_skipped")}
    acts = [r for r in csv.DictReader(open(d / "db_actions.csv")) if r["requested_by"] == "agent" and r["status"] == "success"]

    def ts(x: str) -> datetime:
        return datetime.fromisoformat(x.replace(" ", "T").replace("+00", "+00:00") if x.endswith("+00") else x.replace(" ", "T"))
    faults = []
    for fault in FAULT_TITLES:
        row = {"fault": fault, "title": FAULT_TITLES[fault], "recovered_when": FAULT_DONE[fault]}
        for cond in ("ours", "plain"):
            k = f"pilot_final:{fault}/{cond}"
            if k not in s["faults"]:
                continue
            r = s["faults"][k]
            slot = f"{fault}/{cond}"
            t0 = ts(start[slot]) if slot in start else None
            did = []
            if cond == "ours" and t0:
                for a in acts:
                    dt = (ts(a["ts"]) - t0).total_seconds()
                    if 0 <= dt <= 600 and a["action"] != "scale_pods":
                        did.append({"action": a["action"], "after_s": round(dt), "id": int(a["id"]), "params": json.loads(a["params"])})
            row[cond] = {"status": r["status"], "recovered": r["status"] == "recovered", "ttr_s": r.get("ttr_s"),
                         "sla_s_10min": r.get("sla_s_10min"), "unavailable_pod_s_10min": r.get("unavailable_pod_s_10min"),
                         "errors_5xx_mean": r.get("errors_5xx_mean"), "start": start.get(slot), "injected": inj.get(slot),
                         "flagged": slot in flagged, "actions": did, "replay": replay_name(fault, cond)}
        faults.append(row)
    return {"source": "experiments/results/pilot_final (final_stats.json faults, planb_events.jsonl, db_actions.csv)",
            "window_s": 600, "poll_s": 5, "candidate": "c1b", "faults": faults}


def main():
    final = final_block()
    older = older_runs()
    ff = final_faults()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"methods": METHODS, "windows": WINDOWS, "final": final, "older": older, "final_faults": ff,
                               "note": "built by scripts/build_results.py from experiments/results (read-only)"}, indent=1))
    if final:
        for w, x in final["windows"].items():
            print("final", w, "->", x["headline"])
    for r in older:
        print(r["run"], "->", r["windows"]["D"]["headline"])


if __name__ == "__main__":
    main()
