"""Guardrail tests for core/actions.py. No cluster, AWS or Postgres needed:
the cluster state is faked, the database is in-memory SQLite, S3 is stubbed.

Run:  .venv/bin/python -m pytest -q
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core import actions
from core.db import Action, init_db

STATE = {"replicas_spec": 3, "replicas_available": 3, "image": "x/web:v1", "revision": "2",
         "known_good": ["x/web:v0"],
         "asg_desired": 1, "asg_instances": ["i-1"], "asg_former_instances": ["i-old"]}


@pytest.fixture(autouse=True)
def fake_world(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(actions, "SESSION_FACTORY", factory)
    monkeypatch.setattr(actions, "get_state", lambda action=None: dict(STATE))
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
    monkeypatch.setattr(actions, "get_state", lambda action=None: {**STATE, "asg_desired": desired})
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


# ---------- load-generator node (label capstone/loadgen=true) ----------

LOADGEN = {**STATE, "asg_desired": 2, "asg_instances": ["i-gen", "i-web"], "loadgen_nodes": ["i-gen"]}


@pytest.mark.parametrize("action,params,ok", [
    ("scale_nodes", {"delta": -1, "instance_id": "i-gen"}, False),   # never the load generator
    ("scale_nodes", {"delta": -1, "instance_id": "i-web"}, True),
    ("scale_nodes", {"delta": -1}, True),                            # emptiest WEB worker is chosen
    ("replace_node", {"instance_id": "i-gen"}, False),
    ("replace_node", {"instance_id": "i-web"}, True),
])
def test_loadgen_node_is_never_removed_or_replaced(monkeypatch, action, params, ok, fake_world):
    monkeypatch.setattr(actions, "get_state", lambda action=None: dict(LOADGEN))
    result = run(action, params)
    assert (result.status == "success") is ok
    if not ok:
        assert "load-generator" in result.message and fake_world["calls"] == []


def test_scale_down_refused_when_only_the_loadgen_worker_is_left(monkeypatch, fake_world):
    only_gen = {**LOADGEN, "asg_desired": 1, "asg_instances": ["i-gen"]}
    monkeypatch.setattr(actions, "get_state", lambda action=None: only_gen)
    result = run("scale_nodes", {"delta": -1})
    assert result.status == "rejected" and "no web worker" in result.message


def test_do_scale_nodes_picks_a_web_worker(monkeypatch):
    class Node:
        def __init__(self, name):
            self.metadata = type("M", (), {"name": name})()
    fake_core = type("C", (), {"list_node": lambda self, label_selector: type("L", (), {
        "items": [Node("i-gen"), Node("i-web")]})()})()
    monkeypatch.setattr(actions, "core_api", lambda: fake_core)
    monkeypatch.setattr(actions, "_pods_on", lambda n: [] if n == "i-gen" else ["p1", "p2"])  # gen is emptier
    removed = []
    monkeypatch.setattr(actions, "_remove_worker", lambda node, decrement: removed.append(node) or node)
    actions.do_scale_nodes({"delta": -1}, LOADGEN)
    assert removed == ["i-web"]


def test_replace_node_obeys_cooldown_and_dry_run(fake_world):
    assert run("replace_node", {"instance_id": "i-1"}, dry_run=True).status == "dry_run"
    add_past_action(fake_world["factory"], 30, action="rollback")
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


# Asymmetric cooldowns (core/cooldown.py): STATE has 3 pods, 1 worker.
# (past action, seconds ago, requested action, params, allowed)
ASYM = [
    ("scale_pods", 50, "scale_pods", {"replicas": 5}, True),     # up: 45 s since the last scale_pods
    ("scale_pods", 40, "scale_pods", {"replicas": 5}, False),
    ("scale_nodes", 10, "scale_pods", {"replicas": 5}, True),    # pods follow a new node at once
    ("scale_pods", 200, "scale_pods", {"replicas": 2}, False),   # down: 240 s since any capacity change
    ("scale_nodes", 200, "scale_pods", {"replicas": 2}, False),
    ("scale_pods", 250, "scale_pods", {"replicas": 2}, True),
    ("scale_pods", 10, "scale_nodes", {"delta": 1}, True),       # nodes +1: only scale_nodes counts
    ("scale_nodes", 100, "scale_nodes", {"delta": 1}, False),
    ("scale_nodes", 130, "scale_nodes", {"delta": 1}, True),
    ("scale_pods", 200, "scale_nodes", {"delta": -1}, False),    # nodes -1: like pods down
    ("scale_pods", 30, "replace_node", {"instance_id": "i-1"}, True),   # recovery ignores scaling
    ("scale_nodes", 30, "rollback", {}, True),
    ("restart_pod", 60, "rollback", {}, False),                  # recovery: 120 s among recovery actions
    ("rollback", 30, "scale_pods", {"replicas": 5}, True),       # scaling ignores recovery
]


@pytest.mark.parametrize("past,ago,action,params,ok", ASYM)
def test_asymmetric_cooldowns(past, ago, action, params, ok, monkeypatch, fake_world):
    monkeypatch.setattr(actions, "get_state", lambda action=None: {**STATE, "asg_desired": 1})
    add_past_action(fake_world["factory"], ago, action=past)
    result = run(action, params)
    assert (result.status == "success") is ok, result.message
    if not ok:
        assert result.message.startswith("cooldown (")


# ---------- teardown (finish_overload.sh only) ----------

TWO = {**STATE, "asg_desired": 2, "asg_instances": ["i-a", "i-b"], "loadgen_nodes": []}


def test_teardown_removes_the_second_worker_inside_the_scale_down_cooldown(monkeypatch, fake_world):
    # night3 finish: the 2nd scale_nodes -1, 15 s after the 1st, was refused (nodes_down, 240 s)
    monkeypatch.setattr(actions, "get_state", lambda action=None: dict(TWO))
    add_past_action(fake_world["factory"], 15, action="scale_nodes")
    assert run("scale_nodes", {"delta": -1, "instance_id": "i-b"}).status == "rejected"
    r = run("scale_nodes", {"delta": -1, "instance_id": "i-b"}, requested_by="teardown")
    assert r.status == "success" and r.message.startswith("teardown (cooldown not applied)")
    with fake_world["factory"]() as s:
        assert s.query(Action).order_by(Action.id.desc()).first().requested_by == "teardown"   # audited


@pytest.mark.parametrize("action,params", [("scale_nodes", {"delta": -1}),          # no named worker
                                           ("scale_nodes", {"delta": 1}),
                                           ("scale_pods", {"replicas": 2}),
                                           ("rollback", {})])
def test_teardown_only_removes_a_named_worker(action, params, monkeypatch, fake_world):
    monkeypatch.setattr(actions, "get_state", lambda action=None: dict(TWO))
    r = run(action, params, requested_by="teardown")
    assert r.status == "rejected" and fake_world["calls"] == []


def test_teardown_keeps_the_guardrails(monkeypatch, fake_world):
    monkeypatch.setattr(actions, "get_state", lambda action=None: {**TWO, "loadgen_nodes": ["i-b"]})
    r = run("scale_nodes", {"delta": -1, "instance_id": "i-b"}, requested_by="teardown")
    assert r.status == "rejected" and "load-generator" in r.message      # label not removed yet
    r = run("scale_nodes", {"delta": -1, "instance_id": "i-0server"}, requested_by="teardown")
    assert r.status == "rejected" and "not an instance" in r.message


def test_cli_teardown_flag():
    assert actions._parse_cli(["scale_nodes", "delta=-1", "instance_id=i-b", "--teardown"]) == \
        ("scale_nodes", {"delta": -1, "instance_id": "i-b"}, {"requested_by": "teardown"})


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


# ---------- block_ip (7th action) ----------

ATTACKER = "198.51.100.77"


def block_state(monkeypatch, blocklist=None, protected=()):
    monkeypatch.setattr(actions, "get_state", lambda action=None: {
        **STATE, "blocklist": blocklist, "protected_cidrs": list(protected)})


def iso_in(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def test_block_ip_runs_for_a_public_attacker(monkeypatch, fake_world):
    block_state(monkeypatch)
    r = run("block_ip", {"ip": ATTACKER, "ttl_minutes": 30})
    assert r.status == "success" and fake_world["calls"] == ["block_ip"]


@pytest.mark.parametrize("ip", ["10.42.0.7", "172.31.37.28", "192.168.1.5", "127.0.0.1", "169.254.1.1",
                                "100.64.0.1", "49.36.32.76", "106.192.221.168", "::1", "not-an-ip", 12345])
def test_block_ip_never_blocks_protected_or_invalid(monkeypatch, ip, fake_world):
    block_state(monkeypatch)
    r = run("block_ip", {"ip": ip, "ttl_minutes": 30})
    assert r.status == "rejected" and fake_world["calls"] == []


def test_block_ip_respects_live_security_group_ranges(monkeypatch):
    block_state(monkeypatch, protected=["203.0.113.0/24", "43.204.183.171/32"])
    assert run("block_ip", {"ip": "203.0.113.9", "ttl_minutes": 5}).status == "rejected"
    assert run("block_ip", {"ip": "43.204.183.171", "ttl_minutes": 5}).status == "rejected"   # server EIP


@pytest.mark.parametrize("ttl", [0, 61, -5, "30", 30.5])
def test_block_ip_ttl_limits(monkeypatch, ttl):
    block_state(monkeypatch)
    r = run("block_ip", {"ip": ATTACKER, "ttl_minutes": ttl})
    assert r.status == "rejected"


def test_block_ip_already_blocked_and_full(monkeypatch):
    block_state(monkeypatch, blocklist={ATTACKER: iso_in(10)})
    assert "already blocked" in run("block_ip", {"ip": ATTACKER, "ttl_minutes": 5}).message
    full = {f"198.51.100.{i}": iso_in(10) for i in range(1, 21)}
    block_state(monkeypatch, blocklist=full)
    assert "blocklist full" in run("block_ip", {"ip": "203.0.113.200", "ttl_minutes": 5}).message


def test_expired_entries_do_not_count(monkeypatch):
    old = {f"198.51.100.{i}": iso_in(-1) for i in range(1, 21)} | {ATTACKER: iso_in(-5)}
    block_state(monkeypatch, blocklist=old)
    assert run("block_ip", {"ip": ATTACKER, "ttl_minutes": 5}).status == "success"


def test_block_ip_has_its_own_cooldown_and_does_not_delay_scaling(monkeypatch):
    block_state(monkeypatch)
    assert run("block_ip", {"ip": ATTACKER, "ttl_minutes": 5}).status == "success"
    second = run("block_ip", {"ip": "198.51.100.78", "ttl_minutes": 5})
    assert second.status == "rejected" and "cooldown" in second.message
    assert run("scale_pods", {"replicas": 4}).status == "success"          # not blocked by block_ip
    assert run("block_ip", {"ip": "198.51.100.78", "ttl_minutes": 5}).status == "rejected"


def test_block_ip_recommend_mode_is_not_executed(monkeypatch, fake_world):
    block_state(monkeypatch)
    r = run("block_ip", {"ip": ATTACKER, "ttl_minutes": 30}, requested_by="agent", mode="recommend")
    assert r.status == "recommended" and fake_world["calls"] == []


def test_do_block_ip_writes_configmap_and_prunes(monkeypatch):
    written = {}

    class FakeCore:
        def create_namespaced_config_map(self, ns, body):
            written.update(op="create", body=body)

        def replace_namespaced_config_map(self, name, ns, body):
            written.update(op="replace", body=body)

    monkeypatch.setattr(actions, "core_api", lambda: FakeCore())
    msg = actions.do_block_ip({"ip": ATTACKER, "ttl_minutes": 30},
                              {"blocklist": {"198.51.100.1": iso_in(-1), "198.51.100.2": iso_in(10)}})
    entries = json.loads(written["body"].data["blocked.json"])["entries"]
    assert written["op"] == "replace" and set(entries) == {"198.51.100.2", ATTACKER}
    assert "1 expired pruned" in msg
    actions.do_block_ip({"ip": ATTACKER, "ttl_minutes": 5}, {"blocklist": None})
    assert written["op"] == "create"


def test_nothing_runs_when_the_audit_db_is_down(monkeypatch, fake_world):
    """Night 4 finish: Postgres was down, a teardown terminated a worker, then the commit failed (no audit)."""
    dead = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/none", connect_args={"connect_timeout": 1})
    monkeypatch.setattr(actions, "SESSION_FACTORY", sessionmaker(bind=dead))
    r = run("scale_nodes", {"delta": -1, "instance_id": "i-1"}, requested_by="teardown")
    assert r.status == "failed" and "audit database unreachable" in r.message and r.action_id is None
    assert fake_world["calls"] == []


# ---------- write-ahead audit (Day 7) ----------

@pytest.fixture
def s3_log(monkeypatch):
    log = []
    monkeypatch.setattr(actions, "audit_to_s3",
                        lambda row: log.append((row.id, row.status)) or f"actions/test/{row.id}.json")
    return log


def test_pending_row_and_s3_written_before_the_operation(monkeypatch, fake_world, s3_log):
    seen = {}

    def op(params, state):                      # what an observer sees while the change is running
        with fake_world["factory"]() as s:
            seen["db"] = [(r.id, r.status) for r in s.query(Action).all()]
        seen["s3"] = list(s3_log)
        return "scaled"
    monkeypatch.setitem(actions.OPERATIONS, "scale_pods", op)
    r = run("scale_pods", {"replicas": 4})
    assert seen["db"] == [(r.action_id, "pending")] and seen["s3"] == [(r.action_id, "pending")]
    assert r.status == "success" and s3_log == [(r.action_id, "pending"), (r.action_id, "success")]
    with fake_world["factory"]() as s:
        row = s.get(Action, r.action_id)
        assert row.status == "success" and row.message == "scaled" and row.s3_key == f"actions/test/{r.action_id}.json"


def test_crash_mid_action_leaves_the_pending_trace(monkeypatch, fake_world, s3_log):
    """A hard crash (kill -9) cannot run any code: what is left is exactly the write-ahead row."""
    class HardCrash(BaseException):
        pass

    def op(params, state):
        raise HardCrash()
    monkeypatch.setitem(actions.OPERATIONS, "scale_pods", op)
    monkeypatch.setattr(actions, "_finish", lambda session, row: None)       # nothing runs after a kill
    with pytest.raises(HardCrash):
        run("scale_pods", {"replicas": 4})
    with fake_world["factory"]() as s:
        rows = s.query(Action).all()
        assert [r.status for r in rows] == ["pending"] and rows[0].s3_key
    assert s3_log == [(rows[0].id, "pending")]
    assert [p["action"] for p in actions.stale_pending(older_than_s=0)] == ["scale_pods"]


def test_interrupt_mid_action_is_recorded(monkeypatch, fake_world, s3_log):
    def op(params, state):
        raise KeyboardInterrupt()
    monkeypatch.setitem(actions.OPERATIONS, "scale_pods", op)
    with pytest.raises(KeyboardInterrupt):
        run("scale_pods", {"replicas": 4})
    with fake_world["factory"]() as s:
        row = s.query(Action).one()
        assert row.status == "failed" and "interrupted during scale_pods" in row.message
    assert [st for _, st in s3_log] == ["pending", "failed"]


def test_write_ahead_s3_failure_means_nothing_done(monkeypatch, fake_world):
    def boom(row):
        raise RuntimeError("s3 down")
    monkeypatch.setattr(actions, "audit_to_s3", boom)
    r = run("scale_pods", {"replicas": 4})
    assert r.status == "failed" and "write-ahead audit failed, nothing done" in r.message
    assert fake_world["calls"] == []


def test_refusals_and_dry_runs_write_no_pending(fake_world, s3_log):
    assert run("scale_pods", {"replicas": 99}).status == "rejected"
    assert run("scale_pods", {"replicas": 4}, dry_run=True).status == "dry_run"
    assert [st for _, st in s3_log] == ["rejected", "dry_run"]


def test_pending_counts_for_cooldown(fake_world):
    with fake_world["factory"]() as s:
        s.add(Action(ts=datetime.now(timezone.utc), action="scale_pods", params={"replicas": 4},
                     requested_by="agent", mode="autonomous", dry_run=False, status="pending", message=""))
        s.commit()
    r = run("scale_pods", {"replicas": 5})
    assert r.status == "rejected" and "cooldown" in r.message
