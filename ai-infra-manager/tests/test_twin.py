"""Digital twin (ml/twin.py): simulator mechanics with fixed parameters (no fitted files needed)."""
from datetime import datetime, timezone

import pytest

from ml import twin

PARAMS = [75.0, 75.0, 0.10, 0.10, 0.095, 0.83]       # c_v1, c_v11, b0_v1, b0_v11, b1, u_max
DELAYS = {"pod_server_s": 4.3, "pod_worker_s": 7.4, "node_s": 45.0}


@pytest.fixture
def fixed(monkeypatch):
    m = twin.Queueing(PARAMS)
    m.sigma = 0.19
    t = (m, 0.19, {"chosen": "queueing"}, DELAYS)
    monkeypatch.setattr(twin, "_TWIN", t)
    return t


def sim(fixed, **kw):
    return twin.TwinSim(twin=fixed, usd_per_hour=0.09229, **kw)


def test_latency_rises_with_demand_and_falls_with_pods(fixed):
    s = sim(fixed, pods_server=2)
    assert s.p95_at(50) < s.p95_at(100)
    s.apply("scale_pods", {"replicas": 4})
    s.step(100)
    assert s.p95_at(100) < sim(fixed, pods_server=2).p95_at(100)


def test_server_saturates_at_four_pods(fixed):
    four, six = sim(fixed, pods_server=4), sim(fixed, pods_server=6)
    assert four.p95_at(200) == pytest.approx(six.p95_at(200), rel=0.35)   # extra pods add little
    assert four.capacity_rps() == pytest.approx(sim(fixed, pods_server=8).capacity_rps() * 4 / 4, rel=1e-6)


def test_node_needs_join_delay_and_pods(fixed):
    s = sim(fixed, pods_server=4, max_workers=1)
    assert s.apply("scale_nodes", {"delta": 1}) == "success"
    s.step(250)
    assert s.workers_ready() == 0                       # 45 s join > one 30 s step
    s.step(250)
    assert s.workers_ready() == 1
    before = s.p95_at(250)
    s.apply("scale_pods", {"replicas": 8})
    assert s.pods_by_node(ready_only=False) == [4, 4]    # new pods go to the empty worker
    s.step(250)
    assert s.p95_at(250) < before
    assert s.cost_usd == pytest.approx(3 * 30 * 0.09229 / 3600)


def test_guardrails_and_cooldowns(fixed):
    s = sim(fixed, pods_server=3, max_workers=1)
    assert s.apply("scale_pods", {"replicas": 11}).startswith("rejected")
    assert s.apply("scale_pods", {"replicas": 4}) == "success"
    assert "cooldown" in s.apply("scale_pods", {"replicas": 5})          # pods up 45 s
    assert s.apply("scale_nodes", {"delta": 1}) == "success"
    assert s.apply("scale_nodes", {"delta": 1}).startswith("rejected")   # max workers
    s.step(30), s.step(30)
    assert "cooldown" in s.apply("scale_pods", {"replicas": 2})          # pods down 240 s


def test_node_removal_moves_pods_to_the_server(fixed):
    s = sim(fixed, pods_server=4, pods_worker=4, workers=1, max_workers=1, cooldowns=False)
    s.apply("scale_nodes", {"delta": -1})
    assert s.spec == 8 and s.pods_by_node(ready_only=False)[0] == 8


def test_simulate_what_if(fixed):
    state = {"rps": 190.0, "replicas_spec": 4, "workers_ready": 0, "workers_joining": 0}
    wait = twin.simulate(state, {"action": "wait"}, 300, [190 + 5 * i for i in range(10)], prices={})
    node = twin.simulate(state, {"action": "scale_nodes", "params": {"delta": 1}, "then_replicas": 7}, 300,
                         [190 + 5 * i for i in range(10)], prices={})
    assert node["p95_end_ms"] < wait["p95_end_ms"] and node["workers_after"] == 1 and node["pods_after"] == 7
    assert wait["sla_risk_max"] > node["sla_risk_max"] if node["p95_max_ms"] < wait["p95_max_ms"] else True
    assert "digital twin (queueing model" in twin.what_if_line([wait, node])


def test_decision_reasons_include_twin(fixed):
    from tests.test_decision import inputs, decide
    d, _ = decide(inputs(rps=120.0, rps5=110.0, p95=0.35, spec=3))
    assert d.action == "scale_pods"
    line = next(r for r in d.reasons if r.startswith("digital twin"))
    assert "wait:" in line and "scale_pods replicas=4" in line
    assert d.simulated and len(d.simulated["what_if"]) == 2


# ---- twin v2 (transient terms) ----
OFF = {"k_ramp": 0, "lag": 0, "warm_cap": 1.0, "warm_s": 30, "conn_life_s": 0}


def test_v2_with_terms_off_matches_v1(fixed):
    a, b = sim(fixed, pods_server=3), sim(fixed, pods_server=3, transient=OFF)
    for d in (40, 80, 120, 160):
        assert b.step(d)["p95"] == pytest.approx(a.step(d)["p95"], rel=1e-9)
    a.apply("scale_pods", {"replicas": 4})
    b.apply("scale_pods", {"replicas": 4})
    assert b.step(170)["p95"] == pytest.approx(a.step(170)["p95"], rel=1e-9)


def test_v2_keepalive_connections_stay_on_old_pods(fixed):
    keep = {**OFF, "conn_life_s": None}                  # Day 4 run a: no reconnects
    s = sim(fixed, pods_server=2, transient=keep)
    s.seed_demand(100)
    s.step(100)
    s.apply("scale_pods", {"replicas": 4})
    s.step(100)                                          # flat demand: no new connections
    shares = sorted(p[2] for p in s.pods)
    assert shares[0] == pytest.approx(0.0) and shares[-1] == pytest.approx(0.5)
    fresh = sim(fixed, pods_server=2, transient={**keep, "conn_life_s": 20})
    fresh.seed_demand(100)
    fresh.step(100)
    fresh.apply("scale_pods", {"replicas": 4})
    fresh.step(100)
    fresh.step(100)
    assert max(p[2] for p in fresh.pods) < 0.3          # reconnecting clients rebalance within ~1 min
    assert s.p95_at(100) > fresh.p95_at(100)


def test_v2_ramp_and_lag_raise_p95(fixed):
    base = sim(fixed, pods_server=3, transient=OFF)
    ramp = sim(fixed, pods_server=3, transient={**OFF, "k_ramp": 3})
    for x in (base, ramp):
        x.seed_demand(100)
    assert ramp.step(130)["p95"] > base.step(130)["p95"]
    lag = sim(fixed, pods_server=3, transient={**OFF, "lag": 1.0})
    lag.seed_demand(150)
    hi = lag.step(150)["p95"]
    assert lag.step(40)["p95"] == pytest.approx(hi)       # the 1-min window still holds the slow requests
