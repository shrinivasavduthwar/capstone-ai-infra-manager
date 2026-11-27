"""All report / paper figures and tables (PNG + CSV) from the results files. Read-only on the results.

    .venv/bin/python scripts/make_figures.py        -> docs/analysis/figures/*.png + *.csv  (+ index.md)

Every figure is built only from a file that exists; a missing input is listed in index.md, never invented.
  measured      pilot1 (pilot_pilot1/pilot_report.json), the validation run (pilot_val1), the final runs
                (pilot_final*/final_stats.json from experiments.final_stats: mean +- sd, paired differences with bootstrap CIs, fault recovery), the capacity test (capacity.csv),
                fault detection (docs/analysis/faults.json), explanation quality (docs/analysis/explanations.json)
  SIMULATION    the twin: candidates (candidates_offline.json) and the ablation (docs/analysis/ablation.json)
  test set      forecasters (docs/analysis/forecasters.csv, Night 3 test days)
Needs matplotlib (requirements-dev.txt; laptop only).
"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "experiments" / "results"
AN = ROOT / "docs" / "analysis"
FIG = AN / "figures"
LABEL = {"a": "Threshold + ASG", "b": "HPA + ASG", "c": "Ours", "c0": "Ours c0", "c1": "Ours c1", "c1b": "Ours c1b"}
COL = {"a": "#8c8c8c", "b": "#4C72B0", "c": "#DD8452", "c0": "#DD8452", "c1": "#C44E52", "c1b": "#8172B3"}
made, missing = [], []


def save(fig, name: str, rows: list[dict], note: str):
    FIG.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(FIG / f"{name}.png", dpi=150)
    plt.close(fig)
    if rows:
        with open(FIG / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    made.append((name, note))


def bars(ax, names, values, colors, title, ylabel, fmt="{:.3g}", err=None):
    ax.bar(range(len(names)), values, color=colors, yerr=err, capsize=4 if err else 0)
    ax.set_xticks(range(len(names)), names, rotation=20, ha="right", fontsize=8)
    ax.set_title(title, fontsize=10)
    ax.set_ylabel(ylabel, fontsize=9)
    for i, v in enumerate(values):
        ax.text(i, v, fmt.format(v), ha="center", va="bottom", fontsize=8)


def run_report(run: str) -> dict | None:
    p = RES / f"pilot_{run}" / "pilot_report.json"
    return json.loads(p.read_text()) if p.exists() else None


def methods_figure(name: str, rep: dict, window: str, note: str):
    ms = list(rep["methods"])
    get = lambda m: rep["methods"][m].get("D_tail") if window == "D_tail" else rep["methods"][m]   # noqa: E731
    ms = [m for m in ms if get(m)]
    rows = [{"method": m, "label": LABEL.get(m, m), "window": window, "sla_violation_s": get(m)["sla_violation_s"],
             "p95_median_ms": get(m)["p95_median_ms"], "p95_max_ms": get(m)["p95_max_ms"],
             "web_worker_hours": get(m)["web_worker_hours"], "web_worker_usd": get(m)["web_worker_usd"],
             "pod_changes": get(m)["actions"]["pod_changes"], "node_changes": get(m)["actions"]["worker_changes"]} for m in ms]
    fig, ax = plt.subplots(1, 4, figsize=(13, 3.4))
    names, cols = [LABEL.get(m, m) for m in ms], [COL.get(m, "#999") for m in ms]
    bars(ax[0], names, [r["sla_violation_s"] for r in rows], cols, "SLA seconds over target", "s", "{:.0f}")
    bars(ax[1], names, [r["p95_max_ms"] for r in rows], cols, "p95 max", "ms", "{:.0f}")
    bars(ax[2], names, [r["web_worker_hours"] for r in rows], cols, "Web-worker hours", "h", "{:.3f}")
    bars(ax[3], names, [r["pod_changes"] for r in rows], cols, "Pod changes", "count", "{:.0f}")
    fig.suptitle(note, fontsize=10)
    save(fig, name, rows, note)


PANELS = [("sla_violation_s", "SLA seconds over target", "s", "{:.0f}"), ("p95_max_ms", "p95 max", "ms", "{:.0f}"),
          ("web_worker_hours", "Web-worker hours", "h", "{:.3f}"), ("pod_changes", "Pod changes", "count", "{:.1f}")]


def stats_figures(st: dict, prefix: str, window: str, label: str):
    """From experiments/final_stats output: per-method mean +- sd (error bars = sd; values listed in the CSV with the
    bootstrap CI), paired differences vs HPA + ASG with 95 % bootstrap CI error bars, fault recovery Ours vs plain."""
    pm = st["per_method"].get(window) or {}
    order = [m for m in ("a", "b", "c") if m in pm]
    if order:
        rows = []
        for m in order:
            r = {"method": m, "label": LABEL.get(m, m), "candidates": "+".join(pm[m]["candidates"]), "window": window}
            for k, *_ in PANELS + [("web_worker_usd",), ("p95_median_ms",)]:
                v = pm[m][k]
                r.update({f"{k}_n": v["n"], f"{k}_mean": v["mean"], f"{k}_sd": v["sd"],
                          f"{k}_ci95": v["ci95"], f"{k}_values": json.dumps(v["values"])})
            rows.append(r)
        fig, ax = plt.subplots(1, 4, figsize=(13, 3.4))
        names, cols = [r["label"] for r in rows], [COL.get(r["method"], "#999") for r in rows]
        for i, (k, t, u, f) in enumerate(PANELS):
            bars(ax[i], names, [r[f"{k}_mean"] for r in rows], cols, t, u, f, err=[r[f"{k}_sd"] or 0 for r in rows])
        n = max(r["sla_violation_s_n"] for r in rows)
        note = f"{label}: mean +- sd (n <= {n} per method), {window.replace('_', ' + ')} (measured)"
        fig.suptitle(note, fontsize=10)
        save(fig, f"{prefix}_methods", rows, note)
    pv = st["paired_vs_b"].get(window) or {}
    if pv:
        rows = []
        fig, ax = plt.subplots(1, 3, figsize=(11, 3.4))
        for i, (k, t, u, f) in enumerate(PANELS[:3]):
            names, vals, lo, hi, cols = [], [], [], [], []
            for pair, ks in pv.items():
                v = ks[k]
                names.append(f"{LABEL.get(pair.split('-')[0])} - HPA+ASG")
                vals.append(v["mean"] or 0)
                ci = v["ci95"] or [v["mean"] or 0, v["mean"] or 0]
                lo.append((v["mean"] or 0) - ci[0])
                hi.append(ci[1] - (v["mean"] or 0))
                cols.append(COL.get(pair.split("-")[0], "#999"))
                rows.append({"pair": pair, "metric": k, "window": window, "n": v["n"], "mean_diff": v["mean"],
                             "sd": v["sd"], "ci95": v["ci95"], "per_repeat": json.dumps(v["values"])})
            ax[i].bar(range(len(names)), vals, color=cols, yerr=[lo, hi], capsize=4)
            ax[i].axhline(0, color="black", lw=0.8)
            ax[i].set_xticks(range(len(names)), names, rotation=15, ha="right", fontsize=8)
            ax[i].set_title(f"{t}: paired difference", fontsize=10)
            ax[i].set_ylabel(u, fontsize=9)
        note = f"{label}: method - HPA+ASG per repeat (same trace), mean with 95 % bootstrap CI"
        fig.suptitle(note, fontsize=10)
        save(fig, f"{prefix}_paired", rows, note)
    fl = st.get("faults") or {}
    if fl:
        faults_ = sorted({r["fault"] for r in fl.values()})
        rows = sorted(fl.values(), key=lambda r: (r["fault"], r["condition"]))
        fig, ax = plt.subplots(figsize=(8, 3.4))
        for j, cond in enumerate(("ours", "plain")):
            xs, ys, hatch = [], [], []
            for i, f_ in enumerate(faults_):
                r = next((r for r in rows if r["fault"] == f_ and r["condition"] == cond), None)
                if not r or "ttr_s" not in r:
                    continue
                xs.append(i + (j - 0.5) * 0.38)
                ys.append(r["ttr_s"] if r["ttr_s"] is not None else 600)
                hatch.append(r["ttr_s"] is None)
            b = ax.bar(xs, ys, width=0.36, color="#DD8452" if cond == "ours" else "#4C72B0",
                       label="Ours" if cond == "ours" else "plain Kubernetes")
            for bar_, h, y in zip(b, hatch, ys):
                if h:
                    bar_.set_hatch("//")
                ax.text(bar_.get_x() + bar_.get_width() / 2, y, ">600" if h else f"{y:.0f}", ha="center", va="bottom", fontsize=8)
        ax.set_xticks(range(len(faults_)), faults_, fontsize=9)
        ax.set_ylabel("time to recover (s)", fontsize=9)
        ax.legend(fontsize=8)
        note = f"{label}: fault recovery, Ours vs plain Kubernetes (hatched = not recovered within 600 s)"
        ax.set_title(note, fontsize=10)
        save(fig, f"{prefix}_faults", rows, note)


def finals():
    """Final runs: experiments/results/pilot_final*/final_stats.json (experiments.final_stats after the report)."""
    paths = sorted(RES.glob("pilot_final*/final_stats.json"))
    if not paths:
        missing.append(("final_methods / final_paired / final_faults",
                        "no experiments/results/pilot_final*/final_stats.json yet (final runs on 11-27)"))
    for p in paths:
        stats_figures(json.loads(p.read_text()), "final" if p.parent.name == "pilot_final" else p.parent.name,
                      "D_tail", "Final runs")
    test = AN / "final_stats_test_pilot1_valtest.json"
    if test.exists():                       # the statistics' own test on the pilot data (NOT final results)
        stats_figures(json.loads(test.read_text()), "stats_test_pilot1_valtest", "D",
                      "TEST of the statistics on pilot1 + valtest (not final results)")


def capacity():
    p = RES / "capacity.csv"
    if not p.exists():
        missing.append(("capacity", str(p)))
        return
    rows = list(csv.DictReader(open(p)))
    k_pods = "replicas"
    k_rps = "max_rps_within_sla"
    fig, ax = plt.subplots(figsize=(5, 3.4))
    bars(ax, [r[k_pods] for r in rows], [float(r[k_rps]) for r in rows], ["#4C72B0"] * len(rows),
         "Measured capacity within the 300 ms SLA (overload1)", "req/s", "{:.0f}")
    ax.set_xlabel("web pods on the server", fontsize=9)
    save(fig, "capacity", rows, "Measured capacity (capacity.csv)")


def candidates():
    p = RES / "candidates_offline.json"
    if not p.exists():
        missing.append(("candidates", str(p)))
        return
    r = json.loads(p.read_text())["runs"]
    sets = {"pilot1 D": ["pilot1_D"], "Night 3": [k for k in r if k.startswith("night3")], "Night 4": [k for k in r if k.startswith("night4")]}
    vs = ["aws_tt", "c0", "c1", "c2"]
    rows = []
    for s, names in sets.items():
        for v in vs:
            xs = [r[n]["k1.0"][v] for n in names]
            rows.append({"set": s, "variant": v, "worker_hours_mean": round(statistics.mean(x["worker_hours"] for x in xs), 3),
                         "sla_violation_min_sum": sum(x["sla_violation_min"] for x in xs),
                         "worker_add_min_mean": round(statistics.mean(x["worker_add_min"][0] for x in xs if x["worker_add_min"]), 1)})
    fig, ax = plt.subplots(1, 2, figsize=(11, 3.4))
    width = 0.2
    for j, v in enumerate(vs):
        ys = [next(x["worker_hours_mean"] for x in rows if x["set"] == s and x["variant"] == v) for s in sets]
        ax[0].bar([i + j * width for i in range(len(sets))], ys, width, label=v)
        ys = [next(x["worker_add_min_mean"] for x in rows if x["set"] == s and x["variant"] == v) for s in sets]
        ax[1].bar([i + j * width for i in range(len(sets))], ys, width, label=v)
    for a, t, u in ((ax[0], "Worker-hours per measured day", "h"), (ax[1], "Worker requested (minute of D)", "min")):
        a.set_xticks([i + 1.5 * width for i in range(len(sets))], list(sets))
        a.set_title(t, fontsize=10)
        a.set_ylabel(u, fontsize=9)
        a.legend(fontsize=8)
    fig.suptitle("SIMULATION (digital twin): candidates vs AWS-like target tracking", fontsize=10)
    save(fig, "candidates_twin", rows, "SIMULATION: candidates in the twin")


def ablation():
    p = AN / "ablation.json"
    if not p.exists():
        missing.append(("ablation", str(p)))
        return
    agg = json.loads(p.read_text())["aggregate"]
    vs = ["full", "no_forecast", "no_twin", "rules_scaledown", "no_lead_fix"]
    rows = [{"variant": v, **agg[f"k1.0_{v}"], "sla_violation_s_sum_k0.8": agg[f"k0.8_{v}"]["sla_violation_s_sum"]} for v in vs]
    fig, ax = plt.subplots(1, 3, figsize=(12, 3.4))
    cols = ["#DD8452", "#999", "#999", "#999", "#999"]
    bars(ax[0], vs, [r["worker_hours_mean"] for r in rows], cols, "Worker-hours per day (D + tail)", "h", "{:.3f}")
    bars(ax[1], vs, [r["sla_violation_s_sum"] for r in rows], cols, "SLA seconds, 11 days (k 1.0)", "s", "{:.0f}")
    bars(ax[2], vs, [r["pod_changes_mean"] for r in rows], cols, "Pod changes per day", "count", "{:.2f}")
    fig.suptitle("SIMULATION (digital twin): ablation on Night 4 days 1-10 + pilot1 D", fontsize=10)
    save(fig, "ablation", rows, "SIMULATION: ablation")


def forecasters():
    p = AN / "forecasters.csv"
    if not p.exists():
        missing.append(("forecasters", str(p)))
        return
    rows = list(csv.DictReader(open(p)))
    fig, ax = plt.subplots(1, 2, figsize=(10, 3.4))
    names = [r["model"] for r in rows]
    bars(ax[0], names, [float(r["mae"]) for r in rows], ["#4C72B0"] * len(rows), "MAE over 10 min (req/s)", "req/s", "{:.2f}")
    bars(ax[1], names, [float(r["overload_recall"] or 0) for r in rows], ["#55A868"] * len(rows), "Overload warning recall", "", "{:.2f}")
    fig.suptitle("Forecasters on the Night 3 test days (2026-11-12, 11-13)", fontsize=10)
    save(fig, "forecasters", rows, "Forecaster comparison (test set)")


def faults():
    p = AN / "faults.json"
    if not p.exists():
        missing.append(("faults", str(p)))
        return
    d = json.loads(p.read_text())
    rows = [{"set": s, **x} for s in ("A_live_11_15", "B1_recorded_planb1", "B2_offline_replay_planb1") for x in d[s]["per_type"]]
    a = [x for x in rows if x["set"] == "A_live_11_15"]
    fig, ax = plt.subplots(figsize=(7, 3.4))
    bars(ax, [x["fault"] for x in a], [x["mean_ttd_s"] or 0 for x in a], ["#C44E52"] * len(a),
         "Mean time to detect, live agents (11 faults, 2026-11-15)", "s", "{:.0f}")
    save(fig, "fault_detection", rows, "Fault detection (live 11-15 + plan b)")


def explanations():
    versions = [(lbl, AN / f"explanations_{lbl}.json") for lbl in ("deployed", "fixed")]
    versions = [(lbl, p) for lbl, p in versions if p.exists()]
    if not versions:
        missing.append(("explanations", str(AN / "explanations_*.json")))
        return
    kinds = ["why", "what", "when", "trick"]
    rows = []
    fig, axes = plt.subplots(1, len(versions), figsize=(6 * len(versions), 3.4), squeeze=False)
    for ax, (lbl, p) in zip(axes[0], versions):
        s = json.loads(p.read_text())["summary"]
        rows += [{"version": lbl, "kind": k, **s[k]} for k in kinds + ["all"]]
        bottom = [0] * len(kinds)
        for v, c in (("correct", "#55A868"), ("dont_know", "#CCB974"), ("wrong", "#C44E52")):
            ys = [s[k][v] for k in kinds]
            ax.bar(kinds, ys, bottom=bottom, color=c, label=v)
            bottom = [b + y for b, y in zip(bottom, ys)]
        ax.set_title(f"Ask the AI ({lbl}): {s['all']['correct']}/40 correct", fontsize=10)
        ax.legend(fontsize=8)
    save(fig, "explanations", rows, "Explanation quality (deployed a9e94d1 vs retrieval fix)")


def main():
    rep = run_report("pilot1")
    methods_figure("pilot1", rep, "D", "Pilot1 (1 repeat): measured hour D") if rep else missing.append(("pilot1", "pilot_pilot1"))
    rep = run_report("val1")
    if rep and any("D_tail" in v for v in rep["methods"].values()):
        methods_figure("validation_val1", rep, "D_tail", "Validation run val1: D + 20-min tail (measured)")
    else:
        missing.append(("validation_val1", "experiments/results/pilot_val1/pilot_report.json not yet collected"))
    finals()
    capacity()
    candidates()
    ablation()
    forecasters()
    faults()
    explanations()
    lines = ["# Figures and tables (generated by scripts/make_figures.py)", "",
             "Measured unless the title says SIMULATION. Each PNG has a CSV with the plotted numbers.", "",
             "| figure | source |", "|---|---|"] + [f"| `{n}.png` / `{n}.csv` | {note} |" for n, note in made]
    if missing:
        lines += ["", "Not produced (input missing):", ""] + [f"- {n}: {why}" for n, why in missing]
    (FIG / "index.md").write_text("\n".join(lines) + "\n")
    print("made:", [n for n, _ in made])
    print("missing:", missing)


if __name__ == "__main__":
    sys.exit(main())
