"""Statistics of the final runs (docs/final_protocol.md section 5): per method, paired vs HPA + ASG, fault recovery.

    python -m experiments.final_stats experiments/results/pilot_final [more run dirs] [--out PATH] [--exclude E:reason]
        -> <first run dir>/final_stats.json + final_stats.csv   (or --out PATH.json, + .csv next to it)

Reads only the collected files (planb_samples.csv, planb_events.jsonl, db_actions.csv) through
experiments/pilot_report.build (the same metric code as the per-run report; nothing is written into the run dirs
unless they are the output). Run entries "<method>@<repeat>" (final) or plain method names (pilot / validation: the
repeat is then the run dir's name). Ours' candidates (c, c0, c1, c1b) are grouped as method "c".

1. Per method and window (D + 20-min tail = primary, D = pilot-comparable): n, every repeat's value, mean, sample sd
   (n - 1), and a 95 % bootstrap CI of the mean (percentile, B = 10000, fixed seed). With n = 3 a bootstrap can only
   resample those 3 values, so its CI lies within [min, max] and is not a significance test (the protocol makes no
   significance claim with n = 3).
2. Paired differences vs b (HPA + ASG): per repeat (same trace) method - b, then mean, sd and the bootstrap CI of the
   mean difference. Only repeats where both runs are valid.
3. Fault recovery, Ours vs plain Kubernetes (faultcmp events): time to recover per fault (or "not recovered > 600 s"),
   and over START .. START + 600 s from the 15-s samples: SLA seconds (p95 > 300 ms), unavailable pod-seconds
   (spec - available), mean 5xx/s.
Excluded runs: a start_state event with ok false (driver check), or --exclude entry:reason (checklist section 6).
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from experiments import pilot_report

METRICS = ["sla_violation_s", "sla_violation_s_excl_first120", "p95_median_ms", "p95_max_ms", "web_worker_hours",
           "web_worker_usd", "pod_changes", "worker_changes", "served_rps_mean"]
WINDOWS = ("D_tail", "D")
B, SEED = 10_000, 0
BASELINE = "b"


def group(entry: str) -> str:
    m = entry.split("@", 1)[0]
    return "c" if m.startswith("c") else m


def repeat_of(entry: str, run: str) -> str:
    return entry.split("@", 1)[1] if "@" in entry else run


def bootstrap_ci(xs, b=B, seed=SEED):
    """95 % percentile CI of the mean; None for n < 2."""
    xs = np.asarray([x for x in xs if x is not None], float)
    if len(xs) < 2:
        return None
    rng = np.random.default_rng(seed)
    means = xs[rng.integers(0, len(xs), (b, len(xs)))].mean(axis=1)
    return [round(float(np.percentile(means, 2.5)), 4), round(float(np.percentile(means, 97.5)), 4)]


def summary(values: dict) -> dict:
    xs = [v for v in values.values() if v is not None]
    return {"n": len(xs), "values": values, "mean": round(float(np.mean(xs)), 4) if xs else None,
            "sd": round(float(np.std(xs, ddof=1)), 4) if len(xs) > 1 else None, "ci95": bootstrap_ci(xs)}


def metric(v: dict, k: str):
    if k in ("pod_changes", "worker_changes"):
        return v["actions"][k]
    return v.get(k)


def excl_first120(samples: pd.DataFrame, entry: str, window: str) -> int:
    """SLA seconds without the first 120 s of D (protocol section 5; the boundary cut)."""
    phases = ["D", "tail"] if window == "D_tail" else ["D"]
    x = samples[(samples["method"] == entry) & (samples["phase"].isin(phases))]
    return int(15 * (x["p95"].iloc[8:] > 0.300).sum())


def excluded(events: list[dict]) -> dict:
    return {e["method"]: "start state: " + json.dumps({k: e.get(k) for k in ("web_replicas", "asg_desired", "hpa", "error")
                                                      if e.get(k) is not None})
            for e in events if e.get("event") == "start_state" and e.get("ok") is False}


def runs_table(dirs: list[Path], extra_excl: dict) -> tuple[list[dict], dict]:
    rows, excl = [], {}
    for d in dirs:
        rep = pilot_report.build(d)
        evs = [json.loads(line) for line in open(d / "planb_events.jsonl")]
        s = pd.read_csv(d / "planb_samples.csv")
        ex = {**excluded(evs), **extra_excl}
        for entry, v in rep["methods"].items():
            key = f"{d.name}:{entry}"
            if entry in ex or key in ex:
                excl[key] = ex.get(entry) or ex[key]
                continue
            for w in WINDOWS:
                vw = v.get("D_tail") if w == "D_tail" else v
                if not vw:
                    continue
                row = {"run": d.name, "entry": entry, "method": group(entry), "candidate": entry.split("@")[0],
                       "repeat": repeat_of(entry, d.name), "window": w}
                for k in METRICS:
                    row[k] = excl_first120(s, entry, w) if k == "sla_violation_s_excl_first120" else metric(vw, k)
                rows.append(row)
    return rows, excl


def per_method(rows: list[dict]) -> dict:
    out = {}
    for w in WINDOWS:
        for m in sorted({r["method"] for r in rows if r["window"] == w}):
            rs = [r for r in rows if r["window"] == w and r["method"] == m]
            out.setdefault(w, {})[m] = {"candidates": sorted({r["candidate"] for r in rs}),
                                        **{k: summary({r["repeat"]: r[k] for r in rs}) for k in METRICS}}
    return out


def paired(rows: list[dict]) -> dict:
    out = {}
    for w in WINDOWS:
        base = {r["repeat"]: r for r in rows if r["window"] == w and r["method"] == BASELINE}
        for m in sorted({r["method"] for r in rows if r["window"] == w} - {BASELINE}):
            rs = {r["repeat"]: r for r in rows if r["window"] == w and r["method"] == m and r["repeat"] in base}
            if not rs:
                continue
            out.setdefault(w, {})[f"{m}-{BASELINE}"] = {
                k: summary({rep: (None if r[k] is None or base[rep][k] is None else round(r[k] - base[rep][k], 4))
                            for rep, r in rs.items()}) for k in METRICS}
    return out


def faults(dirs: list[Path]) -> dict:
    """faultcmp slots: time to recover + impact over START .. START + 600 s."""
    out = {}
    for d in dirs:
        evs = [json.loads(line) for line in open(d / "planb_events.jsonl")]
        starts = {e["slot"]: e for e in evs if e.get("event") == "fault_start"}
        contaminated = {e["slot"] for e in evs if e.get("event") == "fault_contaminated"}
        if not starts:
            continue
        s = pd.read_csv(d / "planb_samples.csv")
        t = pd.to_datetime(s["time"], utc=True, format="ISO8601")
        for e in evs:
            if e.get("event") not in ("fault_recovered", "fault_not_recovered", "fault_slot_skipped", "fault_slot_error"):
                continue
            slot = e["slot"]
            fault, cond = slot.split("/")
            r = {"run": d.name, "fault": fault, "condition": cond}
            if e["event"] == "fault_slot_skipped":
                r["status"] = f"not run: {e.get('reason')}"
            elif e["event"] == "fault_slot_error":
                r["status"] = f"error: {e.get('error')}"
            else:
                r["status"] = "recovered" if e["event"] == "fault_recovered" else "not recovered (> 600 s)"
                r["ttr_s"] = e.get("ttr_s")
                if slot in contaminated:
                    r["status"] += " (contaminated: the attack did not reach the app)"
                t0 = pd.Timestamp(starts[slot]["time"])
                x = s[(t >= t0) & (t < t0 + pd.Timedelta(seconds=600))]
                r["sla_s_10min"] = int(15 * (x["p95"] > 0.300).sum())
                r["unavailable_pod_s_10min"] = int(15 * (x["replicas_spec"] - x["replicas_available"]).clip(lower=0).sum())
                r["errors_5xx_mean"] = round(float(x["errors_5xx"].fillna(0).mean()), 3) if len(x) else None
                r["samples"] = int(len(x))
            out[f"{d.name}:{slot}"] = r
    return out


def build(dirs, extra_excl=None) -> dict:
    dirs = [Path(d) for d in dirs]
    rows, excl = runs_table(dirs, extra_excl or {})
    return {"runs": [d.name for d in dirs], "excluded": excl, "bootstrap": {"B": B, "seed": SEED, "ci": "95 % percentile, mean"},
            "per_method": per_method(rows), "paired_vs_b": paired(rows), "faults": faults(dirs), "rows": rows}


def write(out: dict, path: Path):
    path.write_text(json.dumps(out, indent=1, default=str))
    flat = []
    for sec in ("per_method", "paired_vs_b"):
        for w, ms in out[sec].items():
            for m, ks in ms.items():
                for k, v in ks.items():
                    if k == "candidates":
                        continue
                    flat.append({"section": sec, "window": w, "method": m, "metric": k, "n": v["n"], "mean": v["mean"],
                                 "sd": v["sd"], "ci95_lo": (v["ci95"] or [None, None])[0],
                                 "ci95_hi": (v["ci95"] or [None, None])[1], "values": json.dumps(v["values"])})
    for k, r in out["faults"].items():
        flat.append({"section": "faults", "window": "START+600s", "method": r["condition"], "metric": r["fault"],
                     "n": 1, "mean": r.get("ttr_s"), "sd": None, "ci95_lo": None, "ci95_hi": None,
                     "values": json.dumps({x: r.get(x) for x in ("status", "sla_s_10min", "unavailable_pod_s_10min",
                                                                 "errors_5xx_mean")})})
    with open(path.with_suffix(".csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(flat[0]) if flat else ["section"])
        w.writeheader()
        w.writerows(flat)


def main(argv):
    dirs, out_path, excl = [], None, {}
    it = iter(argv)
    for a in it:
        if a == "--out":
            out_path = Path(next(it))
        elif a == "--exclude":
            e, _, why = next(it).partition(":")
            excl[e] = why or "excluded by the operator"
        else:
            dirs.append(Path(a))
    out = build(dirs, excl)
    out_path = out_path or dirs[0] / "final_stats.json"
    write(out, out_path)
    pm = out["per_method"].get("D_tail") or out["per_method"].get("D", {})
    w = "D_tail" if "D_tail" in out["per_method"] else "D"
    print(f"window {w}; excluded: {out['excluded'] or 'none'}")
    for m, ks in pm.items():
        print(f"  {m:3} n={ks['sla_violation_s']['n']}  SLA s {ks['sla_violation_s']['mean']} (sd {ks['sla_violation_s']['sd']})"
              f"  worker h {ks['web_worker_hours']['mean']} (sd {ks['web_worker_hours']['sd']}, CI {ks['web_worker_hours']['ci95']})"
              f"  p95 max {ks['p95_max_ms']['mean']}")
    for k, v in (out["paired_vs_b"].get(w) or {}).items():
        print(f"  {k}: SLA s {v['sla_violation_s']['values']}  worker h {v['web_worker_hours']['values']}")
    for k, r in out["faults"].items():
        print(f"  fault {k}: {r['status']} ttr {r.get('ttr_s')}")
    print(f"wrote {out_path} (+ .csv)")
    return out


if __name__ == "__main__":
    main(sys.argv[1:])
