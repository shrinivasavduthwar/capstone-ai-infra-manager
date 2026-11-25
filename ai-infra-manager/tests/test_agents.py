"""Monitoring, failure and recovery agents, tested only with saved fixtures.
Nothing here touches the cluster, AWS or Postgres.

Run:  .venv/bin/python -m pytest -q tests/test_agents.py
"""

import ast
import copy
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agents import monitoring, recovery
from agents.failure import FailureAgent

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures"


def load(name):
    obs = json.loads((FIX / f"obs_{name}.json").read_text())
    return obs, datetime.fromisoformat(obs["observed_at"])


# fixture -> (failure types, failure status, recovery's top action)
CASES = {
    "healthy":                      (set(), "normal", None),
    "crash_loop_new_image":         ({"crash_loop"}, "critical", "rollback"),
    "crash_loop_old_image":         ({"crash_loop"}, "critical", "restart_pod"),
    "crash_loop_reused_replicaset": ({"crash_loop"}, "critical", "rollback"),
    "oom_repeated_new_image":       ({"oom_killed"}, "critical", "rollback"),
    "oom_repeated_no_image_change": ({"oom_killed"}, "critical", "restart_pod"),
    "oom_single":                   ({"oom_killed"}, "critical", "wait"),
    "oom_old":                      (set(), "normal", None),
    "image_pull":                   ({"image_pull"}, "critical", "rollback"),
    "evicted_disk_full":            ({"evicted_disk_full"}, "critical", "restart_pod"),
    "evicted_other":                ({"evicted"}, "warning", "restart_pod"),
    "evicted_disk_full_real_k3s":   ({"evicted_disk_full"}, "critical", "restart_pod"),
    "evicted_event_old":            (set(), "normal", None),
    "evicted_pod_cleaned_up":       (set(), "normal", None),
    "node_not_ready":               ({"node_not_ready"}, "critical", "replace_node"),
    "node_missing":                 ({"node_missing"}, "critical", "replace_node"),
    "node_joining":                 (set(), "normal", None),
    "replica_dip_stuck":            ({"replica_dip"}, "warning", "wait"),
    "pod_replaced_kill_pod":        ({"replica_dip"}, "warning", "wait"),
    "planned_scale_up":             (set(), "normal", None),
    "rollout_prometheus_lag":       (set(), "normal", None),
    "high_latency":                 ({"high_latency"}, "critical", "scale_pods"),
    "latency_short_spike":          (set(), "normal", None),
}


def test_every_fixture_has_a_case():
    on_disk = {p.stem[4:] for p in FIX.glob("obs_*.json")} - {"live_normal"}
    assert on_disk == set(CASES)


@pytest.mark.parametrize("name", CASES)
def test_failure_detection_and_recovery(name):
    types, status, top = CASES[name]
    obs, now = load(name)
    report = FailureAgent().run(obs, now)
    assert {f["type"] for f in report.findings["failures"]} == types
    assert report.status == status
    for f in report.findings["failures"]:
        assert set(f) >= {"type", "target", "evidence", "first_seen", "severity"}
        assert f["first_seen"] <= now.isoformat()
    rec = recovery.run(report, known_good=["shrinivas02/web:v0-good"])
    assert (rec.proposed_action or {}).get("action") == top
    for p in rec.findings["proposals"]:
        assert p["reasons"] and p["for_failures"]


def test_live_snapshot_of_the_running_cluster_is_failure_free():
    obs = json.loads((FIX / "obs_live_normal.json").read_text())
    report = FailureAgent().run(obs, datetime.fromisoformat(obs["observed_at"]))
    assert report.status == "normal" and report.findings["failures"] == []


# ---------- specific evidence ----------

def test_crash_rollback_reasons_use_real_values():
    obs, now = load("crash_loop_new_image")
    rec = recovery.run(FailureAgent().run(obs, now))
    text = " ".join(rec.findings["proposals"][0]["reasons"])
    assert "restarts 4" in text and "exit code 1" in text
    assert "shrinivas02/web:v1 to shrinivas02/web:v2-broken" in text


CTX_AFTER_ROLLBACK = {   # live 2026-11-17 16:41:40, after the agent rolled v2-broken back to v1.1
    "current_rs": "web-56989f56cf", "current_image": "shrinivas02/web:v1.1",
    "previous_image": "shrinivas02/web:v2-broken", "current_revision": "24",
    "current_rs_created": "2026-11-17T16:33:24+00:00", "image_changed_recently": True,
    "known_good": ["shrinivas02/web:v1.1", "shrinivas02/web:v1"]}
OLD_CRASH = {"type": "crash_loop", "target": "web-796bd8644c-c47c7", "severity": "critical",
             "evidence": {"restarts": 1, "last_exit_code": 1}, "first_seen": "2026-11-17T16:41:09+00:00"}


def test_no_second_rollback_for_a_crash_of_the_old_revision():
    [p] = recovery.propose([OLD_CRASH], CTX_AFTER_ROLLBACK)
    assert p["action"] == "wait" and "older revision" in " ".join(p["reasons"])


def test_crash_of_the_current_revision_still_rolls_back():
    crash = {**OLD_CRASH, "target": "web-56989f56cf-abcde"}
    [p] = recovery.propose([crash], CTX_AFTER_ROLLBACK)
    assert p["action"] == "rollback"


def test_kill_pod_is_a_replica_dip_not_a_restart():
    obs, now = load("pod_replaced_kill_pod")
    [f] = FailureAgent().run(obs, now).findings["failures"]
    assert f["type"] == "replica_dip" and f["evidence"]["kind"] == "pod_replaced"
    assert f["target"] == "web-56d74b86c6-new01"


def test_agent_memory_catches_scaling_before_prometheus_does():
    """Scale-up seen by the agent (generation changed) while Prometheus still says 0 changes."""
    agent = FailureAgent()
    before, now = load("healthy")
    agent.run(before, now)
    after, _ = load("pod_replaced_kill_pod")                 # a 20 s old pod, prom generation_changes 0
    after["deployment"]["metadata"]["generation"] = before["deployment"]["metadata"]["generation"] + 1
    assert agent.run(after, now + timedelta(seconds=15)).findings["failures"] == []
    # without the generation change the same observation IS a replica dip (kill-pod)
    fresh = FailureAgent()
    fresh.run(before, now)
    same, _ = load("pod_replaced_kill_pod")
    assert [f["type"] for f in fresh.run(same, now + timedelta(seconds=15)).findings["failures"]] == ["replica_dip"]


def test_high_latency_proposes_one_more_pod():
    obs, now = load("high_latency")
    rec = recovery.run(FailureAgent().run(obs, now))
    assert rec.proposed_action == {"action": "scale_pods", "params": {"replicas": 4}}


@pytest.mark.parametrize("name", ["node_not_ready", "node_missing"])
def test_dead_worker_gets_replace_node_for_that_exact_instance(name):
    obs, now = load(name)
    rec = recovery.run(FailureAgent().run(obs, now))
    assert rec.proposed_action == {"action": "replace_node", "params": {"instance_id": "i-0123456789abcdef0"}}


def test_not_ready_server_is_not_replaced():
    obs, now = load("node_not_ready")
    obs["asg_instances"] = []
    obs["nodes"][1]["metadata"]["labels"]["capstone/role"] = "server"      # e.g. the k3s server
    rec = recovery.run(FailureAgent().run(obs, now))
    assert rec.proposed_action["action"] == "wait"
    assert "replace_node is not allowed" in " ".join(rec.findings["proposals"][0]["reasons"])


def test_stale_worker_already_replaced_by_asg_gets_cleanup():
    """Live stop-node 2026-11-15: ASG replaced the worker, the NotReady Node object stayed."""
    obs, now = load("node_not_ready")
    obs["asg_instances"] = [{"InstanceId": "i-0ffffffffffffffff", "LifecycleState": "InService",
                             "LaunchTime": "2026-11-15T02:58:00Z"}]   # the replacement
    rec = recovery.run(FailureAgent().run(obs, now))
    assert rec.proposed_action == {"action": "replace_node", "params": {"instance_id": "i-0123456789abcdef0"}}
    assert "already replaced" in " ".join(rec.findings["proposals"][0]["reasons"])


# ---------- dedup across loop runs ----------

def test_repeated_finding_is_deduplicated_and_then_resolved():
    agent = FailureAgent()
    obs, now = load("crash_loop_new_image")
    first = agent.run(obs, now).findings["failures"]
    second = agent.run(obs, now + timedelta(seconds=30)).findings["failures"]
    assert len(first) == len(second) == 1
    assert first[0]["new"] is True and second[0]["new"] is False
    assert second[0]["seen_count"] == 2 and second[0]["first_seen"] == first[0]["first_seen"]
    healthy, _ = load("healthy")
    held = agent.run(healthy, now + timedelta(seconds=60))       # 30 s unseen: still held open
    assert [f["seen_now"] for f in held.findings["failures"]] == [False] and held.findings["resolved"] == []
    after = agent.run(healthy, now + timedelta(seconds=100))     # 70 s unseen: resolved
    assert after.findings["failures"] == []
    assert [r["type"] for r in after.findings["resolved"]] == ["crash_loop"]
    assert agent.run(healthy, now + timedelta(seconds=130)).findings["resolved"] == []


def test_crash_loop_does_not_flap_between_backoffs():
    """Live broken-deploy: the container is briefly Running between back-offs."""
    agent = FailureAgent()
    crash, now = load("crash_loop_new_image")
    healthy, _ = load("healthy")
    events = []
    for i, obs in enumerate([crash, healthy, crash, healthy, crash]):   # every 15 s
        r = agent.run(obs, now + timedelta(seconds=15 * i))
        events += [f"new:{f['type']}" for f in r.findings["failures"] if f["new"]]
        events += [f"resolved:{x['type']}" for x in r.findings["resolved"]]
    assert events == ["new:crash_loop"]


def test_open_failures_survive_a_restart():
    """Dedup state is saved to the open_failures table and loaded by a NEW agent."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from core.db import OpenFailure, init_db
    engine = create_engine("sqlite://")
    init_db(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    obs, now = load("crash_loop_new_image")

    with Session() as s:                                    # loop run 1, then the process stops
        agent = FailureAgent.load(s)
        first = agent.run(obs, now).findings["failures"][0]
        agent.save(s)
    with Session() as s:                                    # a fresh process (or run_once)
        agent = FailureAgent.load(s)
        again = agent.run(obs, now + timedelta(seconds=30)).findings["failures"][0]
        agent.save(s)
        assert s.query(OpenFailure).count() == 1
    assert again["new"] is False and again["seen_count"] == 2
    assert again["first_seen"] == first["first_seen"]

    healthy, _ = load("healthy")
    with Session() as s:
        agent = FailureAgent.load(s)
        report = agent.run(healthy, now + timedelta(seconds=100))
        agent.save(s)
        assert [r["type"] for r in report.findings["resolved"]] == ["crash_loop"]
        assert s.query(OpenFailure).count() == 0


# ---------- monitoring ----------

SNAP = json.loads((FIX / "snapshot_live_normal.json").read_text())


def mon(**changes):
    snap = copy.deepcopy(SNAP)
    snap.update(changes)
    return monitoring.evaluate(snap)


def test_monitoring_levels():
    assert mon(cpu_util=0.5, p95_latency=0.1).findings["metrics"]["cpu_util"]["status"] == "normal"
    assert mon(cpu_util=0.75).findings["metrics"]["cpu_util"]["status"] == "normal"      # 2026-11-25: limits 1.6 / 1.9
    assert mon(cpu_util=1.7).findings["metrics"]["cpu_util"]["status"] == "warning"
    assert mon(p95_latency=0.35).status == "critical"
    assert mon(data_disk_max_bytes=190 * 2**20).findings["metrics"]["data_disk"]["status"] == "critical"
    assert mon(login_failures_by_ip={"198.51.100.77": 3.0}).status == "critical"


def test_monitoring_missing_data_lowers_confidence():
    r = mon(cpu_util=None, p95_latency=None)
    assert set(r.findings["missing"]) == {"cpu_util", "p95_latency"} and r.confidence < 1


def test_monitoring_without_ml_inputs():
    r = mon()
    assert r.findings["forecast"] is None and r.findings["anomaly_score"] is None


def test_monitoring_fills_forecast_and_anomaly_but_status_is_unchanged():
    snap = copy.deepcopy(SNAP)
    snap.update(cpu_util=0.5, p95_latency=0.1)
    base = monitoring.evaluate(snap)
    fc = {"usable": True, "rps_peak": 180.0, "peak_in_s": 420, "rps": [1.0] * 40, "demand_peak_conservative": 140.0}
    an = {"score": 0.7, "threshold": 0.55, "anomalous": True, "unusual_features": {"mem_per_pod": 0.93}}
    r = monitoring.evaluate(snap, fc, an)
    assert r.findings["forecast"]["rps_peak"] == 180.0 and "rps" not in r.findings["forecast"]   # summary only
    assert r.findings["anomaly_score"]["anomalous"] is True
    assert r.status == base.status and any("anomaly score" in p for p in r.findings["problems"])


# ---------- safety: agents never change infrastructure ----------

# loop.py is the executor: its execute step is the one place that calls core.actions.execute
# (which applies guardrails, mode and cooldown). Every other agent only proposes.
EXECUTOR = "loop.py"
AGENT_FILES = sorted(p for p in (ROOT / "agents").glob("*.py") if p.name != EXECUTOR)


def imported_modules(path):
    tree = ast.parse(path.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


@pytest.mark.parametrize("path", AGENT_FILES, ids=lambda p: p.name)
def test_agents_do_not_import_core_actions(path):
    assert not any(m == "core.actions" or m.startswith("core.actions.") for m in imported_modules(path))


def test_importing_recovery_does_not_load_core_actions():
    code = "import sys, agents.recovery; print('core.actions' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


WRITE_CALLS = ("patch_", "delete_", "create_", "replace_", "set_desired_capacity",
               "terminate_instance", "put_object")


@pytest.mark.parametrize("path", AGENT_FILES, ids=lambda p: p.name)
def test_agents_make_no_write_api_calls(path):
    tree = ast.parse(path.read_text())
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not [c for c in called if c.startswith(WRITE_CALLS)]


def test_loop_uses_only_execute_from_core_actions():
    """The executor may import core.actions, but only to call execute (and read get_state)."""
    import ast
    tree = ast.parse((ROOT / "agents" / EXECUTOR).read_text())
    used = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "core.actions"
            for a in n.names}
    assert used == {"execute", "get_state", "acquire_loop_lease"}
