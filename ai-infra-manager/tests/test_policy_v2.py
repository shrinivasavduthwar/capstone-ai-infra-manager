"""agents/policy_v2.py: the live hybrid_p1 / rules_v2 scaling policies (Day 7).

- the live observation equals the training features (ml/rl2.Features) for the same state: no
  training/serving skew
- rules v2 owns scale-up (forecast-driven ones are flagged proactive), the twin safety override adds
  capacity, PPO may only remove the worker when the mask allows it
- a missing or failing PPO falls back to rules v2 and the reasons say so
"""
from datetime import datetime, timezone

import numpy as np
import pytest

from agents import policy_v2 as pv
from core.config import settings
from core.schemas import AgentReport
from ml import rl, rl2
from tests.test_rl2 import v2  # noqa: F401  (fixture)
from tests.test_twin import fixed  # noqa: F401  (fixture)

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)


# ---------------- training / serving parity ----------------

def live_o(w, policy, f):
    """The live view the policy would build for the twin world's state."""
    from core import cooldown
    s = w.sim
    now_epoch = w.i * rl.STEP

    def cool(a, p):                                   # cooldown only (guardrails are separate flags)
        kind, window, counted = cooldown.rule(a, p, s.spec)
        last = max((s.last.get(x, -1e18) for x in counted), default=-1e18)
        return s.t - last < window
    joining_launch = None
    if s.workers_joining():
        launched = now_epoch - (s.t - s.workers[-1]["since"])
        joining_launch = datetime.fromtimestamp(launched, timezone.utc).isoformat()
    policy.last_down = None if f.last_down < -1e17 else now_epoch - (s.t - f.last_down)
    return {"rps_1m": w.rps_1m(), "rps_5m": w.rps_5m(), "p95": w.p95, "forecast": w.forecast(), "spec": s.spec,
            "workers": len(s.workers), "workers_ready": s.workers_ready(), "workers_joining": s.workers_joining(),
            "pods_by_node": s.pods_by_node(), "joining_launch": joining_launch, "in_cooldown": cool,
            "now": datetime.fromtimestamp(now_epoch, timezone.utc)}


def test_live_features_equal_training_features(v2, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "forecast_day_origin_epoch", 0.0)
    monkeypatch.setattr(settings, "forecast_day_seconds", rl.DAY * rl.STEP)
    monkeypatch.setattr(pv.Nominal, "_m", rl2.nominal_model())
    pol = pv.ScalingPolicyV2("rules_v2")
    env = rl2.InfraEnvV2(rl.episodes("val"), seed=0, randomize=False)
    env.reset()
    for a in [0, 4, 0, 0, 0, 2, 0, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 0, 0]:
        want = env.f(env.w)
        got = pol.features(live_o(env.w, pol, env.f))
        assert len(got) == rl2.Features.n
        assert np.allclose(got, want, atol=1e-9), (a, np.array(got) - np.array(want))
        env.step(a)


# ---------------- decisions with a fake twin / PPO ----------------

class FakePPO:
    def __init__(self, action=1, fail=False):
        self.action, self.fail = action, fail

    def predict(self, x, action_masks=None, deterministic=True):
        if self.fail:
            raise RuntimeError("boom")
        assert action_masks is not None and len(x) == 20
        return self.action, None


def mon(forecast=None):
    return AgentReport(agent="monitoring", status="normal", confidence=1.0, findings={"forecast": forecast})


def inp(rps=50.0, rps5=None, p95=0.1, spec=4, asg=0, ready=0, pbn=(4, 0), forecast=None, cool=None, loadgen=0):
    return {"demand": {"rps_1m": rps, "rps_5m": rps if rps5 is None else rps5, "p95": p95},
            "state": {"replicas_spec": spec, "replicas_available": spec, "asg_desired": asg, "workers_ready": ready},
            "monitoring": mon(forecast), "cluster": {"pods_by_node": list(pbn), "loadgen_workers": loadgen},
            "in_cooldown": cool or (lambda a, p: False)}


@pytest.fixture
def hybrid(monkeypatch):
    monkeypatch.setattr(pv.Nominal, "p95", classmethod(lambda cls, pbn, d: 0.1 if d < 52 * sum(pbn) * 0.8 else 0.5))
    monkeypatch.setattr(pv.Nominal, "capacity", classmethod(lambda cls, pbn: 52.0 * sum(pbn) * 0.8))
    monkeypatch.setattr(pv.ScalingPolicyV2, "_load_ppo", lambda self: None)
    p = pv.ScalingPolicyV2("hybrid_p1")
    p.ppo, p.mean, p.var = FakePPO(1), np.zeros(20), np.ones(20)
    return p


def test_rules_own_scale_up_and_forecast_driven_is_proactive(hybrid):
    fc = {"usable": True, "rps": [200.0] * 40, "val_mae_at_peak": 5.0, "demand_peak_conservative": 195.0}
    out = hybrid.decide(inp(rps=60.0, forecast=fc), NOW)
    assert (out["action"], out["params"], out["kind"]) == ("scale_nodes", {"delta": 1}, "scale_up")
    assert out["proactive"] and out["trigger"] == "forecast" and any("proactive" in r for r in out["reasons"])
    reactive = hybrid.decide(inp(rps=160.0, rps5=160.0), NOW)        # same action from current demand alone
    assert reactive["action"] == "scale_nodes" and not reactive["proactive"]


def test_loadgen_worker_is_not_a_web_worker(hybrid):
    out = hybrid.decide(inp(rps=160.0, asg=1, ready=0, loadgen=1), NOW)    # the only ASG worker runs Locust
    assert out["action"] == "scale_nodes" and out["params"] == {"delta": 1}


def test_twin_safety_override_adds_capacity(hybrid, monkeypatch):
    # rules v2 sees nothing to do (4 pods = full, demand below its node threshold); the twin predicts a
    # breach for the 3 pods that are Ready -> the override adds the worker (pods are already full)
    monkeypatch.setattr(pv.Nominal, "p95", classmethod(lambda cls, pbn, d: 0.5))
    out = hybrid.decide(inp(rps=100.0, spec=4, pbn=(3, 0)), NOW)
    assert out["trigger"] == "twin_safety" and (out["action"], out["params"]) == ("scale_nodes", {"delta": 1})
    assert any(r.startswith("safety override") for r in out["reasons"])
    rules_only = pv.ScalingPolicyV2("rules_v2")                   # rules v2 alone has no override
    assert rules_only.decide(inp(rps=100.0, spec=4, pbn=(3, 0)), NOW)["action"] == "wait"


def test_ppo_removes_the_worker_only_when_allowed(hybrid):
    calm = inp(rps=40.0, spec=8, asg=1, ready=1, pbn=(4, 4))
    out = hybrid.decide(calm, NOW)
    assert (out["action"], out["params"], out["trigger"]) == ("scale_nodes", {"delta": -1}, "ppo")
    busy = inp(rps=180.0, spec=8, asg=1, ready=1, pbn=(4, 4))               # server alone would breach
    out = hybrid.decide(busy, NOW)
    assert out["action"] == "wait" and "server alone would breach" in out["why_not"]
    cooling = inp(rps=40.0, spec=8, asg=1, ready=1, pbn=(4, 4), cool=lambda a, p: a == "scale_nodes")
    assert hybrid.decide(cooling, NOW)["why_not"].startswith("PPO: worker removal not allowed now (cooldown")
    hybrid.ppo = FakePPO(0)
    assert hybrid.decide(calm, NOW)["why_not"].startswith("PPO keeps the worker")


def test_ppo_error_falls_back_to_rules_v2(hybrid):
    hybrid.ppo = FakePPO(fail=True)
    out = hybrid.decide(inp(rps=40.0, spec=8, asg=1, ready=1, pbn=(4, 4)), NOW)
    assert out["action"] == "wait" and "PPO error" in out["why_not"] and out["policy_detail"]["fallback"] == "rules_v2"


def test_missing_model_falls_back_to_rules_v2_and_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(pv.Nominal, "p95", classmethod(lambda cls, pbn, d: 0.1))
    p = pv.ScalingPolicyV2("hybrid_p1", model_path=tmp_path / "missing.zip")
    assert p.ppo is None and p.ppo_error
    calm = inp(rps=20.0, spec=8, asg=1, ready=1, pbn=(4, 4))
    for _ in range(p.rules.p.down_window_min * 2 - 1):                   # rules v2 needs its calm window
        out = p.decide(calm, NOW)
        assert out["action"] == "wait"
    out = p.decide(calm, NOW)
    assert (out["action"], out["params"]) == ("scale_nodes", {"delta": -1})
    assert any("PPO model unavailable" in r and "fallback" in r for r in out["reasons"])


def test_decision_agent_uses_the_policy_and_ignores_cost_scale_down(hybrid, monkeypatch):
    from agents import decision as dec
    monkeypatch.setattr(dec.DecisionAgent, "twin_what_if", lambda self, c, cands, i: ("digital twin: test", None))
    agent = dec.DecisionAgent(policy="rules_v2")
    agent.v2 = hybrid
    agent.policy = "hybrid_p1"
    empty = lambda name: AgentReport(agent=name, status="normal", confidence=1.0, findings={"proposals": [], "vetoes": []})
    cost = AgentReport(agent="cost", status="warning", confidence=1.0,
                       findings={"proposals": [{"action": "scale_pods", "params": {"replicas": 2}, "confidence": 0.9,
                                                "reasons": ["over-provisioned"]}]})
    x = {**inp(rps=60.0, spec=4), "security": empty("security"), "recovery": empty("recovery"), "cost": cost,
         "failure": empty("failure"), "prices": {}}
    d, details = agent.decide(x, NOW)
    assert d.action == "wait" and d.policy == "hybrid_p1" and details["policy"] == "hybrid_p1"
    assert any("owns scale-down" in (c["why_not"] or "") for c in details["considered"] if c["source"] == "cost")
    assert "decide_ms" in details and details["scaling"]["action"] == "wait"
