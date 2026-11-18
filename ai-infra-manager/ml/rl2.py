"""Day 6 v2: rules v2, RL v2 (robust PPO with action masking), hybrid policy, comparison, Night 4 script.

Everything is chosen on VALIDATION episodes (Night 3 days 8-9, Night 2 20:00-22:00). Analysis may also
look at the training episodes. Night 3 test days and Night 2 test are not used here at all; Night 4 is
the single final held-out evaluation (`night4_eval`, run once after Night 4 has finished). Day 8
reserved days are never read (`rl.trace_days` asserts it).

Twin: v2 (ml/models/twin_v2.json: connection balancing, ramp term, 1-min window lag) unless noted.

    python -m ml.rl2 diagnose          # why do rules / aws_tt violate the SLA? (train + val episodes)
    python -m ml.rl2 tune_rules        # rules v2 grid on validation -> ml/models/rules_v2.json
    python -m ml.rl2 train [steps] [seeds]
    python -m ml.rl2 select            # choose the RL v2 seed on validation
    python -m ml.rl2 compare           # all policies on validation (daily / spikes / stress)
    python -m ml.rl2 night4            # FINAL held-out (run once, after Night 4)
"""
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

from ml import rl
from ml import twin as tw

ROOT = Path(__file__).resolve().parents[1]
RESULTS, MODELS = rl.RESULTS, rl.MODELS
STEP, SLA = rl.STEP, rl.SLA


def twin_v2() -> dict:
    tr = tw.load_v2()
    assert tr is not None, "run `python -m ml.twin fit_v2` first"
    return {k: tr[k] for k in ("k_ramp", "lag", "warm_cap", "warm_s", "conn_life_s")}


def run(policy, ep: dict, k: float = 1.0, transient=None, record: bool = False, node_s=None) -> dict:
    """One episode in the twin; same accounting as rl.run_policy (reward = Day 6 v1 reward)."""
    w = rl.World(ep, k, 1.0, cooldowns=getattr(policy, "cooldowns", True), transient=transient, node_s=node_s)
    if hasattr(policy, "reset"):
        policy.reset(w)
    reward, trace = 0.0, []
    last_down = -1e18
    while not w.done:
        st0 = (w.executed, w.refused)
        spec0, workers0 = w.sim.spec, len(w.sim.workers)
        policy(w)
        if w.sim.spec < spec0 or len(w.sim.workers) < workers0:
            last_down = w.sim.t
        r = w.advance()
        reward += (-rl.W_SLA * float(r["violation"]) - rl.W_SEV * r["over"] - rl.W_COST * r["cost_step"]
                   - rl.W_POD * w.sim.spec - rl.W_ACT * (w.executed - st0[0]) - rl.W_REF * (w.refused - st0[1]))
        if record:
            s = w.sim
            trace.append({"t": s.t, "demand": r["demand"], "p95": r["p95"], "violation": r["violation"],
                          "spec": s.spec, "ready": s.pods_by_node(), "workers": len(s.workers),
                          "joining": s.workers_joining(), "since_down_s": s.t - last_down})
    out = {**w.summary(), "reward": round(reward, 2)}
    if record:
        out["trace"] = trace
    return out


# ============================ diagnosis ============================

def cause(x: dict) -> str:
    """Why was this step above the SLA? First matching reason."""
    ready = x["ready"]
    if x["joining"]:
        return "worker requested, not Ready yet (node timing)"
    if x["since_down_s"] <= 600:
        return "within 10 min after a scale-down"
    if x["workers"] == 0 and ready[0] < tw.NODE_MAX_PODS:
        return "server not full (free pods unused), no worker"
    if x["workers"] == 0:
        return "server full, no worker requested (node timing)"
    if sum(ready) < x["spec"] or sum(ready[1:]) < tw.NODE_MAX_PODS:
        return "worker Ready but its pods not (all) there"
    return "at the plannable maximum (8 pods) / transient"


def diagnose() -> None:
    tr = twin_v2()
    eps = [e for e in rl.episodes("train") if e["name"].startswith("night3")] + \
          [e for e in rl.episodes("train") if e["name"].startswith("night2")][::3] + rl.episodes("val")
    out = {}
    for make in (rl.RulesPolicy, rl.AWSTargetTracking, rl.HPAPolicy, rl.ThresholdPolicy):
        for k in (1.0, 0.8):
            causes, tot = {}, {"violation_min": 0.0, "worker_usd": 0.0, "pod_hours": 0.0, "actions": 0}
            lead = []
            for ep in eps:
                p = make()
                r = run(p, ep, k, tr, record=True)
                tot["violation_min"] += r["sla_violation_min"]
                tot["worker_usd"] += r["worker_usd"]
                tot["pod_hours"] += r["pod_hours"]
                tot["actions"] += r["actions"]
                for x in r["trace"]:
                    if x["violation"]:
                        c = cause(x)
                        causes[c] = causes.get(c, 0) + 0.5
                # node lead time: first step where demand exceeds what 4 server pods hold at the SLA
                cap4 = rl.ScaledQueueing(tw.load()[0], k).capacity_rps([4, 0], 1)
                over = [x for x in r["trace"] if x["demand"] > cap4]
                if over:
                    t_over = over[0]["t"]
                    ready_t = next((x["t"] for x in r["trace"] if x["workers"] and not x["joining"]
                                    and x["t"] >= t_over - 3600), None)
                    first_ready = next((x["t"] for x in r["trace"] if x["workers"] - x["joining"] > 0), None)
                    lead.append(None if first_ready is None else round(t_over - first_ready))
            name = f"{make().name}@k={k}"
            out[name] = {"totals": {kk: round(v, 3) for kk, v in tot.items()},
                         "violation_min_by_cause": dict(sorted(causes.items(), key=lambda kv: -kv[1])),
                         "worker_ready_lead_s_before_demand_exceeds_server": lead,
                         "avg_pods": round(tot["pod_hours"] / (len(eps) and sum(len(e["demand"]) for e in eps) * STEP / 3600), 2)}
            print(name, json.dumps(out[name]))
    out["episodes"] = [e["name"] for e in eps]
    out["twin"] = {"version": "v2", **tr}
    (RESULTS / "day6v2_diagnose.json").write_text(json.dumps(out, indent=1))


# ============================ rules v2 ============================

class RulesV2Policy:
    """agents/rules_v2.py in the twin, with our cooldowns (refusals avoided: it checks them first)."""
    cooldowns = True

    def __init__(self, params=None):
        from agents.rules_v2 import RulesV2, RulesV2Params
        self.r = RulesV2(params or RulesV2Params())
        self.name = "rules_v2"
        self.win = []

    def reset(self, w):
        self.win = []

    def obs(self, w) -> dict:
        s = w.sim
        self.win = (self.win + [w.rps_1m()])[-self.r.p.down_window_min * 2:]
        return {"rps_1m": w.rps_1m(), "rps_5m": w.rps_5m(), "p95": w.p95, "forecast": w.forecast(),
                "spec": s.spec, "workers": len(s.workers), "workers_ready": s.workers_ready(),
                "workers_joining": s.workers_joining(), "demand_window": list(self.win),
                "in_cooldown": lambda a, prm: not s.allowed(a, prm)[0]}

    def __call__(self, w):
        a, prm, _ = self.r.decide(self.obs(w))
        if a != "wait":
            w.act(a, prm)


RULES_V2_GRID = {"pods_mode": ["full", "need"], "target_util": [0.6, 0.7], "node_up_frac": [0.5, 0.6, 0.7, 0.8],
                 "down_window_min": [10, 20], "down_frac": [0.4, 0.5]}
RULES_V2_FILE = MODELS / "rules_v2.json"


def totals(rows: list[dict]) -> dict:
    t = {k: round(sum(r[k] for r in rows), 4) for k in ("sla_violation_min", "worker_usd", "actions", "refused",
                                                        "pod_hours", "reward")}
    t["steps"] = sum(r["steps"] for r in rows)
    return t


def score(make, eps, tr, ks=(1.0, 0.8)) -> dict:
    out = {}
    for k in ks:
        out[k] = totals([run(make(), ep, k, tr) for ep in eps])
    return out


def load_rules_v2():
    from agents.rules_v2 import RulesV2Params
    if not RULES_V2_FILE.exists():
        return RulesV2Params()
    return RulesV2Params(**json.loads(RULES_V2_FILE.read_text())["params"])


def tune_rules() -> None:
    """Grid on VALIDATION (twin v2, k = 1.0 and 0.8). Rule fixed in advance: lowest worker cost among
    settings whose summed SLA-violation minutes are <= AWS-like's; tie -> fewer actions; if none
    qualifies, the fewest violation minutes."""
    import itertools
    from agents.rules_v2 import RulesV2Params
    tr = twin_v2()
    eps = rl.episodes("val")
    ref = score(rl.AWSTargetTracking, eps, tr)
    ref_v = sum(v["sla_violation_min"] for v in ref.values())
    print("aws_tt val", ref)
    rows = []
    for vals in itertools.product(*RULES_V2_GRID.values()):
        prm = dict(zip(RULES_V2_GRID, vals))
        if prm["pods_mode"] == "full" and prm["target_util"] != 0.7:
            continue                                     # target_util unused in full mode
        sc = score(lambda: RulesV2Policy(RulesV2Params(**prm)), eps, tr)
        rows.append({"params": prm, "viol_min": sum(v["sla_violation_min"] for v in sc.values()),
                     "worker_usd": sc[1.0]["worker_usd"], "actions": sc[1.0]["actions"], "by_k": sc})
    ok = [r for r in rows if r["viol_min"] <= ref_v]
    best = min(ok, key=lambda r: (r["worker_usd"], r["actions"])) if ok else min(rows, key=lambda r: r["viol_min"])
    for r in sorted(rows, key=lambda r: (r["viol_min"], r["worker_usd"]))[:12]:
        print(r["params"], r["viol_min"], r["worker_usd"], r["actions"])
    print("chosen", best["params"], best["viol_min"], best["worker_usd"])
    RULES_V2_FILE.write_text(json.dumps({"params": {**RulesV2Params().as_dict(), **best["params"]},
                                         "chosen_on": "validation", "aws_tt_val_violation_min": ref_v}, indent=1))
    (RESULTS / "day6v2_rules_tune.json").write_text(json.dumps(
        {"rule": "lowest worker cost among settings with summed val SLA-violation minutes (k=1.0 + k=0.8) <= AWS-like; tie -> fewer actions",
         "grid": RULES_V2_GRID, "aws_tt_val": ref, "aws_tt_val_violation_min_k1_plus_k08": ref_v,
         "qualifying": len(ok), "of": len(rows), "chosen": best, "all": rows}, indent=1))


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "diagnose"
    {"diagnose": diagnose, "tune_rules": tune_rules}[cmd]()
