"""Candidates for the final experiments (docs/final_protocol.md section 6), offline checks:

- c1 (node_forecast_horizon_s): the WORKER request looks only as far ahead as a worker needs to start; pod targets,
  scale-down and the PPO features keep the 10-min forecast; None (c0) is exactly the validated behaviour
- c2 (forecaster lstm_demand_only): its own validation-only margins and gate; the config equals the calibration file
"""
import json

import pytest

from agents import policy_v2 as pv
from agents.rules_v2 import RulesV2, RulesV2Params
from backend.stratus import explain as ex
from core.config import settings
from tests.test_rules_v2 import obs

# 40 forecast points (15 s each): calm for 4 min, then above 60 % of the server's 208 req/s from minute 4 on
LATE = {"usable": True, "rps": [60.0] * 16 + [200.0] * 24, "val_mae_at_peak": 7.5, "demand_peak_conservative": 192.5}
# the crossing inside the first 3 minutes
EARLY = {"usable": True, "rps": [60.0] * 4 + [200.0] * 36, "val_mae_at_peak": 7.5, "demand_peak_conservative": 192.5}


def test_c0_default_is_unchanged():
    assert RulesV2Params().node_fc_horizon_s is None and settings.node_forecast_horizon_s is None
    a, p, why = RulesV2().decide(obs(forecast=LATE))
    assert (a, p) == ("scale_nodes", {"delta": 1})
    assert "(projected 50, forecast 192) > 60% of the server's 208" in why          # the original reason text


def test_c1_waits_for_a_crossing_beyond_the_node_start_up_time():
    r = RulesV2(RulesV2Params(node_fc_horizon_s=180))
    assert r.decide(obs(forecast=LATE))[0] != "scale_nodes"
    a, p, why = r.decide(obs(forecast=EARLY))
    assert (a, p) == ("scale_nodes", {"delta": 1}) and "forecast next 180 s 192" in why


def test_c1_keeps_reactive_node_add_and_pod_targets():
    c0, c1 = RulesV2(), RulesV2(RulesV2Params(node_fc_horizon_s=180))
    rising = obs(rps_1m=0.55 * 208, rps_5m=0.40 * 208)                 # projection crosses: both add the worker
    assert c0.decide(rising)[0] == c1.decide(rising)[0] == "scale_nodes"
    # pod targets use the 10-min forecast in both (Ready worker -> full pods)
    o = obs(forecast=LATE, workers=1, workers_ready=1, spec=4)
    assert c0.decide(o) == c1.decide(o) == ("scale_pods", {"replicas": 8}, "pods 4 -> 8 (full, 2 Ready node(s))")


def test_c1_without_a_curve_uses_the_projection_only():
    r = RulesV2(RulesV2Params(node_fc_horizon_s=180))
    fc = {"usable": True, "demand_peak_conservative": 192.5}            # peak only, no curve
    assert r.decide(obs(forecast=fc))[0] != "scale_nodes"
    assert RulesV2().decide(obs(forecast=fc))[0] == "scale_nodes"        # c0 used the peak


def test_policy_reads_the_setting(monkeypatch):
    monkeypatch.setattr(settings, "node_forecast_horizon_s", 180.0)
    assert pv.ScalingPolicyV2("rules_v2").rules.p.node_fc_horizon_s == 180.0
    monkeypatch.setattr(settings, "node_forecast_horizon_s", None)
    assert pv.ScalingPolicyV2("rules_v2").rules.p.node_fc_horizon_s is None


def test_c1_reason_line_gives_a_dashboard_sentence():
    line = "rules v2: planned demand 192 req/s (projected 50, forecast next 180 s 192) > 60% of the server's 208"
    m = ex._find(ex.R_NODE_UP, [line])
    assert m and m[3] == "180" and m[4] == "192"
    old = "rules v2: planned demand 126 req/s (projected 48, forecast 126) > 60% of the server's 208"
    m = ex._find(ex.R_NODE_UP, [old])
    assert m and m[3] is None and m[4] == "126"


def test_c2_config_equals_its_validation_calibration():
    from ml import forecast_demand_only as fdo
    cal = json.loads(fdo.CALIB_JSON.read_text())
    assert cal["split"] == "Night 3 val (days 8-9) only" and len(cal["margins"]) == 40
    assert tuple(settings.forecast_trust_thresholds["lstm_demand_only"]) == fdo.thresholds()


@pytest.mark.skipif(not __import__("ml.forecast_demand_only", fromlist=["x"]).MODEL_PT.exists(),
                    reason="model file not present")
def test_c2_live_forecast_uses_its_own_margins():
    from ml import forecast_demand_only as fdo
    from ml import forecast_night3 as f3
    from tests.test_forecast_live import NOW, fetch_of, history
    r = f3.predict_live(NOW, fetch=fetch_of(history(n=280)), model="lstm_demand_only")
    assert r["usable"] and r["model"] == "lstm_demand_only" and len(r["rps"]) == 40
    k = r["peak_in_s"] // 15 - 1
    assert r["val_mae_at_peak"] == fdo.margins()[k]
    assert abs(r["demand_peak_conservative"] - max(0.0, r["rps_peak"] - fdo.margins()[k])) <= 0.011


# ---------------- c1b: 10 app copies while a worker is Ready ----------------

def test_c1b_targets_10_copies_only_while_a_worker_is_ready():
    c1, c1b = RulesV2(RulesV2Params(node_fc_horizon_s=180)), RulesV2(RulesV2Params(node_fc_horizon_s=180, pods_with_worker=10))
    ready = obs(workers=1, workers_ready=1, spec=4)
    assert c1.decide(ready)[:2] == ("scale_pods", {"replicas": 8})
    assert c1b.decide(ready)[:2] == ("scale_pods", {"replicas": 10})
    busy = obs(workers=1, workers_ready=1, spec=10, rps_1m=150.0, rps_5m=150.0, demand_window=[150.0] * 40)
    assert c1b.decide(busy)[0] == "wait"                                            # holds 10, no flapping
    # no worker: unchanged (4 on the server), also while a worker is only joining
    for o in (obs(spec=3), obs(spec=3, workers=1, workers_ready=0, workers_joining=1)):
        assert c1.decide(o) == c1b.decide(o)
    # worker removed: back to the server's 4, as before
    assert c1b.decide(obs(spec=10, workers=0, workers_ready=0))[:2] == ("scale_pods", {"replicas": 4})


def test_c1b_sla_rule_and_room():
    c1b = RulesV2(RulesV2Params(pods_with_worker=10))
    assert [c1b.room(n) for n in (1, 2, 3)] == [4, 10, 10]                          # capped by max_pods (10)
    assert [RulesV2().room(n) for n in (1, 2, 3)] == [4, 8, 12]                     # c0 / c1 unchanged
    a, p, why = c1b.decide(obs(workers=1, workers_ready=1, spec=8, p95=0.4))
    assert (a, p) == ("scale_pods", {"replicas": 10}) and "above the SLA" in why


def test_c1b_policy_setting_and_twin_override_full(monkeypatch):
    monkeypatch.setattr(settings, "pods_with_worker", 10)
    pol = pv.ScalingPolicyV2("rules_v2")
    assert pol.rules.p.pods_with_worker == 10 and pol.full_pods({"workers_ready": 1}) == 10
    assert pol.full_pods({"workers_ready": 0}) == 4
    monkeypatch.setattr(settings, "pods_with_worker", None)
    pol = pv.ScalingPolicyV2("rules_v2")
    assert pol.rules.p.pods_with_worker is None and pol.full_pods({"workers_ready": 1}) == 8


def test_c1b_ppo_sees_the_pod_state_it_was_trained_on(monkeypatch):
    from datetime import datetime, timezone
    base = {"rps_1m": 120.0, "rps_5m": 118.0, "p95": 0.15, "forecast": None, "workers": 1, "workers_ready": 1,
            "workers_joining": 0, "joining_launch": None, "in_cooldown": lambda a, p: False,
            "now": datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(settings, "pods_with_worker", None)
    c1 = pv.ScalingPolicyV2("rules_v2")
    want = c1.features({**base, "spec": 8, "pods_by_node": [4, 4]})
    monkeypatch.setattr(settings, "pods_with_worker", 10)
    c1b = pv.ScalingPolicyV2("rules_v2")
    assert c1b.features({**base, "spec": 10, "pods_by_node": [6, 4]}) == want
    # c0 / c1 features are untouched by the c1b code path (10 copies stay visible to them)
    assert c1.features({**base, "spec": 10, "pods_by_node": [6, 4]}) != want
