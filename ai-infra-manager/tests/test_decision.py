"""Decision agent rules (policy "rules"). Inputs are small AgentReports; numbers follow the
measured capacity (52 req/s per pod, 36.4 planned at 70%, server saturates at 4 pods)."""

from datetime import datetime, timedelta, timezone

import pytest

from agents import decision as dec
from core.schemas import AgentReport
from tests.test_cost import imported_modules

T0 = datetime(2026, 11, 15, 20, 0, tzinfo=timezone.utc)
PRICES = {"ec2_hourly": {"c7i-flex.large": 0.08479, "m7i-flex.large": 0.10075},
          "public_ipv4_hourly": 0.005, "gp3_gb_month": 0.0912}


def report(agent, proposals=(), vetoes=()):
    return AgentReport(agent=agent, status="normal", confidence=1.0,
                       findings={"proposals": list(proposals), "vetoes": list(vetoes)})


def inputs(rps=35.0, rps5=35.0, p95=0.12, spec=3, workers=0, pinned=False, asg=0, cpu=1.0,
           security=(), vetoes=(), recovery=(), cost=()):
    return {"monitoring": report("monitoring"), "failure": report("failure"),
            "recovery": report("recovery", recovery), "cost": report("cost", cost),
            "security": report("security", security, vetoes),
            "demand": {"rps_1m": rps, "rps_5m": rps5, "p95": p95, "error_rate_5xx": 0.0, "cpu_util": cpu},
            "state": {"replicas_spec": spec, "replicas_available": spec, "asg_desired": asg,
                      "workers_ready": workers, "web_node_selector": {"capstone/role": "server"} if pinned else None},
            "prices": PRICES}


def decide(inp, agent=None, now=T0):
    agent = agent or dec.DecisionAgent(mode="recommend")
    return agent.decide(inp, now)


def text(d):
    return " | ".join(d.reasons)


def test_normal_load_waits_with_numbers():
    d, details = decide(inputs(rps=35.0, spec=3))
    assert d.action == "wait" and d.policy == "rules" and d.mode == "recommend"
    t = text(d)
    assert "demand 35.0 req/s" in t and "needs 1" in t and "p95 120 ms" in t
    assert "forecast: no data" in t and "digital twin: not available until Day 6" in t


# ---------- forecast (Day 5) and anomaly evidence ----------

def with_ml(inp, forecast=None, anomaly=None):
    inp["monitoring"] = AgentReport(agent="monitoring", status="normal", confidence=1.0,
                                    findings={"proposals": [], "forecast": forecast, "anomaly_score": anomaly})
    return inp


FC = {"usable": True, "rps_now": 100.0, "rps_peak": 180.0, "peak_in_s": 420, "val_mae_at_peak": 40.0,
      "demand_peak_conservative": 140.0}


def test_usable_forecast_scales_proactively():
    # 100 req/s now needs 3 pods; the conservative forecast (180 - 40 = 140) needs ceil(140 / 36.4) = 4
    agent = dec.DecisionAgent()
    inp = with_ml(inputs(rps=100.0, rps5=95.0, p95=0.15, spec=3), FC)
    first, _ = decide(inp, agent, T0)
    assert first.action == "wait" and "hysteresis" in text(first)       # same 2-pass rule as any scale-up
    d, _ = decide(inp, agent, T0 + timedelta(seconds=30))
    assert d.action == "scale_pods" and d.params == {"replicas": 4}
    assert "proactive" in text(d) and "the forecast demand needs 4" in text(d)


@pytest.mark.parametrize("fc", [{**FC, "usable": False, "why": "data not fresh"},
                                {**FC, "demand_peak_conservative": 90.0}])
def test_unusable_or_lower_forecast_is_not_used(fc):
    d, _ = decide(with_ml(inputs(rps=100.0, rps5=95.0, p95=0.15, spec=3), fc))
    assert d.action == "wait" and "proactive" not in text(d)


def test_forecast_blocks_a_scale_down_that_would_be_too_small():
    d, details = decide(with_ml(inputs(rps=30.0, rps5=32.0, p95=0.1, spec=5, cost=[DOWN]),
                                {**FC, "demand_peak_conservative": 110.0}))
    assert d.action == "wait"
    assert any("forecast peak" in (c["why_not"] or "") for c in details["considered"] if c["source"] == "cost")


def test_anomaly_is_evidence_only():
    a = {"score": 0.71, "threshold": 0.55, "anomalous": True, "unusual_features": {"mem_per_pod": 0.93}}
    d, _ = decide(with_ml(inputs(rps=35.0, spec=3), None, a))
    assert d.action == "wait" and "ANOMALOUS" in text(d) and "evidence only" in text(d)


def test_cpu_label_alone_does_not_scale():
    d, _ = decide(inputs(rps=30.0, p95=0.10, spec=2, cpu=2.6))
    assert d.action == "wait" and "info only" in text(d)


def test_high_latency_with_low_demand_is_not_capacity():
    d, details = decide(inputs(rps=10.0, p95=0.45, spec=4))
    assert d.action == "wait"
    assert "not a capacity problem" in text(d)


def test_scale_up_needs_two_passes_unless_sla_broken():
    agent = dec.DecisionAgent()
    inp = inputs(rps=140.0, rps5=120.0, p95=0.26, spec=3)           # needs ceil(140 / 36.4) = 4
    first, _ = decide(inp, agent, T0)
    assert first.action == "wait" and "hysteresis" in text(first)
    second, _ = decide(inp, agent, T0 + timedelta(seconds=30))
    assert second.action == "scale_pods" and second.params == {"replicas": 4}
    assert "cost +0 $/h" in text(second)


def test_sla_breach_scales_at_once():
    d, _ = decide(inputs(rps=140.0, p95=0.45, spec=3))
    assert d.action == "scale_pods" and d.params == {"replicas": 4}


def test_beyond_server_saturation_adds_a_node_with_its_price():
    d, _ = decide(inputs(rps=300.0, p95=0.9, spec=4, workers=0, asg=0))      # needs 9 > 4 on the server
    assert d.action == "scale_nodes" and d.params == {"delta": 1}
    t = text(d)
    assert "saturates at 4 pods" in t
    expected = round(0.08479 + 0.005 + 20 * 0.0912 / 730, 5)
    assert f"cost +{expected} $/h" in t


def test_waits_while_a_requested_worker_joins():
    inp = inputs(rps=300.0, p95=0.9, spec=4, workers=0, asg=1)
    inp["state"]["workers_joining"] = 1
    d, _ = decide(inp)
    assert d.action == "wait" and "not Ready in k3s yet" in text(d)


def test_while_a_worker_joins_the_server_is_filled_first():
    inp = inputs(rps=300.0, p95=0.9, spec=2, workers=0, asg=1)
    inp["state"]["workers_joining"] = 1
    d, _ = decide(inp)
    assert d.action == "scale_pods" and d.params == {"replicas": 4} and "not Ready in k3s yet" in text(d)


def test_node_is_requested_before_filling_the_server():
    d, _ = decide(inputs(rps=300.0, p95=0.9, spec=2, workers=0, asg=0))   # needs 9 > 4, no worker yet
    assert d.action == "scale_nodes" and d.params == {"delta": 1}


def test_jump_straight_to_the_target_when_the_worker_is_ready():
    d, _ = decide(inputs(rps=250.0, p95=0.5, spec=2, workers=1, asg=1))    # needs 7 <= 8
    assert d.action == "scale_pods" and d.params == {"replicas": 7} and "straight to the target" in text(d)


def test_loadgen_worker_is_not_web_capacity():
    # the loop passes only web-usable workers: Locust's worker (asg 1, web workers 0) adds no pods
    d, _ = decide(inputs(rps=300.0, p95=0.9, spec=4, workers=0, asg=1))
    assert d.action == "scale_nodes" and d.params == {"delta": 1}


def test_node_reason_states_the_real_target():
    # live 2026-11-17 15:57:54: 130 req/s (needs 4), p95 364 ms at 4 pods -> target 5 -> scale_nodes
    d, _ = decide(inputs(rps=130.3, rps5=91.8, p95=0.364, spec=4, workers=0, asg=1))
    assert d.action == "scale_nodes"
    assert "needs 5 pods (demand alone needs 4; +1 because p95" in text(d)


def test_with_a_worker_pods_fill_the_new_capacity():
    d, _ = decide(inputs(rps=250.0, p95=0.5, spec=4, workers=1, asg=1))     # capacity 4 + 4 = 8 pods
    assert d.action == "scale_pods" and d.params == {"replicas": 7}           # ceil(250 / 36.4)


def test_pinned_web_fills_the_server_then_waits():
    d, _ = decide(inputs(rps=300.0, p95=0.9, spec=3, pinned=True, workers=1, asg=1))
    assert d.action == "scale_pods" and d.params == {"replicas": 4} and "pinned" in text(d)
    d, _ = decide(inputs(rps=300.0, p95=0.9, spec=4, pinned=True, workers=1, asg=1))
    assert d.action == "wait" and "lift the pin" in text(d)


def test_at_guardrail_maximum_waits():
    d, _ = decide(inputs(rps=500.0, p95=0.9, spec=10, workers=2, asg=2))
    assert d.action == "wait" and "guardrail maximum" in text(d)


# ---------- priorities ----------

BLOCK = {"action": "block_ip", "params": {"ip": "198.51.100.77", "ttl_minutes": 30}, "confidence": 0.9,
         "reasons": ["brute-force from 198.51.100.77: 300 failed logins"]}
ROLLBACK = {"action": "rollback", "params": {}, "confidence": 0.9, "reasons": ["crash loop after image change"]}


def test_block_ip_beats_scaling():
    d, _ = decide(inputs(rps=140.0, p95=0.45, spec=3, security=[BLOCK]))
    assert d.action == "block_ip" and d.params["ip"] == "198.51.100.77"


def test_recovery_rollback_beats_scaling():
    d, details = decide(inputs(rps=140.0, p95=0.45, spec=3, recovery=[ROLLBACK]))
    assert d.action == "rollback" and details["chosen_source"] == "recovery"


RESTART = {"action": "restart_pod", "params": {"pod": "web-56989f56cf-5knjn"}, "confidence": 0.8,
           "reasons": ["evicted"], "for_failures": ["evicted_disk_full:web-56989f56cf-5knjn"]}


def test_executed_action_is_not_proposed_again_for_the_same_finding():
    # live 2026-11-17 d: restart_pod of the evicted pod was proposed again 30 s later
    agent = dec.DecisionAgent()
    first, details = decide(inputs(recovery=[RESTART]), agent, T0)
    assert first.action == "restart_pod"
    agent.note_executed(details["chosen_key"], T0)
    again, details = decide(inputs(recovery=[RESTART]), agent, T0 + timedelta(seconds=30))
    assert again.action == "wait"
    assert any("already executed" in (c["why_not"] or "") for c in details["considered"] if c["source"] == "recovery")
    later, _ = decide(inputs(recovery=[RESTART]), agent, T0 + timedelta(seconds=125))   # recovery window 120 s
    assert later.action == "restart_pod"


def test_a_new_finding_is_not_blocked_by_an_earlier_one():
    agent = dec.DecisionAgent()
    _, details = decide(inputs(recovery=[RESTART]), agent, T0)
    agent.note_executed(details["chosen_key"], T0)
    other = {**RESTART, "params": {"pod": "web-x-1"}, "for_failures": ["crash_loop:web-x-1"]}
    d, _ = decide(inputs(recovery=[other]), agent, T0 + timedelta(seconds=30))
    assert d.action == "restart_pod" and d.params == {"pod": "web-x-1"}


def test_recommendations_do_not_suppress_repeats():
    agent = dec.DecisionAgent(mode="recommend")
    decide(inputs(recovery=[RESTART]), agent, T0)                       # never note_executed
    d, _ = decide(inputs(recovery=[RESTART]), agent, T0 + timedelta(seconds=30))
    assert d.action == "restart_pod"


def test_block_ip_not_reproposed_while_the_block_lasts():
    agent = dec.DecisionAgent()
    _, details = decide(inputs(security=[BLOCK]), agent, T0)
    agent.note_executed(details["chosen_key"], T0)
    d, _ = decide(inputs(security=[BLOCK]), agent, T0 + timedelta(minutes=10))
    assert d.action == "wait"
    d, _ = decide(inputs(security=[BLOCK]), agent, T0 + timedelta(minutes=31))     # ttl 30 min
    assert d.action == "block_ip"


def test_recovery_wait_and_low_confidence_are_ignored():
    weak = {"action": "restart_pod", "params": {}, "confidence": 0.3, "reasons": ["maybe"]}
    d, _ = decide(inputs(recovery=[weak, {"action": "wait", "params": {}, "confidence": 0.8, "reasons": []}]))
    assert d.action == "wait"


# ---------- scale down (cost proposals) ----------

DOWN = {"action": "scale_pods", "params": {"replicas": 2}, "confidence": 0.7, "reasons": ["over-provisioned"]}
IDLE = {"action": "scale_nodes", "params": {"delta": -1, "instance_id": "i-1"}, "confidence": 0.8,
        "reasons": ["idle worker"]}


def test_cost_scale_down_accepted_when_calm():
    d, _ = decide(inputs(rps=30.0, rps5=32.0, p95=0.1, spec=5, cost=[DOWN]))
    assert d.action == "scale_pods" and d.params == {"replicas": 2}
    assert "removed pods stop" in text(d)


def test_idle_worker_removal_shows_saving():
    d, _ = decide(inputs(rps=30.0, rps5=32.0, p95=0.1, spec=3, workers=1, asg=1, cost=[IDLE]))
    assert d.action == "scale_nodes" and d.params["instance_id"] == "i-1"
    assert "cost change -0.08479 $/h" in text(d)


@pytest.mark.parametrize("kw, why", [({"rps": 40.0, "rps5": 30.0}, "rising"),
                                     ({"p95": 0.26}, "warning level")])
def test_scale_down_blocked(kw, why):
    base = dict(rps=30.0, rps5=32.0, p95=0.1, spec=5, cost=[DOWN])
    d, details = decide(inputs(**{**base, **kw}))
    assert d.action == "wait"
    assert any(why in (c["why_not"] or "") for c in details["considered"] if c["source"] == "cost")


def test_no_scale_down_soon_after_scale_up():
    agent = dec.DecisionAgent()
    up, _ = decide(inputs(rps=140.0, p95=0.45, spec=3), agent, T0)
    assert up.action == "scale_pods"
    later, details = decide(inputs(rps=30.0, rps5=30.0, p95=0.1, spec=4, cost=[DOWN]), agent, T0 + timedelta(minutes=5))
    assert later.action == "wait"
    assert any("hysteresis" in (c["why_not"] or "") for c in details["considered"] if c["source"] == "cost")
    much_later, _ = decide(inputs(rps=30.0, rps5=30.0, p95=0.1, spec=4, cost=[DOWN]), agent, T0 + timedelta(minutes=11))
    assert much_later.action == "scale_pods" and much_later.params == {"replicas": 2}


# ---------- security veto (applied last) ----------

VETO = {"rule": "no_scale_up_of_blocked_image", "blocks": ["scale_pods_up", "scale_nodes_up"], "instead": "rollback",
        "reason": "running image web:v1-vulnerable has verdict block (EOSL=True, fixable CRITICAL=3)"}


def test_veto_turns_scale_up_into_rollback():
    d, details = decide(inputs(rps=140.0, p95=0.45, spec=3, vetoes=[VETO]))
    assert d.action == "rollback" and d.params == {}
    assert "SECURITY VETO" in text(d) and details["veto"]["rule"] == VETO["rule"]


def test_veto_does_not_block_scale_down():
    d, _ = decide(inputs(rps=30.0, rps5=32.0, p95=0.1, spec=5, cost=[DOWN], vetoes=[VETO]))
    assert d.action == "scale_pods" and d.params == {"replicas": 2}


def test_no_rollback_to_blocked_image():
    v = {"rule": "no_rollback_to_blocked_image", "blocks": ["rollback"], "instead": "wait", "reason": "previous is EOSL"}
    d, _ = decide(inputs(recovery=[ROLLBACK], vetoes=[v]))
    assert d.action == "wait" and "SECURITY VETO" in text(d)


# ---------- policy hooks / isolation ----------

def test_rl_policy_falls_back_to_rules():
    d, _ = decide(inputs(), dec.DecisionAgent(policy="rl"))
    assert d.policy == "rules" and "not available until Day 7" in text(d)


def test_decision_never_imports_actions():
    assert "core.actions" not in imported_modules(dec.__file__)
