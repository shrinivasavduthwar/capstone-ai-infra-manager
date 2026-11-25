"""Offline evidence for the final-experiment candidates (docs/final_protocol.md section 6) - ESTIMATES, not measurements.

    python -m experiments.candidates_offline          -> experiments/results/candidates_offline.json (new file)

The REAL live policy (agents/policy_v2.ScalingPolicyV2 "hybrid_p1": rules v2 + twin override + PPO removal) runs every
30 s in the digital twin (twin v1 + the v2 transient terms, as `ml.rl2.compare`), at nominal capacity (k 1.0) and
pessimistic capacity (k 0.8). Its forecast comes from the LIVE code (`ml.forecast_night3.predict_live`, margins and
trust gate included) on the trace's own past (the previous compressed day + the current day up to "now").
Baseline: AWS-like target tracking in the same twin (`ml.rl.AWSTargetTracking`; the node part of methods a / b).

Variants: c0 (live), c1 (node_forecast_horizon_s 180), c2 (c1 + forecaster lstm_demand_only).
Traces (no reserved day; `ml.rl.trace_days` asserts it): the pilot1 trace (Night 4 days 1-2 + the injected spike;
W = history, D = measured), Night 3 days 1-11 and Night 4 days 1-11 (each with the previous day as history).
Starting state as the final protocol: 3 app copies, no web worker.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from agents import policy_v2 as pv
from core.config import settings
from ml import forecast_night3 as f3
from ml import rl, rl2

ROOT = rl.ROOT if hasattr(rl, "ROOT") else f3.ROOT
OUT = f3.ROOT / "experiments" / "results" / "candidates_offline.json"
BASE = 1_800_000_000 - 1_800_000_000 % 3600          # epoch of the history day's start (a whole hour)
VARIANTS = {"c0": (None, "seasonal_naive"), "c1": (180.0, "seasonal_naive"), "c2": (180.0, "lstm_demand_only")}
RESERVED = {f"2026-11-{d}" for d in range(14, 22)}


def raw_days(name: str) -> tuple[list[str], np.ndarray]:
    d = json.loads((f3.ROOT / "experiments" / "traces" / f"{name}_trace.json").read_text())
    days = d["days"] if isinstance(d["days"], list) else d["days"]
    assert not set(days) & RESERVED, "reserved days must never be used"
    x = np.asarray(d["target_rps"], float)
    return days, x.reshape(-1, 240)


def episodes() -> list[dict]:
    out = []
    days, x = raw_days("pilot")
    out.append({"name": "pilot1_D", "prev15": x[0], "cur15": x[1]})
    for tr in ("night3", "night4"):
        days, x = raw_days(tr)
        for k in range(1, min(12, len(x))):
            out.append({"name": f"{tr}_day{k}", "prev15": x[k - 1], "cur15": x[k]})
    for e in out:
        e["demand"], e["prev"] = rl._halve(e["cur15"]), rl._halve(e["prev15"])
    return out


class Forecasts:
    """predict_live on the episode's own past; cached per (model, step) - independent of the policy."""

    def __init__(self, ep: dict):
        n = len(ep["prev15"])
        r = np.concatenate([ep["prev15"], ep["cur15"]])
        t = BASE + 15.0 * np.arange(len(r))
        self.df = pd.DataFrame({"timestamp": t, "request_rate": r, "cpu_cores": r / 100, "p95_latency": 0.13,
                                "node_cpu_busy": 0.5})
        self.n_prev = n
        self.cache: dict = {}
        self.loaders: dict = {}

    def at(self, model: str, i: int) -> dict:
        key = (model, i)
        if key not in self.cache:
            now = BASE + 3600 + 30 * i
            hist = self.df[self.df.timestamp < now]
            fetch = lambda end, steps: hist.tail(steps)            # noqa: E731
            loader = None
            if model == "lstm_demand_only":
                from ml import forecast_demand_only as fdo
                if "dem" not in self.loaders:
                    self.loaders["dem"] = fdo.load_model()
                loader = lambda: self.loaders["dem"]               # noqa: E731
            self.cache[key] = f3.predict_live(datetime.fromtimestamp(now, timezone.utc), fetch=fetch, model=model,
                                              loader=loader)
        return self.cache[key]


_MODELS: dict = {}


class LivePolicy:
    """agents/policy_v2.ScalingPolicyV2('hybrid_p1') driven from the twin world."""
    cooldowns = True

    def __init__(self, horizon, model, fc: Forecasts):
        settings.node_forecast_horizon_s = horizon
        self.p = pv.ScalingPolicyV2("hybrid_p1")
        settings.node_forecast_horizon_s = None
        self.model, self.fc = model, fc
        self.log: list[dict] = []

    def reset(self, w):
        pass

    def __call__(self, w):
        s = w.sim
        now_epoch = BASE + 3600 + 30 * w.i
        f = self.fc.at(self.model, w.i)
        if f.get("usable") and f.get("trusted") is False:      # the live trust gate (policy_v2.view)
            f = {**f, "usable": False, "forecast_untrusted": True}
        joining_launch = None
        if s.workers_joining():
            launched = now_epoch - (s.t - s.workers[-1]["since"])
            joining_launch = datetime.fromtimestamp(launched, timezone.utc).isoformat()
        o = {"rps_1m": w.rps_1m(), "rps_5m": w.rps_5m(), "p95": w.p95, "forecast": f, "spec": s.spec,
             "workers": len(s.workers), "workers_ready": s.workers_ready(), "workers_joining": s.workers_joining(),
             "pods_by_node": s.pods_by_node(), "joining_launch": joining_launch,
             "in_cooldown": lambda a, prm: not s.allowed(a, prm)[0], "now": datetime.fromtimestamp(now_epoch, timezone.utc)}
        self.p.view = lambda inp, now: o                        # noqa: E731
        out = self.p.decide({}, o["now"])
        if out["action"] != "wait":
            st = w.act(out["action"], out["params"])
            self.log.append({"min": round(w.i * 30 / 60, 2), "action": out["action"], "params": out["params"],
                             "trigger": out.get("trigger"), "status": st})


def run(policy, ep: dict, k: float, tr: dict) -> dict:
    w = rl.World(ep, k, 1.0, cooldowns=getattr(policy, "cooldowns", True), transient=tr)
    w.sim.max_workers = 1
    p95s, adds, removes, pod_changes, node_changes = [], [], [], 0, 0
    while not w.done:
        spec0, nw0 = w.sim.spec, len(w.sim.workers)
        policy(w)
        if len(w.sim.workers) > nw0:
            adds.append(round(w.i * 30 / 60, 2))
        if len(w.sim.workers) < nw0:
            removes.append(round(w.i * 30 / 60, 2))
        pod_changes += int(w.sim.spec != spec0)
        node_changes += int(len(w.sim.workers) != nw0)
        r = w.advance()
        p95s.append(r["p95"])
    s = w.summary()
    return {"sla_violation_min": s["sla_violation_min"], "worker_hours": s["worker_hours"], "worker_usd": s["worker_usd"],
            "pod_hours": s["pod_hours"], "p95_max_ms": round(1000 * max(p95s)), "p95_median_ms": round(1000 * float(np.median(p95s))),
            "worker_add_min": adds, "worker_remove_min": removes, "pod_changes": pod_changes, "node_changes": node_changes}


def main():
    settings.forecast_day_origin_epoch = float(BASE)
    settings.forecast_day_seconds = 3600
    tr = rl2.twin_v2()
    eps = episodes()
    res: dict = {"note": "ESTIMATES from the digital twin (twin v1 + v2 transient terms), not measurements",
                 "traces": [e["name"] for e in eps], "variants": {k: {"node_forecast_horizon_s": h, "forecaster": m}
                                                                  for k, (h, m) in VARIANTS.items()},
                 "conditions": ["k1.0", "k0.8"], "runs": {}}
    t0 = time.time()
    for e in eps:
        fc = Forecasts(e)
        row = {}
        for kk in (1.0, 0.8):
            cond = f"k{kk}"
            row[cond] = {"aws_tt": run(rl.AWSTargetTracking(), e, kk, tr)}
            for name, (h, m) in VARIANTS.items():
                pol = LivePolicy(h, m, fc)
                row[cond][name] = {**run(pol, e, kk, tr), "decisions": pol.log}
        row["forecast_untrusted_pct"] = {m: round(100 * np.mean([not (fc.at(m, i).get("usable") and fc.at(m, i).get("trusted"))
                                                                for i in range(len(e["demand"]))]), 1)
                                         for m in ("seasonal_naive", "lstm_demand_only")}
        res["runs"][e["name"]] = row
        print(f"{e['name']}: " + " | ".join(f"{v} add {row['k1.0'][v]['worker_add_min'][:1]} wh {row['k1.0'][v]['worker_hours']} "
                                            f"sla {row['k1.0'][v]['sla_violation_min']}/{row['k0.8'][v]['sla_violation_min']}"
                                            for v in ("aws_tt", "c0", "c1", "c2")) + f"  ({time.time() - t0:.0f} s)", flush=True)
    OUT.write_text(json.dumps(res, indent=1, default=str))
    print("wrote", OUT)


if __name__ == "__main__":
    main() if sys.argv[1:] in ([], ["run"]) else print(__doc__)
