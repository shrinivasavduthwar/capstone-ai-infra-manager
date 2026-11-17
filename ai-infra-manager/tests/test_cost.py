"""Cost agent rules. The base observation is a real one (collected 2026-11-15 during Night 2:
server + one worker running Locust); each test changes one thing."""

import copy
import json
from pathlib import Path

import pytest

from agents import cost
from core.config import settings

BASE = json.loads((Path(__file__).parent / "fixtures" / "cost_obs_live.json").read_text())
WORKER = BASE["workers"][0]["name"]


@pytest.fixture
def obs():
    return copy.deepcopy(BASE)


def proposals(o):
    return cost.evaluate(o).findings["proposals"]


def test_needed_pods_uses_measured_capacity_with_headroom():
    per_pod = settings.per_pod_rps * settings.target_utilisation      # 52 * 0.7 = 36.4
    assert cost.needed_pods(0) == settings.min_pods
    assert cost.needed_pods(per_pod) == 1
    assert cost.needed_pods(per_pod + 0.1) == 2
    assert cost.needed_pods(150) == 5                                   # ceil(150 / 36.4)
    assert cost.needed_pods(None) is None


def test_hourly_cost_uses_pricing_api_values(obs):
    c = cost.evaluate(obs).findings["cost_now"]
    p = obs["prices"]
    expected = (p["ec2_hourly"]["m7i-flex.large"] + p["ec2_hourly"]["c7i-flex.large"]
                + 2 * p["public_ipv4_hourly"] + 50 * p["gp3_gb_month"] / 730)
    assert c["total_usd_per_hour"] == pytest.approx(expected, abs=1e-5)
    assert c["missing_prices"] == []


def test_missing_price_is_reported_not_guessed(obs):
    obs["instances"][0]["type"] = "m9z.huge"
    c = cost.evaluate(obs).findings["cost_now"]
    assert "m9z.huge" in c["missing_prices"]
    assert any(l["usd_per_hour"] is None for l in c["lines"])


# ---------- over-provisioned ----------

def test_over_provisioned_proposes_scale_down_to_needed(obs):
    obs["demand"].update(replicas_spec=6, request_rate_max_window=100.0, p95_max_window=0.12)
    p = proposals(obs)[0]
    assert p["action"] == "scale_pods" and p["params"] == {"replicas": 3}   # ceil(100 / 36.4)
    assert any("100.0 req/s" in r for r in p["reasons"])


def test_never_below_availability_floor(obs):
    obs["demand"].update(replicas_spec=6, request_rate_max_window=1.0, p95_max_window=0.1)
    assert proposals(obs)[0]["params"]["replicas"] == max(settings.cost_min_pods, settings.min_pods)


@pytest.mark.parametrize("change", [
    {"replicas_spec": 4, "request_rate_max_window": 100.0},     # needs 3 -> only 1 spare: hysteresis
    {"p95_max_window": 0.26},                                   # latency already at warning
    {"window_complete": False},                                 # less than 10 min of data
    {"request_rate_max_window": None},
])
def test_no_scale_down(obs, change):
    obs["demand"].update(replicas_spec=6, request_rate_max_window=20.0, p95_max_window=0.1)
    obs["demand"].update(change)
    assert not [p for p in proposals(obs) if p["action"] == "scale_pods"]


# ---------- idle workers ----------

def test_locust_worker_is_never_idle(obs):
    w = cost.evaluate(obs).findings["idle_workers"][0]
    assert not w["idle"] and any("experiment" in r for r in w["not_idle_because"])
    assert not [p for p in proposals(obs) if p["action"] == "scale_nodes"]


def test_loadgen_node_is_never_idle_even_with_locust_at_zero(obs):
    obs["workers"][0].update(pod_namespaces=["monitoring"], loadgen=True)
    w = cost.evaluate(obs).findings["idle_workers"][0]
    assert not w["idle"] and any("load-generator" in r for r in w["not_idle_because"])
    assert not [p for p in proposals(obs) if p["action"] == "scale_nodes"]


def test_idle_worker_proposes_removing_that_instance(obs):
    obs["workers"][0]["pod_namespaces"] = ["monitoring"]        # only the node-exporter DaemonSet
    p = [p for p in proposals(obs) if p["action"] == "scale_nodes"][0]
    assert p["params"] == {"delta": -1, "instance_id": WORKER}


@pytest.mark.parametrize("change", [
    {"web_pods_max_window": 1.0},
    {"cpu_max_window": 0.5},
    {"cpu_max_window": None},
    {"age_seconds": 120},
])
def test_worker_not_idle(obs, change):
    obs["workers"][0]["pod_namespaces"] = ["monitoring"]
    obs["workers"][0].update(change)
    assert not [p for p in proposals(obs) if p["action"] == "scale_nodes"]


def test_worker_outside_asg_is_not_removed(obs):
    obs["workers"][0]["pod_namespaces"] = ["monitoring"]
    obs["asg"]["instances"] = []
    assert not [p for p in proposals(obs) if p["action"] == "scale_nodes"]


# ---------- reported risks ----------

def test_cross_zone_worker_is_flagged(obs):
    worker = next(i for i in obs["instances"] if i["role"] == "worker")
    worker["az"] = "ap-south-1c"
    risk = cost.evaluate(obs).findings["cross_zone_risk"]
    assert risk and risk[0]["usd_per_gb_each_way"] == obs["prices"]["regional_transfer_gb"]


def test_unattached_volume_and_idle_eip_reported(obs):
    obs["volumes"].append({"id": "vol-x", "size_gb": 8, "type": "gp3", "state": "available", "attached_to": []})
    obs["addresses"].append({"ip": "203.0.113.9", "associated": False})
    r = cost.evaluate(obs)
    assert r.status == "warning"
    assert r.findings["unattached_volumes"][0]["id"] == "vol-x"
    assert r.findings["unassociated_eips"][0]["ip"] == "203.0.113.9"
    assert r.findings["cost_now"]["total_usd_per_hour"] > cost.evaluate(BASE).findings["cost_now"]["total_usd_per_hour"]


def imported_modules(path) -> set[str]:
    import ast
    tree = ast.parse(Path(path).read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {node.module or ""} | {f"{node.module}.{a.name}" for a in node.names}
    return names


def test_cost_agent_never_imports_actions():
    assert "core.actions" not in imported_modules(cost.__file__)
