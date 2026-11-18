"""RL agent (Day 6): PPO trained in the digital twin, compared with the rules and three baselines.

Environment (`InfraEnv`, Gymnasium): one step = 30 s (one loop pass), one episode = one compressed
day (60 min = 120 steps) of OFFERED demand. Mechanics, delays, guardrails and cooldowns are the twin's
(`ml.twin.TwinSim`: pod Ready 4.3 s / 7.4 s, node Ready 45 s, pods 1-10, 1 web worker (the 2nd ASG
slot is the load generator, as live), core/cooldown.py windows). Refused actions do nothing.

Demand traces (OFFERED req/s, 15 s -> 30 s means):
  Night 3 trace days 1-7 (train; day 0 is only the seasonal history of day 1), 8-9 (val),
  10-11 (test: never used for training or choices; reported once)
  Night 2 measured request rate (random spikes; served load, so peaks are a lower bound):
  train < 20:00, val 20:00-22:00, test 22:00-04:24 (same splits as Day 5)
  Night 4 trace days 1-11 (day 0 = history): FINAL held-out, run once after Night 4 has finished.
  Day 8 reserved days (2026-11-14..17) are not read anywhere.

Observation (15): demand 1-min, trend (1-min minus 5-min), conservative forecast peak (seasonal naive,
the same as `forecaster=seasonal_naive` live, minus its validation MAE; Night 2: no forecast), forecast
usable, pods, workers ready, workers joining, last p95, time of day (sin, cos), 4 cooldown flags, and
the planned capacity of the Ready pods.
Actions (6): wait, pods -1, pods +1, pods -> target (ceil(max(demand, forecast)/36.4), capped by what the
Ready nodes can run), nodes +1, nodes -1.
Reward per step: -1 per step with p95 > 300 ms (-0.5 more scaled by how far above, up to 2x the SLA)
  - 100 x worker $ (1 worker-hour = $0.0923 -> 9.2) - 0.002 per pod (tie-break: fewer pods)
  - 0.05 per executed scaling action - 0.1 per refused action. (Weights are design choices.)
Domain randomisation: per training episode the per-pod capacity is scaled by U(0.75, 1.05) and demand
by U(0.85, 1.15). Day 6 replay showed the twin is optimistic on fast ramps, so every policy is also
evaluated at capacity x0.8 ("pessimistic twin").

Baselines in the same twin (their own timing, not our cooldowns; same delays and limits):
  rules     agents/decision.py (the real DecisionAgent, use_twin=False) + the cost agent's
            over-provisioned / idle-worker rules, seasonal-naive forecast, our cooldowns
  hpa       Kubernetes HPA formula on CPU vs request, target 70 %, min 2 / max 10 pods, scale-down
            stabilisation 300 s; worker fixed ON (Group A: nodes fixed)
  threshold +1 pod when CPU > 80 % of request, -1 when < 40 %, 60 s between changes; worker fixed ON
  aws_tt    AWS-like target tracking on web-node CPU (target 60 %), scale-out warm-up 300 s, scale-in
            cooldown 300 s; pods follow nodes (4 per Ready node) (Group B: pods tied to nodes)
CPU model (Night 3, v1.1): web CPU per pod = 0.0626 + 0.01256 x its req/s cores (capped at the 500m
limit); node CPU busy = 0.2126 + 0.00646 x the node's req/s (the worker uses the server's fit: no
per-worker CPU in the Night 3 CSV - an assumption).

    python -m ml.rl smoke               # speed + a short sanity run
    python -m ml.rl train [steps] [seeds]
    python -m ml.rl select              # val: choose the seed
    python -m ml.rl eval val|test|night4
"""
import json
import math
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gymnasium as gym
import numpy as np
import pandas as pd

from ml import twin as tw

ROOT = Path(__file__).resolve().parents[1]
RESULTS, MODELS, TRACES = ROOT / "experiments" / "results", ROOT / "ml" / "models", ROOT / "experiments" / "traces"
STEP = 30
DAY = 120
SLA = tw.SLA
W_SLA, W_SEV, W_COST, W_POD, W_ACT, W_REF = 1.0, 0.5, 100.0, 0.002, 0.05, 0.1
CPU_POD = (0.0626, 0.01256)
NODE_CPU = (0.2126, 0.00646)
POD_LIMIT_CORES, POD_REQUEST_CORES = 0.5, 0.2
EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)
ACTIONS = ["wait", "pods-1", "pods+1", "pods->target", "nodes+1", "nodes-1"]
NIGHT3_SPLIT = {"train": range(1, 8), "val": [8, 9], "test": [10, 11]}


# ============================ demand ============================

def _halve(x):
    x = np.asarray(x, float)
    return x[: len(x) // 2 * 2].reshape(-1, 2).mean(axis=1)


def trace_days(name: str) -> np.ndarray:
    d = json.loads((TRACES / f"{name}_trace.json").read_text())
    assert not set(d["days"]) & {"2026-11-14", "2026-11-15", "2026-11-16", "2026-11-17"}, "Day 8 reserved days"
    return _halve(d["target_rps"]).reshape(len(d["days"]), DAY)


def night2(split: str) -> np.ndarray:
    from ml.dataset import SPLITS
    d = pd.read_csv(tw.DATA / "collection_night2.csv")
    t = d.timestamp
    lo = {"train": 0, "val": tw.ts(SPLITS["val"][0]), "test": tw.ts(SPLITS["test"][0])}[split]
    hi = {"train": tw.ts(SPLITS["val"][0]), "val": tw.ts(SPLITS["val"][1]), "test": 1e18}[split]
    return _halve(d.request_rate[(t >= lo) & (t < hi)].fillna(0).values)


def episodes(split: str, night4: bool = False) -> list[dict]:
    """Each episode: demand (per 30 s step), prev (same positions one compressed day earlier, or None)."""
    out = []
    if night4:
        days = trace_days("night4")
        return [{"name": f"night4_day{k}", "demand": days[k], "prev": days[k - 1]} for k in range(1, 12)]
    days = trace_days("night3")
    for k in NIGHT3_SPLIT[split]:
        out.append({"name": f"night3_day{k}", "demand": days[k], "prev": days[k - 1]})
    n2 = night2(split)
    if split == "train":
        out += [{"name": f"night2_train_{i}", "demand": n2[i:i + DAY], "prev": None}
                for i in range(0, len(n2) - DAY, 20)]
    else:
        out.append({"name": f"night2_{split}", "demand": n2, "prev": None})
    return out


def margins() -> list[float]:
    m = json.loads((RESULTS / "night3_forecast_margins.json").read_text())["seasonal_naive"]
    return m


# ============================ environment ============================

class ScaledQueueing(tw.Queueing):
    def __init__(self, base: tw.Queueing, k: float):
        th = base.theta.copy()
        th[0] *= k
        th[1] *= k
        super().__init__(th)
        self.sigma = base.sigma


class World:
    """Twin + demand + the view every policy gets (what the live loop would see)."""

    def __init__(self, ep: dict, k: float = 1.0, dscale: float = 1.0, cooldowns: bool = True, twin=None,
                 transient: dict | None = None, node_s: float | None = None):
        base = twin or tw.load()
        model = ScaledQueueing(base[0], k)
        delays = base[3] if node_s is None else {**base[3], "node_s": node_s}
        self.twin = (model, base[1], base[2], delays)
        self.demand = np.asarray(ep["demand"], float) * dscale
        self.prev = None if ep.get("prev") is None else np.asarray(ep["prev"], float) * dscale
        self.sim = tw.TwinSim(pods_server=3, workers=0, max_workers=1, cooldowns=cooldowns, twin=self.twin,
                              transient=transient)
        self.sim.seed_demand(float(self.demand[0]))
        self.i = 0
        self.hist = deque([self.demand[0]] * 10, maxlen=10)
        self.p95 = float(self.sim.p95_at(self.demand[0]))
        self.m = margins()
        self.viol_steps, self.sev, self.executed, self.refused = 0, 0.0, 0, 0
        self.pod_steps = 0
        self.node_steps = []   # web pods per worker each step (idle detection)
        self.worker_since = {}

    @property
    def done(self) -> bool:
        return self.i >= len(self.demand)

    def rps_1m(self):
        return float(np.mean(list(self.hist)[-2:]))

    def rps_5m(self):
        return float(np.mean(self.hist))

    def forecast(self) -> dict:
        if self.prev is None:
            return {"usable": False, "why": "no seasonal history (random spikes): reactive only"}
        idx = [min(self.i + j, len(self.prev) - 1) for j in range(1, 21)]
        pred = self.prev[idx]
        k = int(np.argmax(pred))
        mae = self.m[min(2 * k + 1, len(self.m) - 1)]
        return {"usable": True, "model": "seasonal_naive", "rps": [round(float(v), 2) for v in np.repeat(pred, 2)],
                "rps_now": round(self.rps_1m(), 2), "rps_peak": round(float(pred[k]), 2), "peak_in_s": (k + 1) * STEP,
                "val_mae_at_peak": mae, "demand_peak_conservative": round(max(0.0, float(pred[k]) - mae), 2)}

    def cpu(self) -> dict:
        pbn = self.sim.pods_by_node()
        ready = sum(pbn)
        d = self.rps_1m()
        per_pod = d / ready if ready else 0.0
        pod = min(POD_LIMIT_CORES, CPU_POD[0] + CPU_POD[1] * per_pod)
        nodes = [min(1.0, NODE_CPU[0] + NODE_CPU[1] * per_pod * n) for n in pbn[: 1 + len(self.sim.workers)]]
        return {"util": pod / POD_REQUEST_CORES if ready else 0.0, "nodes": nodes,
                "web_nodes_avg": float(np.mean([nodes[0]] + [nodes[j + 1] for j in range(self.sim.workers_ready())]))}

    def cooldown_flags(self) -> list[float]:
        s = self.sim
        spec = s.spec
        return [float(not s.allowed("scale_pods", {"replicas": min(10, spec + 1)})[0] and spec < 10),
                float(not s.allowed("scale_pods", {"replicas": max(1, spec - 1)})[0] and spec > 1),
                float(not s.allowed("scale_nodes", {"delta": 1})[0]),
                float(not s.allowed("scale_nodes", {"delta": -1})[0])]

    def act(self, action: str, params: dict | None = None) -> str:
        if action == "wait":
            return "wait"
        st = self.sim.apply(action, params or {})
        if st == "success":
            self.executed += 1
        else:
            self.refused += 1
        return st

    def advance(self) -> dict:
        d = float(self.demand[self.i])
        cost0 = self.sim.cost_usd
        r = self.sim.step(d, STEP)
        self.i += 1
        self.hist.append(d)
        self.p95 = r["p95"]
        over = max(0.0, min(1.0, (r["p95"] - SLA) / SLA)) if r["violation"] else 0.0
        self.viol_steps += int(r["violation"])
        self.sev += over
        self.pod_steps += self.sim.spec
        pbn = self.sim.pods_by_node(ready_only=False)
        self.node_steps.append(pbn)
        return {**r, "over": over, "cost_step": self.sim.cost_usd - cost0}

    def summary(self) -> dict:
        n = max(1, self.i)
        return {"steps": self.i, "sla_violation_min": round(self.viol_steps * STEP / 60, 1),
                "sla_violation_pct": round(100 * self.viol_steps / n, 2), "worker_usd": round(self.sim.cost_usd, 4),
                "worker_hours": round(self.sim.cost_usd / self.sim.usd_h, 3) if self.sim.usd_h else None,
                "actions": self.executed, "refused": self.refused, "pod_hours": round(self.pod_steps * STEP / 3600, 2)}


class InfraEnv(gym.Env):
    metadata = {"render_modes": []}

    def __init__(self, eps: list[dict], randomize: bool = True, k: float = 1.0, seed: int = 0):
        super().__init__()
        self.eps, self.randomize, self.k0 = eps, randomize, k
        self.rng = np.random.default_rng(seed)
        self.observation_space = gym.spaces.Box(-5, 5, (15,), np.float32)
        self.action_space = gym.spaces.Discrete(len(ACTIONS))
        self.base = tw.load()
        self.ep_i = 0
        self.w = None

    def obs(self) -> np.ndarray:
        w = self.w
        s = w.sim
        fc = w.forecast()
        d1, d5 = w.rps_1m(), w.rps_5m()
        f = fc["demand_peak_conservative"] if fc["usable"] else d1
        pos = (w.i % DAY) / DAY
        cap = s.capacity_rps() or 0.0
        return np.array([d1 / 300, (d1 - d5) / 100, f / 300, float(fc["usable"]), s.spec / 10,
                         s.workers_ready(), s.workers_joining(), min(w.p95, 1.0) / 0.6,
                         math.sin(2 * math.pi * pos), math.cos(2 * math.pi * pos), *w.cooldown_flags(),
                         min(cap, 600) / 300], np.float32)

    def reset(self, seed=None, options=None):
        if seed is not None:
            self.rng = np.random.default_rng(seed)
        if self.randomize:
            ep = self.eps[self.rng.integers(len(self.eps))]
            k, ds = self.rng.uniform(0.75, 1.05), self.rng.uniform(0.85, 1.15)
        else:
            ep = self.eps[self.ep_i % len(self.eps)]
            self.ep_i += 1
            k, ds = self.k0, 1.0
        self.w = World(ep, k, ds, cooldowns=True, twin=self.base)
        return self.obs(), {}

    def target(self) -> int:
        w = self.w
        fc = w.forecast()
        dem = max(w.rps_1m(), fc["demand_peak_conservative"] if fc["usable"] else 0.0)
        from agents.cost import needed_pods
        cap = tw.NODE_MAX_PODS * (1 + w.sim.workers_ready())
        return int(min(10, max(1, min(needed_pods(dem), cap))))

    def step(self, a):
        w = self.w
        name = ACTIONS[int(a)]
        spec = w.sim.spec
        if name == "pods-1":
            st = w.act("scale_pods", {"replicas": spec - 1})
        elif name == "pods+1":
            st = w.act("scale_pods", {"replicas": spec + 1})
        elif name == "pods->target":
            t = self.target()
            st = w.act("scale_pods", {"replicas": t}) if t != spec else "noop"
            if st == "noop":
                w.refused += 1
        elif name == "nodes+1":
            st = w.act("scale_nodes", {"delta": 1})
        elif name == "nodes-1":
            st = w.act("scale_nodes", {"delta": -1})
        else:
            st = "wait"
        r = w.advance()
        reward = (-W_SLA * float(r["violation"]) - W_SEV * r["over"] - W_COST * r["cost_step"]
                  - W_POD * w.sim.spec - (W_ACT if st == "success" else 0.0)
                  - (W_REF if st.startswith("rejected") or st == "noop" else 0.0))
        return self.obs(), reward, w.done, False, {"status": st}


# ============================ baselines ============================

class RulesPolicy:
    name = "rules"

    def __init__(self):
        from agents.decision import DecisionAgent
        from core.config import settings
        self.agent = DecisionAgent(policy="rules", mode="autonomous", use_twin=False)
        self.s = settings
        f = ROOT / ".cache" / "prices.json"
        self.prices = json.loads(f.read_text()) if f.exists() else {}
        self.win = deque(maxlen=20)          # 10 min of passes: (rps_1m, p95, pods per worker)
        self.cooldowns = True

    def __call__(self, w: World):
        from core.schemas import AgentReport
        s = w.sim
        rps, p95 = w.rps_1m(), w.p95
        self.win.append((rps, p95, s.pods_by_node(ready_only=False)[1:1 + len(s.workers)]))
        now = EPOCH + timedelta(seconds=s.t)
        cost = []
        full = len(self.win) == self.win.maxlen
        if full:
            from agents.cost import needed_pods
            peak, pmax = max(x[0] for x in self.win), max(x[1] for x in self.win)
            need = needed_pods(peak)
            target = max(need, self.s.cost_min_pods, self.s.min_pods)
            if s.spec - target >= 2 and pmax < self.s.th_p95_latency[0]:
                cost.append({"action": "scale_pods", "params": {"replicas": target}, "confidence": 0.7,
                             "reasons": ["over-provisioned (twin)"], "kind": "over_provisioned"})
            for j, wk in enumerate(s.workers):
                if s.t - wk["since"] >= self.s.idle_window_minutes * 60 and \
                        all(len(x[2]) > j and x[2][j] == 0 for x in self.win):
                    cost.append({"action": "scale_nodes", "params": {"delta": -1, "instance_id": f"w{j}"},
                                 "confidence": 0.8, "reasons": ["idle worker (twin)"], "kind": "idle_worker"})
        rep = lambda a, f: AgentReport(agent=a, status="normal", confidence=1.0, findings=f)
        inp = {"monitoring": rep("monitoring", {"proposals": [], "forecast": w.forecast()}),
               "failure": rep("failure", {"proposals": []}), "recovery": rep("recovery", {"proposals": []}),
               "cost": rep("cost", {"proposals": cost}), "security": rep("security", {"proposals": [], "vetoes": []}),
               "demand": {"rps_1m": rps, "rps_5m": w.rps_5m(), "p95": p95, "error_rate_5xx": 0.0,
                          "cpu_util": w.cpu()["util"]},
               "state": {"replicas_spec": s.spec, "replicas_available": sum(s.pods_by_node()),
                         "asg_desired": len(s.workers) + 1,     # + the load-generator worker, as live
                         "workers_ready": s.workers_ready(), "workers_joining": s.workers_joining(),
                         "web_node_selector": None},
               "prices": self.prices}
        d, details = self.agent.decide(inp, now)
        if d.action in ("scale_pods", "scale_nodes"):
            st = w.act(d.action, d.params)
            if st == "success":
                self.agent.note_executed(details["chosen_key"], now)


class HPAPolicy:
    name = "hpa"
    cooldowns = False

    def __init__(self, target=0.70, lo=2, hi=10):
        self.target, self.lo, self.hi = target, lo, hi
        self.recs = deque(maxlen=10)     # 300 s scale-down stabilisation window

    def __call__(self, w: World):
        s = w.sim
        if not s.workers:
            w.act("scale_nodes", {"delta": 1})        # nodes fixed: one web worker always on
        ready = max(1, sum(s.pods_by_node()))
        util = w.cpu()["util"]
        desired = ready if abs(util / self.target - 1) <= 0.1 else math.ceil(ready * util / self.target)
        desired = max(self.lo, min(self.hi, desired))
        self.recs.append(desired)
        if desired > s.spec:
            w.act("scale_pods", {"replicas": desired})
        else:
            stab = max(self.recs)
            if stab < s.spec:
                w.act("scale_pods", {"replicas": stab})


class ThresholdPolicy:
    name = "threshold"
    cooldowns = False

    def __init__(self, up=0.80, down=0.40, gap_s=60, lo=2, hi=10):
        self.up, self.down, self.gap, self.lo, self.hi = up, down, gap_s, lo, hi
        self.last = -1e9

    def __call__(self, w: World):
        s = w.sim
        if not s.workers:
            w.act("scale_nodes", {"delta": 1})
        if s.t - self.last < self.gap:
            return
        util = w.cpu()["util"]
        if util > self.up and s.spec < self.hi:
            if w.act("scale_pods", {"replicas": s.spec + 1}) == "success":
                self.last = s.t
        elif util < self.down and s.spec > self.lo:
            if w.act("scale_pods", {"replicas": s.spec - 1}) == "success":
                self.last = s.t


class AWSTargetTracking:
    name = "aws_tt"
    cooldowns = False

    def __init__(self, target=0.60, warmup_s=300, scale_in_s=300):
        self.target, self.warmup, self.scale_in = target, warmup_s, scale_in_s
        self.last_out, self.last_in = -1e9, -1e9

    def __call__(self, w: World):
        s = w.sim
        want_pods = tw.NODE_MAX_PODS * (1 + s.workers_ready())
        if s.spec != want_pods:
            w.act("scale_pods", {"replicas": want_pods})
        cpu = w.cpu()["web_nodes_avg"]
        nodes = 1 + len(s.workers)
        desired = math.ceil(nodes * cpu / self.target)
        if desired > nodes and s.t - self.last_out >= self.warmup and len(s.workers) < s.max_workers:
            if w.act("scale_nodes", {"delta": 1}) == "success":
                self.last_out = s.t
        elif desired < nodes and s.workers and s.t - max(self.last_in, self.last_out) >= self.scale_in:
            w.act("scale_pods", {"replicas": tw.NODE_MAX_PODS * len(s.workers)})
            if w.act("scale_nodes", {"delta": -1}) == "success":
                self.last_in = s.t


class PPOPolicy:
    def __init__(self, path):
        from stable_baselines3 import PPO
        self.m = PPO.load(path, device="cpu")
        self.name = "rl_ppo"
        self.cooldowns = True
        self.env = None

    def __call__(self, w: World):
        self.env.w = w
        a, _ = self.m.predict(self.env.obs(), deterministic=True)
        self.env.step_action_only(int(a))


def _ppo_act(env: InfraEnv, a: int):
    """Apply an RL action to env.w without advancing time (used by run_policy)."""
    w = env.w
    spec = w.sim.spec
    name = ACTIONS[a]
    if name == "pods-1":
        w.act("scale_pods", {"replicas": spec - 1})
    elif name == "pods+1":
        w.act("scale_pods", {"replicas": spec + 1})
    elif name == "pods->target":
        t = env.target()
        if t != spec:
            w.act("scale_pods", {"replicas": t})
        else:
            w.refused += 1
    elif name == "nodes+1":
        w.act("scale_nodes", {"delta": 1})
    elif name == "nodes-1":
        w.act("scale_nodes", {"delta": -1})


InfraEnv.step_action_only = _ppo_act


def run_policy(policy, ep: dict, k: float = 1.0) -> dict:
    w = World(ep, k, 1.0, cooldowns=getattr(policy, "cooldowns", True))
    if isinstance(policy, PPOPolicy):
        policy.env = InfraEnv([ep], randomize=False)
    reward = 0.0
    while not w.done:
        st0 = (w.executed, w.refused)
        policy(w)
        r = w.advance()
        reward += (-W_SLA * float(r["violation"]) - W_SEV * r["over"] - W_COST * r["cost_step"]
                   - W_POD * w.sim.spec - W_ACT * (w.executed - st0[0]) - W_REF * (w.refused - st0[1]))
    return {**w.summary(), "reward": round(reward, 2)}


def policies(include_rl=True):
    out = [RulesPolicy, HPAPolicy, ThresholdPolicy, AWSTargetTracking]
    sel = MODELS / "rl_ppo.zip"
    if include_rl and sel.exists():
        out.append(lambda: PPOPolicy(sel))
    return out


def evaluate(split: str, ks=(1.0, 0.8), extra=None) -> dict:
    eps = episodes(split, night4=(split == "night4"))
    res = {}
    for make in policies() + (extra or []):
        p = make()
        for k in ks:
            rows = {ep["name"]: run_policy(make() if not isinstance(p, PPOPolicy) else p, ep, k) for ep in eps}
            tot = {key: round(sum(r[key] for r in rows.values()), 3) for key in
                   ("sla_violation_min", "worker_usd", "actions", "refused", "pod_hours", "reward")}
            tot["steps"] = sum(r["steps"] for r in rows.values())
            res[f"{p.name}@k={k}"] = {"total": tot, "episodes": rows}
            print(f"{split:6s} {p.name:10s} k={k}: {tot}")
    return res


# ============================ training ============================

def make_env(seed):
    def f():
        return InfraEnv(episodes("train"), randomize=True, seed=seed)
    return f


def train(steps: int = 1_000_000, seeds=(0, 1, 2)) -> None:
    from stable_baselines3 import PPO
    from stable_baselines3.common.vec_env import SubprocVecEnv
    import torch
    torch.set_num_threads(1)
    MODELS.mkdir(exist_ok=True)
    log = {}
    for seed in seeds:
        t0 = time.time()
        venv = SubprocVecEnv([make_env(seed * 100 + i) for i in range(8)])
        m = PPO("MlpPolicy", venv, n_steps=480, batch_size=480, n_epochs=10, gamma=0.99, gae_lambda=0.95,
                learning_rate=3e-4, ent_coef=0.01, seed=seed, device="cpu", verbose=0,
                policy_kwargs={"net_arch": [64, 64]})
        m.learn(total_timesteps=steps)
        m.save(MODELS / f"rl_ppo_seed{seed}.zip")
        venv.close()
        log[seed] = {"steps": steps, "minutes": round((time.time() - t0) / 60, 1)}
        print("seed", seed, log[seed], flush=True)
    (RESULTS / "day6_rl_train.json").write_text(json.dumps(
        {"steps_per_seed": steps, "seeds": log, "hyper": {"n_envs": 8, "n_steps": 480, "batch": 480, "epochs": 10,
                                                         "gamma": 0.99, "lr": 3e-4, "ent_coef": 0.01, "net": [64, 64]},
         "reward": {"sla": W_SLA, "severity": W_SEV, "cost_per_usd": W_COST, "pod": W_POD, "action": W_ACT,
                    "refused": W_REF}}, indent=1))


def select() -> None:
    """Choose the seed on validation (mean reward at k=1.0 and k=0.8), copy it to rl_ppo.zip."""
    import shutil
    out = {}
    seeds = json.loads((RESULTS / "day6_rl_train.json").read_text())["seeds"]
    for f in [MODELS / f"rl_ppo_seed{s}.zip" for s in seeds]:
        p = PPOPolicy(f)
        tot = 0.0
        for k in (1.0, 0.8):
            for ep in episodes("val"):
                tot += run_policy(p, ep, k)["reward"]
        out[f.stem] = round(tot, 2)
        print(f.stem, out[f.stem])
    best = max(out, key=out.get)
    shutil.copy(MODELS / f"{best}.zip", MODELS / "rl_ppo.zip")
    (RESULTS / "day6_rl_select.json").write_text(json.dumps({"val_reward_by_seed": out, "chosen": best,
                                                             "rule": "highest summed val reward at k=1.0 and 0.8"},
                                                            indent=1))
    print("chosen", best)


def smoke() -> None:
    env = InfraEnv(episodes("train"), randomize=True, seed=0)
    env.reset()
    t0 = time.time()
    n = 0
    for _ in range(3000):
        _, _, done, _, _ = env.step(env.action_space.sample())
        n += 1
        if done:
            env.reset()
    print(f"random policy: {n / (time.time() - t0):.0f} env steps/s")
    for make in policies(include_rl=False):
        t0 = time.time()
        r = run_policy(make(), episodes("val")[0])
        print(make().name, r, f"{time.time() - t0:.1f}s")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "smoke"
    if cmd == "train":
        train(int(sys.argv[2]) if len(sys.argv) > 2 else 1_000_000,
              tuple(range(int(sys.argv[3]))) if len(sys.argv) > 3 else (0, 1, 2))
    elif cmd == "select":
        select()
    elif cmd == "eval":
        split = sys.argv[2]
        res = evaluate(split)
        (RESULTS / f"day6_rl_eval_{split}.json").write_text(json.dumps(res, indent=1))
    else:
        smoke()
