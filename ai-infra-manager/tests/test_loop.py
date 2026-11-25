"""The LangGraph loop end to end with fake collectors and the REAL core.actions.execute
(fake cluster operations, in-memory SQLite shared by the loop and actions.py, S3 stubbed)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agents import loop as loop_mod
from core import actions
from core.db import Action, AgentReportRow, DecisionRow, KnownGood, OpenFailure, init_db

FIX = Path(__file__).parent / "fixtures"
COST = json.loads((FIX / "cost_obs_live.json").read_text())
SECURITY = json.loads((FIX / "security_obs_live.json").read_text())
SNAPSHOT = json.loads((FIX / "snapshot_live_normal.json").read_text())


def obs(name):
    o = json.loads((FIX / f"obs_{name}.json").read_text())
    return o, datetime.fromisoformat(o["observed_at"])


class World:
    """Mutable fake world: tests change demand / state between passes."""
    def __init__(self, observation="live_normal"):
        self.observation, self.now = obs(observation)
        self.demand = {"rps_1m": 30.0, "rps_5m": 31.0, "p95": 0.10, "cpu_util": 0.7,
                       "replicas_available": 4, "error_rate_5xx": 0.0}
        self.state = {"replicas_spec": 4, "replicas_available": 4, "image": "x/web:v1", "asg_desired": 1,
                      "workers_ready": 1, "web_node_selector": None}
        self.cost = json.loads(json.dumps(COST))
        self.security = json.loads(json.dumps(SECURITY))
        self.security_error = False
        self.known_good = ["shrinivas02/web:v1"]      # images that passed verification (rollback targets)

    def collectors(self):
        def sec():
            if self.security_error:
                raise RuntimeError("AWS unreachable")
            return self.security
        return {"snapshot": lambda: SNAPSHOT, "observation": lambda: self.observation,
                "demand": lambda snap: dict(self.demand), "state": lambda snap: dict(self.state),
                "cost": lambda: self.cost, "security": sec}


@pytest.fixture
def env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    world = World()
    with factory() as s:
        for img in world.known_good:
            s.add(KnownGood(image=img))
        s.commit()
    calls = []
    monkeypatch.setattr(actions, "SESSION_FACTORY", factory)
    monkeypatch.setattr(actions, "get_state", lambda action=None: {
        "replicas_spec": world.state["replicas_spec"], "replicas_available": world.state["replicas_available"],
        "image": world.state["image"], "revision": "2", "asg_desired": 1, "asg_instances": ["i-035bda9bdbcd225e6"],
        "asg_former_instances": [], "blocklist": None, "protected_cidrs": [], "known_good": list(world.known_good)})
    monkeypatch.setattr(actions, "audit_to_s3", lambda row: f"actions/test/{row.id}.json")
    monkeypatch.setattr(actions, "OPERATIONS", {n: (lambda p, s, n=n: calls.append((n, p)) or f"ran {n}")
                                                 for n in actions.ALLOWED_ACTIONS})

    def make(mode="recommend", dry_run=False, policy="rules"):   # existing tests: the Day 4 capacity model
        clock = {"t": world.now}
        lp = loop_mod.Loop(collectors=world.collectors(), execute=actions.execute, session_factory=factory,
                           mode=mode, dry_run=dry_run, out_path=str(tmp_path / "loop.jsonl"), clock=lambda: clock["t"],
                           policy=policy)
        return lp, clock
    return {"world": world, "factory": factory, "calls": calls, "make": make, "out": tmp_path / "loop.jsonl"}


def rows(env, model):
    with env["factory"]() as s:
        return s.query(model).all()


def test_one_pass_recommend_mode_stores_everything_and_changes_nothing(env):
    w = env["world"]
    w.cost["demand"].update(replicas_spec=4, request_rate_max_window=30.0, p95_max_window=0.1, window_complete=True)
    lp, _ = env["make"]("recommend")
    st = lp.run_once()
    d = st["decision"]
    assert d.action == "scale_pods" and d.params == {"replicas": 2} and d.mode == "recommend"
    assert st["action"]["status"] == "recommended"
    assert env["calls"] == []                                      # nothing executed
    [action] = rows(env, Action)
    assert action.decision_id == st["decision_id"] and action.requested_by == "agent"
    assert {r.agent for r in rows(env, AgentReportRow)} == {"monitoring", "failure", "cost", "security",
                                                             "recovery", "decision"}
    assert len(rows(env, DecisionRow)) == 1
    line = json.loads(env["out"].read_text().splitlines()[0])
    assert line["decision"]["action"] == "scale_pods" and line["action"]["status"] == "recommended"
    assert line["cost"]["usd_per_hour"] > 0 and line["security"]["posture_status"] == "critical"


def test_wait_is_not_sent_to_actions(env):
    env["world"].cost["demand"]["window_complete"] = False         # no cost proposal; calm demand
    lp, _ = env["make"]("recommend")
    st = lp.run_once()
    assert st["decision"].action == "wait" and st["action"] is None


def test_autonomous_rollback_is_not_reproposed_on_the_next_pass(env):
    w = env["world"]
    w.observation, now = obs("crash_loop_new_image")
    w.state["image"] = "shrinivas02/web:v2-broken"
    lp, clock = env["make"]("autonomous")
    clock["t"] = now
    assert lp.run_once()["action"]["status"] == "success"
    clock["t"] = now + timedelta(seconds=30)
    st = lp.run_once()                                   # same open finding, same observation
    assert st["decision"].action != "rollback"
    rec = next(c for c in st["details"]["considered"] if c["action"] == "rollback")
    assert "already executed" in rec["why_not"]
    assert [c[0] for c in env["calls"]].count("rollback") == 1


def test_crash_loop_is_persisted_and_rollback_recommended(env):
    w = env["world"]
    w.observation, now = obs("crash_loop_new_image")
    lp, clock = env["make"]("recommend")
    clock["t"] = now
    st = lp.run_once()
    assert st["decision"].action == "rollback"
    assert [r.type for r in rows(env, OpenFailure)] == ["crash_loop"]
    assert env["calls"] == []


def test_autonomous_runs_then_verifier_reverts_when_clearly_worse(env):
    w = env["world"]
    w.cost["demand"].update(replicas_spec=4, request_rate_max_window=30.0, p95_max_window=0.1, window_complete=True)
    lp, clock = env["make"]("autonomous")
    st = lp.run_once()
    assert st["action"]["status"] == "success" and env["calls"] == [("scale_pods", {"replicas": 2})]
    # 30 s later: not verified yet
    clock["t"] += timedelta(seconds=30)
    w.state.update(replicas_spec=2, replicas_available=2)
    w.cost["demand"]["window_complete"] = False
    assert lp.run_once()["verification"] == []
    # 65 s after the action: p95 0.10 -> 0.45 s (above the SLA, >= 1.5x) -> revert to 4
    clock["t"] += timedelta(seconds=35)
    w.demand.update(p95=0.45, replicas_available=2)
    st = lp.run_once()
    [event] = st["verification"]
    assert event["worse"] and event["revert"]["status"] == "success"
    assert env["calls"][-1] == ("scale_pods", {"replicas": 4})
    by_id = {r.id: r for r in rows(env, Action)}
    original = by_id[event["action_id"]]
    assert original.status == "rolled_back" and original.verified
    revert = by_id[event["revert"]["id"]]
    assert revert.requested_by == "verifier"


def test_verifier_never_reverts_a_scale_up(env):
    w = env["world"]
    w.state.update(replicas_spec=2, replicas_available=2)
    w.demand.update(rps_1m=140.0, rps_5m=120.0, p95=0.45, replicas_available=2)   # SLA broken -> up at once
    w.cost["demand"]["window_complete"] = False
    lp, clock = env["make"]("autonomous")
    st = lp.run_once()
    assert st["decision"].action == "scale_pods" and st["decision"].params["replicas"] > 2
    clock["t"] += timedelta(seconds=61)
    w.state.update(replicas_spec=st["decision"].params["replicas"], replicas_available=2)
    w.demand.update(rps_1m=200.0, p95=0.9)                                          # load kept rising
    [event] = lp.run_once()["verification"]
    assert event["worse"] and "not reverted" in event["revert"] and "140.0 -> 200.0" in event["revert"]
    assert [c for c in env["calls"] if c[0] == "scale_pods"] == [("scale_pods", st["decision"].params)]


def test_verifier_keeps_a_good_change(env):
    w = env["world"]
    w.cost["demand"].update(replicas_spec=4, request_rate_max_window=30.0, p95_max_window=0.1, window_complete=True)
    lp, clock = env["make"]("autonomous")
    st = lp.run_once()
    clock["t"] += timedelta(seconds=61)
    w.state.update(replicas_spec=2, replicas_available=2)
    w.demand.update(p95=0.11, replicas_available=2)
    w.cost["demand"]["window_complete"] = False
    [event] = lp.run_once()["verification"]
    assert event["worse"] == [] and "revert" not in event
    original = next(r for r in rows(env, Action) if r.id == st["action"]["id"])
    assert original.verified and original.status == "success"


def test_dry_run_autonomous_changes_nothing(env):
    w = env["world"]
    w.cost["demand"].update(replicas_spec=4, request_rate_max_window=30.0, p95_max_window=0.1, window_complete=True)
    lp, _ = env["make"]("autonomous", dry_run=True)
    st = lp.run_once()
    assert st["action"]["status"] == "dry_run" and env["calls"] == [] and lp.pending == []


def test_collector_failure_does_not_stop_the_pass(env):
    env["world"].security_error = True
    lp, _ = env["make"]("recommend")
    st = lp.run_once()
    assert "security_obs" in st["errors"] and st["security"].confidence == 0.0
    assert st["decision"] is not None


def test_cli_refuses_autonomous_without_confirmation():
    with pytest.raises(SystemExit) as e:
        loop_mod.main(["--mode", "autonomous", "--once"])
    assert "allow-autonomous" in str(e.value)


class FakeClock:
    def __init__(self, pass_seconds):
        self.t, self.pass_seconds = 1000.0, pass_seconds

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class CountingLoop:
    mode, dry_run = "recommend", False

    def __init__(self, clock):
        self.clock, self.starts = clock, []

    def run_once(self):
        self.starts.append(self.clock.t)
        self.clock.t += self.clock.pass_seconds
        return {}


@pytest.mark.parametrize("pass_seconds", [10.0, 25.0, 45.0])
def test_run_never_starts_a_pass_after_the_time_limit(pass_seconds, capsys):
    clock = FakeClock(pass_seconds)
    lp = CountingLoop(clock)
    end = clock.t + 60 * 60
    passes = loop_mod.run(lp, 30.0, end, now=clock.now, sleep=clock.sleep, report=lambda st, s: None)
    assert passes == len(lp.starts) and all(s < end for s in lp.starts)
    assert clock.t < end + pass_seconds                    # ends within one pass of the limit
    out = capsys.readouterr().out
    assert "loop start pid=" in out and "reason=time limit" in out


def test_run_once_stops_after_one_pass(capsys):
    clock = FakeClock(5.0)
    assert loop_mod.run(CountingLoop(clock), 30.0, once=True, now=clock.now, sleep=clock.sleep,
                        report=lambda st, s: None) == 1
    assert "reason=once" in capsys.readouterr().out


def test_worse_rules():
    w = loop_mod.Loop.worse
    assert w({"p95": 0.1}, {"p95": 0.45}, {}) and not w({"p95": 0.25}, {"p95": 0.32}, {})
    assert w({}, {"replicas_available": 2}, {"replicas_spec": 3})
    assert w({"error_rate_5xx": 0.0}, {"error_rate_5xx": 2.0}, {})


def test_pass_is_recorded_for_replay_with_latency(env):
    """Day 7: every pass leaves a loop_passes row (the --out JSON + timings) and a metrics row."""
    from core.db import LoopPass, Metric
    w = env["world"]
    w.cost["demand"].update(replicas_spec=4, request_rate_max_window=30.0, p95_max_window=0.1, window_complete=True)
    lp, _ = env["make"]("recommend", policy="rules_v2")
    st = lp.run_once()
    t = st["timings"]
    assert {"collect", "decision", "execute", "verify", "log"} <= set(t) and t["decision"] >= 0
    [p] = rows(env, LoopPass)
    assert p.decision_id == st["decision_id"] and p.policy == "rules_v2" and p.decide_ms == t["decision"]
    assert p.pass_ms == p.summary["timings"]["pass_ms"] > 0 and p.summary["policy"] == "rules_v2"
    assert p.summary["scaling"]["action"] in ("wait", "scale_pods", "scale_nodes")
    # rules_v2 owns scale-down: the cost agent's over-provisioned proposal is recorded, not used
    assert st["decision"].action != "scale_pods" or st["decision"].params != {"replicas": 2}
    [m] = rows(env, Metric)
    assert m.request_rate == SNAPSHOT.get("request_rate") and m.p95_latency == SNAPSHOT.get("p95_latency")
