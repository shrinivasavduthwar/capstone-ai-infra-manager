"""Day 7 live scaling policies (chosen on validation, confirmed on Night 4 - day6.md):

  hybrid_p1  rules v2 + the live forecast own every scale-UP, plus a twin safety override (if the twin
             predicts p95 > SLA for the Ready pods at the planned demand: pods to full, else a worker).
             PPO (MaskablePPO, ml/models/rl_hybrid_p1_seed0.zip) owns scale-DOWN = worker removal, only
             when the mask allows it (no rule acted, a web worker exists and none is joining, not in
             cooldown, and the twin predicts the server alone holds the planned demand below the SLA).
             Missing model / any PPO error -> rules v2 decides scale-down too, and the reasons say so.
  rules_v2   agents/rules_v2.py alone (params ml/models/rules_v2.json), incl. its own slow scale-down.

Exactly the training logic of ml/rl2.py (HybridRules, Features, mask_hybrid, safe_to_remove_worker),
fed from live data instead of the twin world. Pure decision code: no Kubernetes / AWS writes.
"""
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from agents.rules_v2 import RulesV2, RulesV2Params
from core.config import settings

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "ml" / "models"
HYBRID_ACTIONS = ["wait", "nodes-1"]
POLICIES = ("hybrid_p1", "rules_v2")


def load_rules_params() -> RulesV2Params:
    f = MODELS / "rules_v2.json"
    return RulesV2Params(**json.loads(f.read_text())["params"]) if f.exists() else RulesV2Params()


# ---------------- live observation helpers ----------------

def _ready(pod: dict) -> bool:
    st = pod.get("status") or {}
    if (pod.get("metadata") or {}).get("deletionTimestamp") or st.get("phase") != "Running":
        return False
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in st.get("conditions") or [])


def _node_ready(node: dict) -> bool:
    return any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in (node.get("status") or {}).get("conditions") or [])


def cluster_view(observation: dict | None) -> dict:
    """From the failure agent's Kubernetes/ASG observation: Ready web pods per node (server first, then
    the web workers; the load-generator worker is excluded) and the launch time of a web worker that is
    still joining."""
    obs = observation or {}
    nodes = obs.get("nodes") or []
    role = lambda n: ((n.get("metadata") or {}).get("labels") or {})
    server = [n["metadata"]["name"] for n in nodes if role(n).get("capstone/role") == "server"]
    loadgen = {n["metadata"]["name"] for n in nodes if role(n).get("capstone/loadgen") == "true"}
    workers = sorted(n["metadata"]["name"] for n in nodes if role(n).get("capstone/role") == "worker"
                     and n["metadata"]["name"] not in loadgen and _node_ready(n))
    order = server[:1] + workers
    pbn = [0] * max(2, len(order))
    for p in obs.get("pods") or []:
        node = (p.get("spec") or {}).get("nodeName")
        if node in order and _ready(p):
            pbn[order.index(node)] += 1
    known = {n["metadata"]["name"] for n in nodes}
    joining = [i.get("LaunchTime") for i in obs.get("asg_instances") or []
               if i.get("InstanceId") not in known and i.get("LifecycleState") in ("Pending", "InService")]
    return {"pods_by_node": pbn, "loadgen_workers": len(loadgen), "joining_launch": max(joining) if joining else None}


class Nominal:
    """The planning model the policy may use: twin v1 queueing at nominal capacity, regime v1.1."""
    _m = None

    @classmethod
    def model(cls):
        if cls._m is None:
            from ml import twin
            t = twin.load()
            if t is None:
                raise RuntimeError("twin not fitted (python -m ml.twin fit)")
            cls._m = t[0]
        return cls._m

    @classmethod
    def p95(cls, pods_by_node: list[int], demand: float) -> float:
        return float(cls.model().predict([demand], np.array([pods_by_node], float), [1])[0])

    @classmethod
    def capacity(cls, pods_by_node: list[int]) -> float:
        return float(cls.model().capacity_rps(pods_by_node, 1))


# ---------------- the policy ----------------

class ScalingPolicyV2:
    """One scaling candidate per pass for the decision agent (same dict shape as its capacity model)."""

    def __init__(self, name: str = "hybrid_p1", model_path: str | Path | None = None):
        if name not in POLICIES:
            raise ValueError(f"unknown policy {name}")
        self.name = name
        params = load_rules_params()
        if settings.node_forecast_horizon_s is not None:      # candidate c1 (None = c0, rules exactly as validated)
            params.node_fc_horizon_s = float(settings.node_forecast_horizon_s)
        if settings.pods_with_worker is not None:              # candidate c1b (None = c0 / c1)
            params.pods_with_worker = int(settings.pods_with_worker)
        self.rules = RulesV2(params)
        self.window: list[float] = []                       # rps_1m per pass (rules v2 scale-down window)
        self.last_down: float | None = None                  # epoch of the last scale-down we proposed
        self.model_path = Path(model_path or MODELS / "rl_hybrid_p1_seed0.zip")
        self.ppo, self.ppo_error = None, None
        self.twin_override = True       # offline ablation hook only (docs/analysis): never changed by settings / live
        if name == "hybrid_p1":
            self._load_ppo()
            try:
                Nominal.model()              # load the twin now, so the first live pass is not slower
            except Exception:
                pass                         # reported per pass (twin_error) and the override is skipped

    def _load_ppo(self):
        try:
            from sb3_contrib import MaskablePPO
            st = json.loads(Path(str(self.model_path).replace(".zip", "_obsnorm.json")).read_text())
            self.mean, self.var = np.array(st["mean"]), np.array(st["var"])
            self.ppo = MaskablePPO.load(self.model_path, device="cpu")
        except Exception as e:
            self.ppo, self.ppo_error = None, f"{type(e).__name__}: {e}"

    # -- inputs --
    def view(self, inp: dict, now: datetime) -> dict:
        d, s = inp["demand"], inp["state"]
        cv = inp.get("cluster") or {}
        rps = d.get("rps_1m") or 0.0
        workers_ready = s.get("workers_ready") or 0
        loadgen = cv.get("loadgen_workers", 0)
        web_workers = max(0, (s.get("asg_desired") or 0) - loadgen)
        joining = max(0, web_workers - workers_ready)
        fc = ((inp["monitoring"].findings or {}).get("forecast") if inp.get("monitoring") is not None else None)
        if fc and fc.get("usable") and fc.get("trusted") is False:
            # Trust gate (Day 7 fix): proactive scaling only when the forecaster is right NOW. An untrusted
            # forecast is treated exactly like no forecast (rules, PPO features, reasons): reactive only.
            fc = {**fc, "usable": False, "forecast_untrusted": True,
                  "why": f"forecast not trusted now: {fc.get('why_untrusted')}: reactive only"}
        return {"rps_1m": rps, "rps_5m": d.get("rps_5m") or rps, "p95": d.get("p95"), "forecast": fc,
                "spec": s.get("replicas_spec") or 0, "workers": web_workers, "workers_ready": workers_ready,
                "workers_joining": joining, "pods_by_node": list(cv.get("pods_by_node") or [s.get("replicas_available") or 0, 0]),
                "joining_launch": cv.get("joining_launch"),
                "in_cooldown": inp.get("in_cooldown") or (lambda a, p: False), "now": now}

    @staticmethod
    def planned(o: dict) -> tuple[float, float]:
        d1, d5 = o["rps_1m"], o["rps_5m"]
        proj = d1 + max(0.0, (d1 - d5) / 120.0) * 120.0
        fc = o["forecast"] or {}
        f10 = fc.get("demand_peak_conservative") if fc.get("usable") and fc.get("demand_peak_conservative") is not None else d1
        return proj, float(f10)

    def features(self, o: dict) -> list[float]:
        """rl2.Features from live data (20 values)."""
        d1, d5 = o["rps_1m"], o["rps_5m"]
        proj, f10 = self.planned(o)
        fc = o["forecast"] or {}
        pbn = o["pods_by_node"]
        spec = o["spec"]
        if self.rules.p.pods_with_worker is not None:
            # c1b only: PPO was trained with server_max_pods per Ready machine (8 with one worker). Show it that same
            # pod state, so the 2 extra copies (which it never saw) do not change its worker-removal decision
            # (twin, 2026-11-25: unmasked, it kept the worker ~+0.06 h per day longer). c0 / c1 never reach here.
            pbn = [min(n, settings.server_max_pods) for n in pbn]
            spec = min(spec, settings.server_max_pods * (1 + o["workers_ready"]))
        cap = Nominal.capacity(pbn)
        now = o["now"].timestamp()
        pos = ((now - settings.forecast_day_origin_epoch) % settings.forecast_day_seconds) / settings.forecast_day_seconds
        prog = 0.0
        if o["workers_joining"] and o["joining_launch"]:
            launched = datetime.fromisoformat(str(o["joining_launch"]).replace("Z", "+00:00")).timestamp()
            prog = min(2.0, max(0.0, now - launched) / 120.0)
        p95 = o["p95"] if o["p95"] is not None else 0.0
        cool = o["in_cooldown"]
        max_w = self.rules.p.max_workers
        flags = [float((cool("scale_pods", {"replicas": min(10, spec + 1)})) and spec < 10),
                 float((cool("scale_pods", {"replicas": max(1, spec - 1)})) and spec > 1),
                 float(o["workers"] >= max_w or cool("scale_nodes", {"delta": 1})),
                 float(o["workers"] == 0 or cool("scale_nodes", {"delta": -1}))]
        since_down = 1.0 if self.last_down is None else min(1.0, (now - self.last_down) / 600)
        return [d1 / 300, (d1 - d5) / 100, f10 / 300, float(bool(fc.get("usable"))), (cap - max(proj, f10)) / 300,
                cap / 300, spec / 10, sum(pbn) / 10, float(o["workers"]), float(o["workers_joining"]), prog,
                min(p95, 1.2) / 0.6, float(p95 > settings.sla_p95_seconds), math.sin(2 * math.pi * pos),
                math.cos(2 * math.pi * pos), *flags, since_down]

    def full_pods(self, o: dict) -> int:
        return min(settings.max_pods, self.rules.room(1 + o["workers_ready"]))

    # -- decision --
    def _rules_obs(self, o: dict, window: list[float], forecast="keep") -> dict:
        return {"rps_1m": o["rps_1m"], "rps_5m": o["rps_5m"], "p95": o["p95"],
                "forecast": o["forecast"] if forecast == "keep" else None, "spec": o["spec"], "workers": o["workers"],
                "workers_ready": o["workers_ready"], "workers_joining": o["workers_joining"],
                "demand_window": window, "in_cooldown": o["in_cooldown"]}

    def _proactive(self, o: dict, window: list[float], action: str, params: dict) -> bool:
        """A scale-up is forecast-driven when the same rules WITHOUT the forecast would not take it."""
        a2, p2, _ = self.rules.decide(self._rules_obs(o, window, forecast=None))
        return (a2, p2) != (action, params)

    def decide(self, inp: dict, now: datetime | None = None) -> dict:
        t0 = time.perf_counter()
        now = now or datetime.now(timezone.utc)
        o = self.view(inp, now)
        self.window = (self.window + [o["rps_1m"]])[-self.rules.p.down_window_min * 2:]
        proj, f10 = self.planned(o)
        planned = max(proj, f10, o["rps_1m"])
        fc = o["forecast"] or {}
        facts = [f"policy {self.name}: demand {o['rps_1m']:.1f} req/s (5-min {o['rps_5m']:.1f}), projected 120 s "
                 f"{proj:.1f}, forecast peak 10 min (conservative) "
                 + (f"{f10:.1f}" if fc.get("usable") else f"n/a ({fc.get('why') or 'no forecast'})"
                    + ("" if "reactive" in (fc.get('why') or '') else ": reactive only")),
                 f"pods {o['spec']} (Ready per node {o['pods_by_node']}), web workers {o['workers']} "
                 f"(Ready {o['workers_ready']}, joining {o['workers_joining']}), p95 "
                 + ("n/a" if o["p95"] is None else f"{o['p95'] * 1000:.0f} ms")]
        out = {"source": self.name, "scaling": True, "facts": facts, "params": {}, "action": "wait", "kind": "wait",
               "confidence": 0.0, "trigger": None, "proactive": False, "policy_detail": {"planned_rps": round(planned, 1)}}
        rules_only = self.name == "rules_v2" or self.ppo is None
        window = self.window if rules_only else []           # hybrid: rules never remove the worker
        a, prm, why = self.rules.decide(self._rules_obs(o, window))
        if a != "wait" and not (a == "scale_nodes" and prm.get("delta") == -1 and not rules_only):
            up = (a == "scale_nodes" and prm.get("delta") == 1) or (a == "scale_pods" and prm["replicas"] > o["spec"])
            out.update(action=a, params=prm, kind="scale_up" if up else "scale_down", confidence=0.8,
                       trigger="rules_v2", reasons=facts + [f"rules v2: {why}"])
            if up:
                out["proactive"] = self._proactive(o, window, a, prm)
                out["trigger"] = "forecast" if out["proactive"] else ("sla" if "above the SLA" in why else "rules_v2")
                if out["proactive"]:
                    out["reasons"].append("proactive: without the forecast the rules would not scale up now")
        elif self.name == "hybrid_p1":
            # twin safety override (part of the hybrid as trained; rules_v2 stays exactly as validated)
            pred = None
            try:
                pred = Nominal.p95(o["pods_by_node"], planned)
            except Exception as e:
                out["policy_detail"]["twin_error"] = f"{type(e).__name__}: {e}"
            out["policy_detail"]["twin_p95_now_pods"] = None if pred is None else round(pred, 4)
            full = self.full_pods(o)
            if self.twin_override and pred is not None and pred > settings.sla_p95_seconds:
                line = (f"safety override: the twin predicts p95 {pred * 1000:.0f} ms > SLA for the Ready pods "
                        f"{o['pods_by_node']} at the planned {planned:.0f} req/s")
                if o["spec"] < full and not o["in_cooldown"]("scale_pods", {"replicas": full}):
                    out.update(action="scale_pods", params={"replicas": full}, kind="scale_up", confidence=0.85,
                               trigger="twin_safety", reasons=facts + [line, f"pods {o['spec']} -> {full}"])
                elif (o["workers"] < self.rules.p.max_workers and not o["in_cooldown"]("scale_nodes", {"delta": 1})
                      and self._node_override_ok(o, proj)):
                    out.update(action="scale_nodes", params={"delta": 1}, kind="scale_up", confidence=0.85,
                               trigger="twin_safety", reasons=facts + [line, "add a worker"])
            if out["action"] == "wait" and not rules_only:
                res = self._ppo_scale_down(o, planned, facts)
                out["policy_detail"].update(res.pop("policy_detail", {}))
                out.update(res)
        if out["action"] == "wait":
            out["why_not"] = out.get("why_not") or "no change: " + (why if a == "wait" else "see reasons")
            out.setdefault("reasons", facts + [out["why_not"]])
        if self.name == "hybrid_p1" and self.ppo is None:
            out["reasons"].append(f"PPO model unavailable ({self.ppo_error}): rules v2 decided scale-down (fallback)")
            out["policy_detail"]["fallback"] = "rules_v2"
        if out["kind"] == "scale_down":
            self.last_down = now.timestamp()
        if out["action"] == "scale_nodes" and out["params"].get("delta") == 1:
            out["target"] = min(settings.max_pods, self.rules.room(2 + o["workers_ready"]))
        out["policy_detail"]["policy_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out

    def _node_override_ok(self, o: dict, proj: float) -> bool:
        """c0: always (the override's worker branch uses the 10-min planned demand, as validated). c1: the twin must
        ALSO predict p95 > SLA at the demand planned over the node horizon only, so a forecast further ahead than a
        worker needs to start cannot request it early through the override either."""
        h = self.rules.p.node_fc_horizon_s
        if h is None:
            return True
        fc_node, _ = self.rules.node_forecast(o, None)
        planned_node = max(proj, fc_node or 0.0, o["rps_1m"])
        try:
            return Nominal.p95(o["pods_by_node"], planned_node) > settings.sla_p95_seconds
        except Exception:
            return True

    def _ppo_scale_down(self, o: dict, planned: float, facts: list[str]) -> dict:
        """PPO may remove the web worker when the mask allows it (rl2.mask_hybrid with rules_acted False)."""
        cool = o["in_cooldown"]
        try:
            safe = Nominal.p95([settings.server_max_pods, 0], planned) <= settings.sla_p95_seconds
            can = (o["workers"] >= 1 and o["workers_joining"] == 0 and not cool("scale_nodes", {"delta": -1}) and safe)
            if not can:
                return {"why_not": "PPO: worker removal not allowed now ("
                        + ("no web worker" if o["workers"] < 1 else "a worker is joining" if o["workers_joining"]
                           else "cooldown" if cool("scale_nodes", {"delta": -1})
                           else "the twin says the server alone would breach the SLA") + ")",
                        "policy_detail": {"planned_rps": round(planned, 1), "ppo_mask": [True, False]}}
            x = np.clip((np.array(self.features(o)) - self.mean) / np.sqrt(self.var + 1e-8), -10, 10).astype(np.float32)
            mask = np.array([True, True])
            act, _ = self.ppo.predict(x, action_masks=mask, deterministic=True)
            probs = None
            try:
                import torch
                with torch.no_grad():
                    dist = self.ppo.policy.get_distribution(torch.as_tensor(x[None]), action_masks=mask[None])
                    probs = [round(float(v), 4) for v in dist.distribution.probs[0]]
            except Exception:
                pass
            detail = {"planned_rps": round(planned, 1), "ppo_mask": [True, True], "ppo_probs": probs,
                      "ppo_action": HYBRID_ACTIONS[int(act)]}
            ptxt = "" if probs is None else f" (P(remove) {probs[1]:.2f})"
            if HYBRID_ACTIONS[int(act)] == "nodes-1":
                return {"action": "scale_nodes", "params": {"delta": -1}, "kind": "scale_down", "confidence": 0.75,
                        "trigger": "ppo", "policy_detail": detail,
                        "reasons": facts + [f"PPO (hybrid_p1) removes the web worker{ptxt}: the twin predicts the "
                                            f"server alone holds the planned {planned:.0f} req/s below the SLA"]}
            return {"why_not": f"PPO keeps the worker{ptxt}", "policy_detail": detail}
        except Exception as e:
            # PPO error: rules v2 decides scale-down for this pass
            self.ppo_error = f"{type(e).__name__}: {e}"
            a, prm, why = self.rules.decide(self._rules_obs(o, self.window))
            if a == "scale_nodes" and prm.get("delta") == -1:
                return {"action": a, "params": prm, "kind": "scale_down", "confidence": 0.75, "trigger": "rules_v2",
                        "reasons": facts + [f"PPO error ({self.ppo_error}): rules v2 decides scale-down: {why}"],
                        "policy_detail": {"planned_rps": round(planned, 1), "fallback": "rules_v2"}}
            return {"why_not": f"PPO error ({self.ppo_error}); rules v2: {why}",
                    "policy_detail": {"planned_rps": round(planned, 1), "fallback": "rules_v2"}}
