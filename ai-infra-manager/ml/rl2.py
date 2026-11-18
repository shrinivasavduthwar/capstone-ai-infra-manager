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

import gymnasium as gym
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
    if isinstance(policy, rl.PPOPolicy):
        policy.env = rl.InfraEnv([ep], randomize=False)
    reward, reward2, trace = 0.0, 0.0, []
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
        reward2 += (-R_SLA * float(r["violation"]) - R_SEV * r["over"] - R_COST * r["cost_step"]
                    - R_ACT * (w.executed - st0[0]) - R_POD * w.sim.spec)
        if record:
            s = w.sim
            trace.append({"t": s.t, "demand": r["demand"], "p95": r["p95"], "violation": r["violation"],
                          "spec": s.spec, "ready": s.pods_by_node(), "workers": len(s.workers),
                          "joining": s.workers_joining(), "since_down_s": s.t - last_down})
    out = {**w.summary(), "reward": round(float(reward), 2), "reward_v2": round(float(reward2), 2),
           "severity": round(float(w.sev), 4)}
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
    t = {k: round(float(sum(r[k] for r in rows)), 4) for k in ("sla_violation_min", "worker_usd", "actions", "refused",
                                                               "pod_hours", "reward", "reward_v2")}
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


# ============================ RL v2 ============================

R_SLA, R_SEV, R_COST, R_ACT, R_POD = 25.0, 25.0, 100.0, 0.01, 0.001
# one SLA-violation minute = 2 steps x 25 = 50 (+ severity); one worker-hour = 100 x $0.0923 = 9.2:
# an SLA minute costs ~5.4 worker-hours. Actions: small penalty; pods: tie-break only.
ACTIONS2 = ["wait", "pods-1", "pods+1", "pods->full", "nodes+1", "nodes-1"]
HYBRID_ACTIONS = ["wait", "nodes-1"]
NOMINAL = None


def nominal_model():
    """The planning model the POLICY may use (v1 queueing at nominal capacity; the policy never sees
    the randomised true capacity)."""
    global NOMINAL
    if NOMINAL is None:
        NOMINAL = tw.load()[0]
    return NOMINAL


def predicted_p95(pods_by_node: list[int], demand: float) -> float:
    return float(nominal_model().predict([demand], np.array([pods_by_node], float), [1])[0])


class Features:
    """Observation for RL v2 (20 values, raw; normalised with the VecNormalize training statistics)."""
    n = 20

    def __init__(self):
        self.last_down = -1e18

    def note(self, w, spec0, workers0):
        if w.sim.spec < spec0 or len(w.sim.workers) < workers0:
            self.last_down = w.sim.t

    @staticmethod
    def planned(w) -> tuple[float, float]:
        """(demand projected 120 s ahead from the 1-min vs 5-min trend, conservative forecast peak)."""
        fc = w.forecast()
        d1, d5 = w.rps_1m(), w.rps_5m()
        proj = d1 + max(0.0, (d1 - d5) / 120.0) * 120.0
        f10 = fc["demand_peak_conservative"] if fc["usable"] else d1
        return proj, f10

    def __call__(self, w) -> list[float]:
        s = w.sim
        fc = w.forecast()
        d1, d5 = w.rps_1m(), w.rps_5m()
        proj, f10 = self.planned(w)
        cap = nominal_model().capacity_rps(s.pods_by_node(), 1)
        pos = (w.i % rl.DAY) / rl.DAY
        joining = s.workers_joining()
        prog = min(2.0, (s.t - s.workers[-1]["since"]) / 120.0) if joining else 0.0
        return [d1 / 300, (d1 - d5) / 100, f10 / 300, float(fc["usable"]), (cap - max(proj, f10)) / 300, cap / 300,
                s.spec / 10, sum(s.pods_by_node()) / 10, float(len(s.workers)), float(joining), prog,
                min(w.p95, 1.2) / 0.6, float(w.p95 > SLA), math.sin(2 * math.pi * pos), math.cos(2 * math.pi * pos),
                *w.cooldown_flags(), min(1.0, (s.t - self.last_down) / 600)]


def full_pods(w) -> int:
    return min(10, tw.NODE_MAX_PODS * (1 + w.sim.workers_ready()))


def mask_full(w) -> list[bool]:
    """Valid actions: inside the guardrails (pods 1..what the Ready nodes run, max workers) and not in cooldown."""
    s = w.sim
    spec, full = s.spec, full_pods(w)
    ok = lambda a, p: s.allowed(a, p)[0]
    return [True,
            spec - 1 >= 1 and ok("scale_pods", {"replicas": spec - 1}),
            spec + 1 <= full and ok("scale_pods", {"replicas": spec + 1}),
            full != spec and ok("scale_pods", {"replicas": full}),
            len(s.workers) < s.max_workers and ok("scale_nodes", {"delta": 1}),
            len(s.workers) >= 1 and s.workers_joining() == 0 and ok("scale_nodes", {"delta": -1})]


def apply_full(w, a: int) -> None:
    s = w.sim
    name = ACTIONS2[a]
    if name == "pods-1":
        w.act("scale_pods", {"replicas": s.spec - 1})
    elif name == "pods+1":
        w.act("scale_pods", {"replicas": s.spec + 1})
    elif name == "pods->full":
        w.act("scale_pods", {"replicas": full_pods(w)})
    elif name == "nodes+1":
        w.act("scale_nodes", {"delta": 1})
    elif name == "nodes-1":
        w.act("scale_nodes", {"delta": -1})


def safe_to_remove_worker(w) -> bool:
    """Safety: the server alone (4 pods) must hold max(projected demand, forecast peak) below the SLA."""
    proj, f10 = Features.planned(w)
    return predicted_p95([tw.NODE_MAX_PODS, 0], max(proj, f10, w.rps_1m())) <= SLA


def mask_hybrid(w, rules_acted: bool) -> list[bool]:
    s = w.sim
    can = (not rules_acted and len(s.workers) >= 1 and s.workers_joining() == 0
           and s.allowed("scale_nodes", {"delta": -1})[0] and safe_to_remove_worker(w))
    return [True, can]


class HybridRules:
    """Rules v2 owns every scale-UP (and the cost-neutral cleanup of pods left beyond the Ready nodes),
    plus a safety override: if the twin predicts p95 > SLA for the current Ready pods at the planned
    demand, scale up (pods to full, else the worker). Worker removal is left to PPO."""

    def __init__(self):
        from agents.rules_v2 import RulesV2
        self.r = RulesV2(load_rules_v2())

    def __call__(self, w) -> bool:
        s = w.sim
        o = {"rps_1m": w.rps_1m(), "rps_5m": w.rps_5m(), "p95": w.p95, "forecast": w.forecast(), "spec": s.spec,
             "workers": len(s.workers), "workers_ready": s.workers_ready(), "workers_joining": s.workers_joining(),
             "demand_window": [], "in_cooldown": lambda a, prm: not s.allowed(a, prm)[0]}  # empty window: no rule removal
        a, prm, _ = self.r.decide(o)
        if a != "wait" and not (a == "scale_nodes" and prm.get("delta") == -1):
            return w.act(a, prm) == "success"
        proj, f10 = Features.planned(w)
        if predicted_p95(s.pods_by_node(), max(proj, f10, w.rps_1m())) > SLA:
            full = full_pods(w)
            if s.spec < full and s.allowed("scale_pods", {"replicas": full})[0]:
                return w.act("scale_pods", {"replicas": full}) == "success"
            if len(s.workers) < s.max_workers and s.allowed("scale_nodes", {"delta": 1})[0]:
                return w.act("scale_nodes", {"delta": 1}) == "success"
        return False


def inject_spikes(demand, rng, n_max=3):
    """1-3 random spikes: +30-100 % of max(local demand, 80 req/s), rise 1-3 steps, hold 2-8 min."""
    d = np.array(demand, float)
    for _ in range(rng.integers(1, n_max + 1)):
        st = int(rng.integers(5, max(6, len(d) - 20)))
        rise, hold = int(rng.integers(1, 4)), int(rng.integers(4, 17))
        h = rng.uniform(0.3, 1.0) * max(d[st], 80.0)
        for j in range(2 * rise + hold):
            i = st + j
            if i >= len(d):
                break
            f = (j + 1) / (rise + 1) if j < rise else 1.0 if j < rise + hold else 1 - (j - rise - hold + 1) / (rise + 1)
            d[i] += h * max(0.0, f)
    return np.clip(d, 0, 450)


def warp(x, f):
    """Time warp: f > 1 = faster ramps (the day passes faster), f < 1 = slower."""
    if x is None:
        return None
    x = np.asarray(x, float)
    n = int((len(x) - 1) / f) + 1
    return np.interp(np.arange(n) * f, np.arange(len(x)), x)


class InfraEnvV2(gym.Env):
    metadata = {"render_modes": []}

    def __init__(self, eps, seed=0, hybrid=False, randomize=True, sla_w: float = R_SLA):
        super().__init__()
        self.sla_w = sla_w
        self.daily = [e for e in eps if e.get("prev") is not None]
        self.eps = eps
        self.rng = np.random.default_rng(seed)
        self.hybrid, self.randomize = hybrid, randomize
        self.stage = 1
        self.observation_space = gym.spaces.Box(-np.inf, np.inf, (Features.n,), np.float32)
        self.action_space = gym.spaces.Discrete(len(HYBRID_ACTIONS if hybrid else ACTIONS2))
        self.tr0 = twin_v2()
        self.w, self.f, self.rules, self.rules_acted = None, None, None, False

    def set_stage(self, stage: int) -> None:
        self.stage = stage

    def _pre(self):
        """Hybrid: the rules act first in each pass; PPO may act only if they did not."""
        self.rules_acted = bool(self.rules(self.w)) if self.hybrid else False

    def obs(self):
        return np.array(self.f(self.w), np.float32)

    def action_masks(self):
        return np.array(mask_hybrid(self.w, self.rules_acted) if self.hybrid else mask_full(self.w), bool)

    def reset(self, seed=None, options=None):
        if seed is not None:
            self.rng = np.random.default_rng(seed)
        r = self.rng
        pool = self.daily if self.stage == 0 else self.eps
        ep = dict(pool[r.integers(len(pool))])
        if self.randomize:
            fw = r.uniform(0.8, 1.25)
            ep["demand"], ep["prev"] = warp(ep["demand"], fw), warp(ep.get("prev"), fw)
            if self.stage >= 1 and r.random() < 0.5:
                ep["demand"] = inject_spikes(ep["demand"], r)
            k, ds = r.uniform(0.8, 1.2), r.uniform(0.85, 1.15)
            tr = {**self.tr0, "k_ramp": r.uniform(0, 4), "lag": r.uniform(0.5, 1.0), "conn_life_s": r.uniform(10, 40)}
            node_s = r.uniform(30, 120)
        else:
            k, ds, tr, node_s = 1.0, 1.0, self.tr0, None
        self.w = rl.World(ep, k, ds, cooldowns=True, transient=tr, node_s=node_s)
        self.f = Features()
        self.rules = HybridRules() if self.hybrid else None
        self._pre()
        return self.obs(), {}

    def step(self, a):
        w = self.w
        spec0, workers0, ex0 = w.sim.spec, len(w.sim.workers), w.executed
        mask = self.action_masks()
        if mask[int(a)]:
            if self.hybrid:
                if HYBRID_ACTIONS[int(a)] == "nodes-1":
                    w.act("scale_nodes", {"delta": -1})
            else:
                apply_full(w, int(a))
        self.f.note(w, spec0, workers0)
        r = w.advance()
        reward = (-self.sla_w * float(r["violation"]) - self.sla_w * r["over"] - R_COST * r["cost_step"]
                  - R_ACT * (w.executed - ex0) - R_POD * w.sim.spec)
        if not w.done:
            self._pre()
        return self.obs(), reward, w.done, False, {}


class PPOv2Policy:
    """A trained MaskablePPO in the evaluation loop: deterministic, masked, observations normalised
    with the training statistics."""
    cooldowns = True

    def __init__(self, path, hybrid=False, name=None):
        from sb3_contrib import MaskablePPO
        self.m = MaskablePPO.load(path, device="cpu")
        st = json.loads(Path(str(path).replace(".zip", "_obsnorm.json")).read_text())
        self.mean, self.var = np.array(st["mean"]), np.array(st["var"])
        self.hybrid = hybrid
        self.name = name or ("hybrid" if hybrid else "rl_ppo_v2")

    def reset(self, w):
        self.f = Features()
        self.rules = HybridRules() if self.hybrid else None

    def __call__(self, w):
        spec0, workers0 = w.sim.spec, len(w.sim.workers)
        acted = bool(self.rules(w)) if self.hybrid else False
        o = np.clip((np.array(self.f(w)) - self.mean) / np.sqrt(self.var + 1e-8), -10, 10).astype(np.float32)
        mask = np.array(mask_hybrid(w, acted) if self.hybrid else mask_full(w), bool)
        a, _ = self.m.predict(o, action_masks=mask, deterministic=True)
        a = int(a)
        if mask[a]:
            if self.hybrid:
                if HYBRID_ACTIONS[a] == "nodes-1":
                    w.act("scale_nodes", {"delta": -1})
            else:
                apply_full(w, a)
        self.f.note(w, spec0, workers0)


def make_env2(seed, hybrid, sla_w=R_SLA):
    def f():
        return InfraEnvV2(rl.episodes("train"), seed=seed, hybrid=hybrid, sla_w=sla_w)
    return f


def train2(steps: int = 3_000_000, seeds=(0, 1, 2), hybrid=False, curriculum=0.25) -> None:
    """MaskablePPO (sb3-contrib), 8 envs, VecNormalize on observations. Curriculum: the first
    `curriculum` share of the steps uses daily-pattern days only, no injected spikes."""
    import torch
    from sb3_contrib import MaskablePPO
    from stable_baselines3.common.callbacks import BaseCallback
    from stable_baselines3.common.vec_env import SubprocVecEnv, VecNormalize
    torch.set_num_threads(1)
    tag = "hybrid" if hybrid else "ppo_v2"
    log = {}

    class Stage(BaseCallback):
        switched = False

        def _on_step(self):
            if not self.switched and self.num_timesteps >= curriculum * steps:
                self.training_env.env_method("set_stage", 1)
                self.switched = True
                print(f"  curriculum: spikes from step {self.num_timesteps}", flush=True)
            return True

    for seed in seeds:
        t0 = time.time()
        venv = VecNormalize(SubprocVecEnv([make_env2(seed * 100 + i, hybrid) for i in range(8)]),
                            norm_obs=True, norm_reward=False, clip_obs=10.0)
        if curriculum > 0:
            venv.env_method("set_stage", 0)
        m = MaskablePPO("MlpPolicy", venv, n_steps=480, batch_size=960, n_epochs=10, gamma=0.99, gae_lambda=0.95,
                        learning_rate=3e-4, ent_coef=0.01, seed=seed, device="cpu", verbose=0,
                        policy_kwargs={"net_arch": [128, 128]})
        m.learn(total_timesteps=steps, callback=Stage())
        path = MODELS / f"rl_{tag}_seed{seed}.zip"
        m.save(path)
        Path(str(path).replace(".zip", "_obsnorm.json")).write_text(json.dumps(
            {"mean": venv.obs_rms.mean.tolist(), "var": venv.obs_rms.var.tolist()}))
        venv.close()
        log[seed] = {"steps": steps, "minutes": round((time.time() - t0) / 60, 1)}
        print(tag, "seed", seed, log[seed], flush=True)
    (RESULTS / f"day6v2_train_{tag}.json").write_text(json.dumps(
        {"algo": "MaskablePPO (sb3-contrib 2.9.2)", "steps_per_seed": steps, "seeds": log, "curriculum_share": curriculum,
         "hyper": {"n_envs": 8, "n_steps": 480, "batch": 960, "epochs": 10, "gamma": 0.99, "lr": 3e-4,
                   "ent_coef": 0.01, "net": [128, 128], "obs_norm": "VecNormalize"},
         "reward": {"sla_step": R_SLA, "severity": R_SEV, "cost_per_usd": R_COST, "action": R_ACT, "pod": R_POD},
         "randomisation": {"capacity_k": [0.8, 1.2], "demand_scale": [0.85, 1.15], "time_warp": [0.8, 1.25],
                           "injected_spikes": "p=0.5 per episode after the curriculum stage, 1-3 spikes, +30-100 %, 2-8 min",
                           "node_join_s": [30, 120], "k_ramp": [0, 4], "lag": [0.5, 1.0], "conn_life_s": [10, 40]}},
        indent=1))


def smoke2() -> None:
    for hybrid in (False, True):
        env = InfraEnvV2(rl.episodes("train"), seed=0, hybrid=hybrid)
        env.reset()
        t0, n = time.time(), 0
        rng = np.random.default_rng(0)
        for _ in range(3000):
            a = rng.choice(np.flatnonzero(env.action_masks()))
            _, _, done, _, _ = env.step(a)
            n += 1
            if done:
                env.reset()
        print("hybrid" if hybrid else "full", f"{n / (time.time() - t0):.0f} env steps/s (random masked actions)")


# ============================ selection + comparison (validation only) ============================

SELECTION_RULE = ("eligible: SLA-violation minutes on the validation episodes (twin v2) no worse than AWS-like's, "
                  "both at k=1.0 and at k=0.8 (capacity -20 %); choose the lowest worker $ at k=1.0; tie -> fewer "
                  "actions. If RL v2 / hybrid are not eligible or not the cheapest, that is reported as is.")
GROUPS = {"daily": ["night3_day8", "night3_day9"], "spikes": ["night2_val"]}


def reward_v2(r: dict) -> float:
    return r["reward_v2"]


def select2() -> None:
    """Choose the seed of each RL v2 variant on validation: highest summed v2 reward at k=1.0 and 0.8."""
    import shutil
    tr = twin_v2()
    out = {}
    for tag, hybrid in (("ppo_v2", False), ("hybrid", True)):
        f = RESULTS / f"day6v2_train_{tag}.json"
        if not f.exists():
            continue
        seeds = json.loads(f.read_text())["seeds"]
        res = {}
        for sd in seeds:
            path = MODELS / f"rl_{tag}_seed{sd}.zip"
            tot = 0.0
            for k in (1.0, 0.8):
                for ep in rl.episodes("val"):
                    tot += run(PPOv2Policy(path, hybrid), ep, k, tr)["reward_v2"]
            res[f"seed{sd}"] = round(tot, 2)
            print(tag, sd, res[f"seed{sd}"], flush=True)
        best = max(res, key=res.get)
        src = MODELS / f"rl_{tag}_{best}.zip"
        shutil.copy(src, MODELS / f"rl_{tag}.zip")
        shutil.copy(str(src).replace(".zip", "_obsnorm.json"), MODELS / f"rl_{tag}_obsnorm.json")
        out[tag] = {"val_reward_v2_by_seed": res, "chosen": best}
    out["rule"] = "highest summed validation reward (v2 weights) at k=1.0 and k=0.8, twin v2"
    (RESULTS / "day6v2_select.json").write_text(json.dumps(out, indent=1))


def all_policies() -> dict:
    out = {"rules_v1": rl.RulesPolicy, "rules_v2": lambda: RulesV2Policy(load_rules_v2()),
           "hpa": rl.HPAPolicy, "threshold": rl.ThresholdPolicy, "aws_tt": rl.AWSTargetTracking}
    if (MODELS / "rl_ppo.zip").exists():
        out["ppo_v1"] = lambda: rl.PPOPolicy(MODELS / "rl_ppo.zip")
    if (MODELS / "rl_ppo_v2.zip").exists():
        out["ppo_v2"] = lambda: PPOv2Policy(MODELS / "rl_ppo_v2.zip")
    if (MODELS / "rl_hybrid.zip").exists():
        out["hybrid"] = lambda: PPOv2Policy(MODELS / "rl_hybrid.zip", hybrid=True)
    sw = sweep_winner()
    if sw:
        name, path, hyb = sw
        out[name] = lambda: PPOv2Policy(path, hybrid=hyb)
    return out


def sweep_winner():
    """The SLA-penalty sweep's pick on validation (day6v2_sweep_val.json), if it is an RL variant:
    (name, model path of its chosen seed, hybrid?) or None."""
    f = RESULTS / "day6v2_sweep_val.json"
    if not f.exists():
        return None
    d = json.loads(f.read_text())
    name = d["selection"]["chosen"]
    if name not in d["seeds"]:
        return None                      # rules_v2 / aws_tt won: nothing to add
    variant, x = name.rsplit("_p", 1)
    path = MODELS / f"rl_{variant}_p{x}_seed{d['seeds'][name]['chosen_seed']}.zip"
    return (name, path, variant == "hybrid") if path.exists() else None


def table(eps, conditions, pols=None) -> dict:
    """{policy: {condition: {group: totals, 'all': totals, 'episodes': {...}}}}"""
    pols = pols or all_policies()
    res = {}
    for name, make in pols.items():
        res[name] = {}
        for cname, (k, tr) in conditions.items():
            rows = {ep["name"]: run(make(), ep, k, tr) for ep in eps}
            entry = {"all": totals(list(rows.values())), "episodes": rows}
            for g, names in GROUPS.items():
                sel = [rows[n] for n in names if n in rows]
                if sel:
                    entry[g] = totals(sel)
            res[name][cname] = entry
            print(f"{name:10s} {cname:14s} " + " | ".join(
                f"{g}: {entry[g]['sla_violation_min']:5.1f} min ${entry[g]['worker_usd']:.3f} {int(entry[g]['actions']):3d} act"
                for g in ("daily", "spikes", "all") if g in entry), flush=True)
    return res


def choose(res: dict, cond_nominal="twin_v2_k1.0", cond_stress="twin_v2_k0.8") -> dict:
    ref = res["aws_tt"]
    lim = (ref[cond_nominal]["all"]["sla_violation_min"], ref[cond_stress]["all"]["sla_violation_min"])
    elig = [n for n, r in res.items()
            if r[cond_nominal]["all"]["sla_violation_min"] <= lim[0] and r[cond_stress]["all"]["sla_violation_min"] <= lim[1]]
    best = min(elig, key=lambda n: (res[n][cond_nominal]["all"]["worker_usd"], res[n][cond_nominal]["all"]["actions"]))
    return {"rule": SELECTION_RULE, "aws_tt_limits_min": lim, "eligible": elig, "chosen": best}


def compare() -> None:
    tr = twin_v2()
    eps = rl.episodes("val")
    conds = {"twin_v2_k1.0": (1.0, tr), "twin_v2_k0.8": (0.8, tr), "twin_v1_k1.0": (1.0, None)}
    res = table(eps, conds)
    pick = choose(res)
    print("eligible", pick["eligible"], "chosen", pick["chosen"])
    # extra stress view (not used for the choice): the validation days with injected spikes, 5 fixed seeds
    inj = []
    for sd in range(5):
        r = np.random.default_rng(1000 + sd)
        for ep in eps:
            if ep.get("prev") is not None:
                inj.append({**ep, "name": f"{ep['name']}_inj{sd}", "demand": inject_spikes(ep["demand"], r)})
    res_inj = table(inj, {"twin_v2_k1.0": (1.0, tr), "twin_v2_k0.8": (0.8, tr)})
    (RESULTS / "day6v2_compare_val.json").write_text(json.dumps(
        {"split": "validation", "episodes": [e["name"] for e in eps], "groups": GROUPS, "conditions":
         {k: {"k": v[0], "twin": "v2" if v[1] else "v1"} for k, v in conds.items()},
         "results": res, "selection": pick,
         "injected_spike_view": {"note": "val daily days + 1-3 injected spikes, 5 fixed seeds; NOT used for the choice",
                                 "results": {n: {c: v[c]["all"] for c in v} for n, v in res_inj.items()}}},
        indent=1, default=float))


# ============================ SLA-penalty sweep ============================

SWEEP_X = [1, 2, 5, 10, 25]              # worker-hours per SLA-violation minute
SWEEP_DIR = RESULTS / "day6v2_sweep"
WORKER_USD_H = 0.09229                   # Pricing API cache (instance + IPv4 + EBS), as in the twin


def sla_weight(x: float) -> float:
    """Per-step SLA penalty so that one violation minute (2 steps) costs x worker-hours."""
    return x * R_COST * WORKER_USD_H / 2


def sweep_train(variant: str, x: float, seed: int, steps: int, n_envs: int = 4, curriculum: float = 0.25) -> None:
    """One sweep run (variant 'hybrid' or 'ppo_v2'), same env/hyper-parameters as train2 except the SLA weight."""
    import torch
    from sb3_contrib import MaskablePPO
    from stable_baselines3.common.callbacks import BaseCallback
    from stable_baselines3.common.vec_env import SubprocVecEnv, VecNormalize
    torch.set_num_threads(1)
    hybrid = variant == "hybrid"
    w = sla_weight(x)
    t0 = time.time()

    class Stage(BaseCallback):
        switched = False

        def _on_step(self):
            if not self.switched and self.num_timesteps >= curriculum * steps:
                self.training_env.env_method("set_stage", 1)
                self.switched = True
            return True

    venv = VecNormalize(SubprocVecEnv([make_env2(seed * 100 + i, hybrid, w) for i in range(n_envs)]),
                        norm_obs=True, norm_reward=False, clip_obs=10.0)
    venv.env_method("set_stage", 0)
    m = MaskablePPO("MlpPolicy", venv, n_steps=960, batch_size=960, n_epochs=10, gamma=0.99, gae_lambda=0.95,
                    learning_rate=3e-4, ent_coef=0.01, seed=seed, device="cpu", verbose=0,
                    policy_kwargs={"net_arch": [128, 128]})
    m.learn(total_timesteps=steps, callback=Stage())
    path = MODELS / f"rl_{variant}_p{x:g}_seed{seed}.zip"
    m.save(path)
    Path(str(path).replace(".zip", "_obsnorm.json")).write_text(json.dumps(
        {"mean": venv.obs_rms.mean.tolist(), "var": venv.obs_rms.var.tolist()}))
    venv.close()
    SWEEP_DIR.mkdir(exist_ok=True)
    (SWEEP_DIR / f"train_{variant}_p{x:g}_seed{seed}.json").write_text(json.dumps(
        {"variant": variant, "worker_hours_per_sla_min": x, "sla_step_weight": round(w, 3), "seed": seed,
         "steps": steps, "n_envs": n_envs, "n_steps": 960, "batch": 960, "curriculum_share": curriculum,
         "minutes": round((time.time() - t0) / 60, 1)}, indent=1))
    print(variant, x, seed, "done", round((time.time() - t0) / 60, 1), "min", flush=True)


def penalty_reward(t: dict, x: float) -> float:
    """Reward of an evaluated total under the sweep weights for penalty x."""
    w = sla_weight(x)
    return -(w * t["sla_violation_min"] * 2 + w * t["severity"] + R_COST * t["worker_usd"]
             + R_ACT * t["actions"] + R_POD * t["pod_hours"] * 3600 / STEP)


def sweep_eval() -> None:
    """Validation only. Per (variant, penalty) the seed with the higher summed reward (that penalty's
    weights, k=1.0 + k=0.8) is kept; then the fixed rule (SELECTION_RULE) over every policy."""
    tr = twin_v2()
    eps = rl.episodes("val")
    conds = {"twin_v2_k1.0": (1.0, tr), "twin_v2_k0.8": (0.8, tr)}

    def tot(rows):
        t = totals(rows)
        t["severity"] = round(float(sum(r["severity"] for r in rows)), 4)
        return t

    def evaluate_one(make):
        out = {}
        for c, (k, trv) in conds.items():
            rows = {ep["name"]: run(make(), ep, k, trv) for ep in eps}
            out[c] = {"all": tot(list(rows.values())),
                      **{g: tot([rows[n] for n in names]) for g, names in GROUPS.items()}}
        return out

    res, seeds = {}, {}
    res["rules_v2"] = evaluate_one(lambda: RulesV2Policy(load_rules_v2()))
    res["aws_tt"] = evaluate_one(rl.AWSTargetTracking)
    for variant in ("hybrid", "ppo_v2"):
        for x in SWEEP_X:
            cand = {}
            for sd in (0, 1):
                path = MODELS / f"rl_{variant}_p{x:g}_seed{sd}.zip"
                if path.exists():
                    cand[sd] = evaluate_one(lambda: PPOv2Policy(path, hybrid=(variant == "hybrid")))
            if not cand:
                continue
            score = {sd: sum(penalty_reward(r[c]["all"], x) for c in conds) for sd, r in cand.items()}
            best = max(score, key=score.get)
            name = f"{variant}_p{x:g}"
            res[name] = cand[best]
            seeds[name] = {"val_reward_by_seed": {str(k): round(v, 2) for k, v in score.items()}, "chosen_seed": best,
                           "per_seed": {str(k): {c: v[c]["all"] for c in conds} for k, v in cand.items()}}
            a = cand[best]
            print(f"{name:13s} seed {best}  k1.0 {a['twin_v2_k1.0']['all']['sla_violation_min']:5.1f} min "
                  f"${a['twin_v2_k1.0']['all']['worker_usd']:.3f} | k0.8 {a['twin_v2_k0.8']['all']['sla_violation_min']:5.1f} "
                  f"min | daily {a['twin_v2_k1.0']['daily']['sla_violation_min']} spikes "
                  f"{a['twin_v2_k1.0']['spikes']['sla_violation_min']} | actions {a['twin_v2_k1.0']['all']['actions']:.0f}",
                  flush=True)
    for n in ("rules_v2", "aws_tt"):
        a = res[n]
        print(f"{n:13s}         k1.0 {a['twin_v2_k1.0']['all']['sla_violation_min']:5.1f} min "
              f"${a['twin_v2_k1.0']['all']['worker_usd']:.3f} | k0.8 {a['twin_v2_k0.8']['all']['sla_violation_min']:5.1f} min")
    pick = choose(res)
    print("eligible", pick["eligible"], "-> chosen", pick["chosen"])
    out = {"split": "validation", "episodes": [e["name"] for e in eps], "groups": GROUPS,
           "penalties_worker_hours_per_sla_min": SWEEP_X,
           "sla_step_weight": {str(x): round(sla_weight(x), 3) for x in SWEEP_X},
           "seed_choice": "per (variant, penalty): higher summed val reward under that penalty (k=1.0 + k=0.8)",
           "seeds": seeds, "results": res, "selection": pick}
    (RESULTS / "day6v2_sweep_val.json").write_text(json.dumps(out, indent=1, default=float))
    sweep_plot(res)


def sweep_plot(res: dict) -> None:
    """Cost vs SLA-violation scatter (SVG, no plotting library): 3 panels daily / spikes / stress."""
    panels = [("daily days (k=1.0)", "twin_v2_k1.0", "daily"), ("random-spike days (k=1.0)", "twin_v2_k1.0", "spikes"),
              ("stress: capacity -20 % (all val)", "twin_v2_k0.8", "all")]
    W, H, pad = 330, 300, 48
    color = {"hybrid": "#2a6fdb", "ppo_v2": "#d9534f", "rules_v2": "#2e8b57", "aws_tt": "#555555"}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{3 * W}" height="{H + 40}" font-family="sans-serif" '
             f'font-size="10"><rect width="100%" height="100%" fill="white"/>']
    for i, (title, cond, grp) in enumerate(panels):
        x0 = i * W
        pts = [(n, r[cond][grp]["worker_usd"], r[cond][grp]["sla_violation_min"]) for n, r in res.items()]
        xmax = max(p[1] for p in pts) * 1.15 or 1
        ymax = max(p[2] for p in pts) * 1.15 or 1
        sx = lambda v: x0 + pad + v / xmax * (W - pad - 15)
        sy = lambda v: H - pad + 20 - v / ymax * (H - pad - 25)
        parts.append(f'<text x="{x0 + W / 2}" y="16" text-anchor="middle" font-size="12">{title}</text>')
        parts.append(f'<line x1="{x0 + pad}" y1="{H - pad + 20}" x2="{x0 + W - 15}" y2="{H - pad + 20}" stroke="black"/>')
        parts.append(f'<line x1="{x0 + pad}" y1="{H - pad + 20}" x2="{x0 + pad}" y2="25" stroke="black"/>')
        parts.append(f'<text x="{x0 + W / 2}" y="{H + 5}" text-anchor="middle">worker $ (validation)</text>')
        parts.append(f'<text x="{x0 + 12}" y="{H / 2}" transform="rotate(-90 {x0 + 12} {H / 2})" '
                     f'text-anchor="middle">SLA-violation minutes</text>')
        for v in (0, xmax / 2.3, xmax / 1.15):
            parts.append(f'<text x="{sx(v)}" y="{H - pad + 33}" text-anchor="middle">{v:.2f}</text>')
        for v in (0, ymax / 2.3, ymax / 1.15):
            parts.append(f'<text x="{x0 + pad - 4}" y="{sy(v) + 3}" text-anchor="end">{v:.1f}</text>')
        for n, cx, cy in pts:
            fam = "hybrid" if n.startswith("hybrid") else "ppo_v2" if n.startswith("ppo_v2") else n
            lab = n.split("_p")[-1] if "_p" in n and fam in ("hybrid", "ppo_v2") else n
            parts.append(f'<circle cx="{sx(cx):.1f}" cy="{sy(cy):.1f}" r="4" fill="{color.get(fam, "#999")}"/>')
            parts.append(f'<text x="{sx(cx) + 5:.1f}" y="{sy(cy) - 4:.1f}" fill="{color.get(fam, "#999")}">{lab}</text>')
    parts.append(f'<text x="10" y="{H + 30}">blue = hybrid, red = PPO v2 (label = worker-hours per SLA minute); '
                 f'green = rules v2; grey = AWS-like. Twin v2, validation episodes only.</text></svg>')
    (RESULTS / "day6v2_sweep_val.svg").write_text("\n".join(parts))


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "diagnose"
    if cmd == "sweep_train":
        sweep_train(sys.argv[2], float(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]))
    elif cmd == "sweep_eval":
        sweep_eval()
    elif cmd == "train":
        train2(int(sys.argv[2]) if len(sys.argv) > 2 else 3_000_000,
               tuple(range(int(sys.argv[3]))) if len(sys.argv) > 3 else (0, 1, 2),
               hybrid=len(sys.argv) > 4 and sys.argv[4] == "hybrid")
    else:
        {"diagnose": diagnose, "tune_rules": tune_rules, "smoke": smoke2, "select": select2,
         "compare": compare}[cmd]()
