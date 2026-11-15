"""Guardrail tests for core/actions.py. No cluster, AWS or Postgres needed:
the cluster state is faked, the database is in-memory SQLite, S3 is stubbed.

Run:  .venv/bin/python -m pytest -q
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import actions
from core.db import Action, init_db

STATE = {"replicas_spec": 3, "replicas_available": 3, "image": "x/web:v1", "revision": "2",
         "asg_desired": 1, "asg_instances": ["i-1"], "asg_former_instances": ["i-old"]}


@pytest.fixture(autouse=True)
def fake_world(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(actions, "SESSION_FACTORY", factory)
    monkeypatch.setattr(actions, "get_state", lambda: dict(STATE))
    monkeypatch.setattr(actions, "audit_to_s3", lambda row: f"actions/test/{row.id}.json")
    calls = []
    monkeypatch.setattr(actions, "OPERATIONS",
                        {name: (lambda p, s, n=name: calls.append(n) or f"ran {n}")
                         for name in actions.ALLOWED_ACTIONS})
    return {"factory": factory, "calls": calls}


def run(action, params=None, **kw):
    kw.setdefault("mode", "autonomous")
    kw.setdefault("dry_run", False)
    return actions.execute(action, params, **kw)


# ---------- guardrails ----------

@pytest.mark.parametrize("replicas", [0, 11, 20, -1])
def test_scale_pods_outside_limits_rejected(replicas, fake_world):
    result = run("scale_pods", {"replicas": replicas})
    assert result.status == "rejected" and "outside guardrail" in result.message
    assert fake_world["calls"] == []


@pytest.mark.parametrize("replicas", [1, 4, 10])
def test_scale_pods_inside_limits_runs(replicas, fake_world):
    assert run("scale_pods", {"replicas": replicas}).status == "success"
    assert fake_world["calls"] == ["scale_pods"]


@pytest.mark.parametrize("params", [{}, {"replicas": "4"}, {"replicas": 4.5}, {"replicas": True},
                                    {"replicas": 4, "force": 1}])
def test_bad_parameters_rejected(params):
    assert run("scale_pods", params).status == "rejected"


def test_unknown_action_rejected(fake_world):
    result = run("delete_namespace", {})
    assert result.status == "rejected" and "unknown action" in result.message
    assert fake_world["calls"] == []


@pytest.mark.parametrize("desired,delta,ok", [(1, 1, True), (2, 1, False), (0, -1, False),
                                              (1, -1, True), (1, 2, False), (1, 0, False)])
def test_scale_nodes_limits(monkeypatch, desired, delta, ok):
    monkeypatch.setattr(actions, "get_state", lambda: {**STATE, "asg_desired": desired})
    assert (run("scale_nodes", {"delta": delta}).status == "success") is ok


@pytest.mark.parametrize("params,ok", [
    ({"instance_id": "i-1"}, True),               # a capstone-workers instance
    ({"instance_id": "i-old"}, True),             # terminated by the ASG already: cleanup only
    ({"instance_id": "i-0server"}, False),        # not in the ASG (e.g. the k3s server)
    ({"instance_id": "web-1"}, False),            # not an instance id
    ({"instance_id": 5}, False),
    ({}, False),                                  # instance_id is required
    ({"instance_id": "i-1", "delta": 1}, False),  # unknown parameter
])
def test_replace_node_guardrails(params, ok, fake_world):
    assert (run("replace_node", params).status == "success") is ok
    assert fake_world["calls"] == (["replace_node"] if ok else [])


@pytest.mark.parametrize("params,ok", [
    ({"delta": -1, "instance_id": "i-1"}, True),        # remove exactly this worker
    ({"delta": -1, "instance_id": "i-other"}, False),   # not in the ASG
    ({"delta": -1, "instance_id": "i-old"}, False),     # already gone: cannot scale it down
    ({"delta": 1, "instance_id": "i-1"}, False),        # target only makes sense for -1
])
def test_scale_nodes_target_instance(params, ok):
    assert (run("scale_nodes", params).status == "success") is ok


def test_replace_node_obeys_cooldown_and_dry_run(fake_world):
    assert run("replace_node", {"instance_id": "i-1"}, dry_run=True).status == "dry_run"
    add_past_action(fake_world["factory"], 30, action="scale_pods")
    result = run("replace_node", {"instance_id": "i-1"})
    assert result.status == "rejected" and "cooldown" in result.message
    assert fake_world["calls"] == []


def test_replace_node_is_audited(fake_world):
    run("replace_node", {"instance_id": "i-1"})
    with fake_world["factory"]() as s:
        row = s.query(Action).one()
    assert row.action == "replace_node" and row.s3_key and row.params == {"instance_id": "i-1"}


@pytest.mark.parametrize("pod,ok", [(None, True), ("web-abc-123", True), ("postgres-0", False),
                                    ("mon-grafana-1", False)])
def test_restart_pod_only_web_pods(pod, ok):
    params = {} if pod is None else {"pod": pod}
    assert (run("restart_pod", params).status == "success") is ok


# ---------- mode ----------

@pytest.mark.parametrize("mode", ["manual", "recommend"])
def test_agent_only_recommends_outside_autonomous(mode, fake_world):
    result = run("scale_pods", {"replicas": 4}, requested_by="agent", mode=mode)
    assert result.status == "recommended"
    assert fake_world["calls"] == []


def test_agent_acts_in_autonomous(fake_world):
    assert run("scale_pods", {"replicas": 4}, requested_by="agent", mode="autonomous").status == "success"


def test_guardrail_beats_mode(fake_world):
    assert run("scale_pods", {"replicas": 20}, requested_by="agent", mode="recommend").status == "rejected"


# ---------- cooldown ----------

def add_past_action(factory, seconds_ago, **fields):
    row = dict(action="scale_pods", params={}, requested_by="human", mode="autonomous",
               dry_run=False, status="success")
    row.update(fields)
    with factory() as s:
        s.add(Action(ts=datetime.now(timezone.utc) - timedelta(seconds=seconds_ago), **row))
        s.commit()


def test_cooldown_blocks_second_change(fake_world):
    add_past_action(fake_world["factory"], 30)
    result = run("scale_pods", {"replicas": 4})
    assert result.status == "rejected" and "cooldown" in result.message


def test_cooldown_expires(fake_world):
    add_past_action(fake_world["factory"], 130)
    assert run("scale_pods", {"replicas": 4}).status == "success"


@pytest.mark.parametrize("fields", [{"dry_run": True}, {"status": "rejected"}, {"action": "wait"}])
def test_cooldown_ignores_non_changes(fake_world, fields):
    add_past_action(fake_world["factory"], 10, **fields)
    assert run("scale_pods", {"replicas": 4}).status == "success"


def test_wait_ignores_cooldown(fake_world):
    add_past_action(fake_world["factory"], 10)
    assert run("wait").status == "success"


# ---------- dry run and audit ----------

def test_dry_run_changes_nothing(fake_world):
    result = run("scale_pods", {"replicas": 4}, dry_run=True)
    assert result.status == "dry_run" and fake_world["calls"] == []


def test_every_request_is_stored(fake_world):
    run("scale_pods", {"replicas": 4})
    run("scale_pods", {"replicas": 99})
    run("scale_pods", {"replicas": 5}, requested_by="agent", mode="recommend")
    with fake_world["factory"]() as s:
        rows = s.query(Action).order_by(Action.id).all()
    assert [r.status for r in rows] == ["success", "rejected", "recommended"]
    assert all(r.s3_key for r in rows)
