"""Rules v2 (agents/rules_v2.py): pure decision logic, no cluster, no twin."""
from agents.rules_v2 import RulesV2, RulesV2Params

CAP = 52.0 * 4          # settings.per_pod_rps x server_max_pods


def obs(**kw):
    o = {"rps_1m": 50.0, "rps_5m": 50.0, "p95": 0.12, "forecast": None, "spec": 4, "workers": 0,
         "workers_ready": 0, "workers_joining": 0, "demand_window": [50.0] * 40,
         "in_cooldown": lambda a, p: False}
    o.update(kw)
    return o


def test_requests_node_early_on_projected_demand():
    r = RulesV2(RulesV2Params(node_up_frac=0.6))
    assert r.decide(obs(rps_1m=0.55 * CAP, rps_5m=0.55 * CAP))[0] == "wait"
    a, p, why = r.decide(obs(rps_1m=0.55 * CAP, rps_5m=0.40 * CAP))      # rising: projected > 60 %
    assert (a, p) == ("scale_nodes", {"delta": 1}) and "projected" in why


def test_requests_node_on_forecast_peak():
    fc = {"usable": True, "rps": [60.0] * 20 + [200.0] * 20, "val_mae_at_peak": 20.0}
    assert RulesV2().decide(obs(forecast=fc))[0] == "scale_nodes"


def test_pods_follow_ready_worker_at_once():
    a, p, _ = RulesV2(RulesV2Params(pods_mode="full")).decide(obs(workers=1, workers_ready=1))
    assert (a, p) == ("scale_pods", {"replicas": 8})


def test_safety_scale_up_when_sla_breached():
    a, p, why = RulesV2().decide(obs(spec=2, p95=0.4))
    assert (a, p) == ("scale_pods", {"replicas": 4}) and "SLA" in why


def test_slow_scale_down_needs_full_calm_window():
    r = RulesV2(RulesV2Params(down_window_min=20, down_frac=0.4))
    calm = obs(spec=8, workers=1, workers_ready=1, rps_1m=30.0, rps_5m=30.0)
    assert r.decide({**calm, "demand_window": [30.0] * 20})[0] == "wait"       # only 10 min seen
    assert r.decide({**calm, "demand_window": [30.0] * 39 + [0.5 * CAP]})[0] == "wait"
    assert r.decide({**calm, "demand_window": [30.0] * 40})[:2] == ("scale_nodes", {"delta": -1})
    busy_fc = {"usable": True, "rps": [30.0] * 40, "val_mae_at_peak": 0.0}
    busy_fc["rps"][-1] = 150.0
    assert r.decide({**calm, "demand_window": [30.0] * 40, "forecast": busy_fc})[0] == "wait"


def test_respects_cooldowns():
    o = obs(workers=1, workers_ready=1, in_cooldown=lambda a, p: True)
    assert RulesV2().decide(o)[0] == "wait"
