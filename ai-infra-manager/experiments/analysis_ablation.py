"""Ablation study in the digital twin - SIMULATION, not measurements (docs/analysis/ablation.md).

    python -m experiments.analysis_ablation   -> docs/analysis/ablation.json + ablation.csv

The real live policy object (agents/policy_v2.ScalingPolicyV2 "hybrid_p1") runs every 30 s in the twin (twin v1 + the
v2 transient terms, as ml.rl2.compare), with the LIVE forecaster code (predict_live, margins, trust gate) on each day's
own past, exactly as experiments/candidates_offline.py. Episodes: D + the 20-min tail (the next day's first 20 min),
start 3 app copies and no web worker, at nominal capacity (k 1.0) and pessimistic capacity (k 0.8).

  full            the system as it would run as c1 (node-add lead-time fix, seasonal naive, twin override, PPO removal)
  no_forecast     (a) reactive only: the forecast is always unusable
  no_twin         (b) the twin safety override switched off (its twin call returns None; policy file unchanged)
  rules_scaledown (c) rules v2 removes the worker instead of PPO (ppo = None -> the policy's own rules fallback)
  no_lead_fix     (d) = c0: the worker request uses the whole 10-min forecast

Traces: Night 4 days 1-10 (tail = the next day's first 20 min) and the pilot1 D (Night 4 2026-10-15 + the injected
spike; tail = the first 20 min of 2026-10-16). Never a reserved day.
"""
from __future__ import annotations

import csv
import json
import time
from datetime import datetime, timezone

import numpy as np

from agents import policy_v2 as pv
from core.config import settings
from experiments import candidates_offline as co
from ml import rl, rl2

OUT = co.f3.ROOT / "docs" / "analysis"
VARIANTS = ("full", "no_forecast", "no_twin", "rules_scaledown", "no_lead_fix")


def episodes() -> list[dict]:
    days, x = co.raw_days("night4")
    out = []
    for k in range(1, 11):
        out.append({"name": f"night4_day{k}", "prev15": x[k - 1], "cur15": np.concatenate([x[k], x[k + 1][:80]])})
    _, p = co.raw_days("pilot")                       # pilot W = Night 4 10-14, D = 10-15 + spike
    out.append({"name": "pilot1_D", "prev15": p[0], "cur15": np.concatenate([p[1], x[3][:80]])})   # tail: 10-16
    for e in out:
        e["demand"], e["prev"] = rl._halve(e["cur15"]), rl._halve(e["prev15"])
    return out


class Ablated(co.LivePolicy):
    def __init__(self, variant: str, fc: co.Forecasts):
        super().__init__(None if variant == "no_lead_fix" else 180.0, "seasonal_naive", fc)
        self.variant = variant
        if variant == "rules_scaledown":
            self.p.ppo, self.p.ppo_error = None, "ablation: rules v2 decides scale-down"

    def __call__(self, w):
        if self.variant == "no_forecast":
            orig = self.fc.at
            self.fc.at = lambda m, i: {"usable": False, "why": "ablation: no forecast (reactive only)"}   # noqa: E731
            try:
                super().__call__(w)
            finally:
                self.fc.at = orig
        elif self.variant == "no_twin":
            # the twin safety override off, without touching agents/policy_v2.py (byte-identical to the validated
            # image): the override's twin call is the FIRST Nominal.p95 call of a decision, and only that one returns
            # None, so the override never fires; PPO's removal safety check (a later call) still gets the real value
            orig = pv.Nominal.__dict__["p95"]
            real = orig.__func__
            state = {"first": True}

            def p95(cls, pods_by_node, demand):
                if state["first"]:
                    state["first"] = False
                    return None
                return real(cls, pods_by_node, demand)
            pv.Nominal.p95 = classmethod(p95)
            try:
                super().__call__(w)
            finally:
                pv.Nominal.p95 = orig
        else:
            super().__call__(w)


def main():
    settings.forecast_day_origin_epoch = float(co.BASE)
    settings.forecast_day_seconds = 3600
    tr = rl2.twin_v2()
    eps = episodes()
    rows, t0 = [], time.time()
    for e in eps:
        fc = co.Forecasts(e)
        for k in (1.0, 0.8):
            for v in VARIANTS:
                r = co.run(Ablated(v, fc), e, k, tr)
                rows.append({"trace": e["name"], "k": k, "variant": v, "sla_violation_s": round(r["sla_violation_min"] * 60),
                             "p95_max_ms": r["p95_max_ms"], "p95_median_ms": r["p95_median_ms"],
                             "worker_hours": r["worker_hours"], "worker_usd": r["worker_usd"],
                             "pod_changes": r["pod_changes"], "node_changes": r["node_changes"],
                             "worker_add_min": (r["worker_add_min"] or [None])[0]})
        print(f"{e['name']} done ({time.time() - t0:.0f} s)", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "ablation.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    agg = {}
    for k in (1.0, 0.8):
        for v in VARIANTS:
            rs = [r for r in rows if r["k"] == k and r["variant"] == v]
            agg[f"k{k}_{v}"] = {"episodes": len(rs), "sla_violation_s_sum": sum(r["sla_violation_s"] for r in rs),
                                "p95_max_ms": max(r["p95_max_ms"] for r in rs),
                                "p95_median_ms_median": float(np.median([r["p95_median_ms"] for r in rs])),
                                "worker_hours_mean": round(float(np.mean([r["worker_hours"] for r in rs])), 3),
                                "worker_usd_sum": round(sum(r["worker_usd"] for r in rs), 4),
                                "pod_changes_mean": round(float(np.mean([r["pod_changes"] for r in rs])), 2),
                                "node_changes_mean": round(float(np.mean([r["node_changes"] for r in rs])), 2),
                                "worker_add_min_mean": round(float(np.mean([r["worker_add_min"] for r in rs if r["worker_add_min"] is not None] or [np.nan])), 1)}
    (OUT / "ablation.json").write_text(json.dumps({"note": "SIMULATION (digital twin), not measurements",
                                                   "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                                   "episodes": [e["name"] for e in eps], "aggregate": agg}, indent=1))
    for key, a in agg.items():
        print(key, a)


if __name__ == "__main__":
    main()
