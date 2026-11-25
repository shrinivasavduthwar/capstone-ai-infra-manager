"""backend/main.py (Day 7): auth, every read endpoint the dashboard uses, and the WebSocket event
stream. SQLite in memory; no cluster, AWS or LLM."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend import auth, main
from core.config import settings
from core.db import Action, AgentReportRow, DecisionRow, LoopPass, Metric, OpenFailure, init_db

NOW = datetime.now(timezone.utc)


@pytest.fixture
def api(monkeypatch, tmp_path):
    # A file database with one connection per thread (NullPool). The in-memory StaticPool shared ONE sqlite
    # connection between the test thread and the WebSocket poll thread (asyncio.to_thread); when both used it at
    # the same moment the poll could fail, the stream stopped and receive_json() waited forever (flaky hang, 2026-11-25).
    engine = create_engine(f"sqlite:///{tmp_path / 'api.db'}", connect_args={"check_same_thread": False, "timeout": 30},
                           poolclass=NullPool)
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SESSION_FACTORY", factory)
    monkeypatch.setenv("JWT_SECRET", "test-only-secret-not-used-anywhere-else-0123456789")
    monkeypatch.setattr(settings, "api_ws_poll_seconds", 0.05)
    auth.add_user("viewer1", "correct horse", "viewer", factory)
    with factory() as s:
        d = DecisionRow(ts=NOW, action="scale_pods", params={"replicas": 4}, reasons=["demand 150 req/s"],
                        policy="hybrid_p1", mode="autonomous")
        s.add(d)
        s.flush()
        s.add_all([
            Metric(ts=NOW, request_rate=150.0, p95_latency=0.12, replicas=3, extra={}),
            Action(ts=NOW, decision_id=d.id, action="scale_pods", params={"replicas": 4}, requested_by="agent",
                   mode="autonomous", dry_run=False, status="success", message="ok", s3_key="actions/x.json"),
            Action(ts=NOW - timedelta(minutes=10), action="scale_nodes", params={"delta": 1}, requested_by="agent",
                   mode="autonomous", dry_run=False, status="pending", message="started"),
            AgentReportRow(ts=NOW, agent="monitoring", status="normal", confidence=1.0,
                           findings={"forecast": {"usable": True, "rps_peak": 200.0}}),
            AgentReportRow(ts=NOW, agent="security", status="warning", confidence=1.0,
                           findings={"proposals": [], "vetoes": [], "findings": [{"rule": "x"}]}),
            LoopPass(ts=NOW, decision_id=d.id, policy="hybrid_p1", mode="autonomous", pass_ms=900.0, decide_ms=12.5,
                     summary={"policy": "hybrid_p1", "timings": {"decision": 12.5, "pass_ms": 900.0},
                              "scaling": {"trigger": "forecast", "proactive": True}}),
            OpenFailure(type="crash_loop", target="web-1", first_seen=NOW.isoformat(), seen_count=2, finding={}),
        ])
        s.commit()
    return TestClient(main.app), factory


def token(client, pw="correct horse"):
    r = client.post("/api/auth/login", json={"username": "viewer1", "password": pw})
    return r


def H(client):
    return {"Authorization": f"Bearer {token(client).json()['token']}"}


def test_login_and_auth_required(api):
    client, _ = api
    assert client.get("/api/health").json()["ok"] is True                  # no auth
    assert token(client, "wrong").status_code == 401
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/overview", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/me", headers=H(client)).json() == {"username": "viewer1", "role": "viewer"}


def test_read_endpoints(api):
    client, _ = api
    h = H(client)
    ov = client.get("/api/overview", headers=h).json()
    assert ov["metrics"]["request_rate"] == 150.0 and ov["decision"]["policy"] == "hybrid_p1"
    assert ov["policy"] == "hybrid_p1" and ov["timings"]["decision"] == 12.5 and ov["open_failures"] == 1
    assert ov["pending_actions"] == 1 and ov["agents"]["security"]["status"] == "warning"
    assert [m["request_rate"] for m in client.get("/api/metrics?minutes=5", headers=h).json()] == [150.0]
    [p] = client.get("/api/passes", headers=h).json()
    assert p["summary"]["scaling"]["proactive"] is True
    d = client.get(f"/api/decisions/{p['decision_id']}", headers=h).json()
    assert d["actions"][0]["status"] == "success" and d["actions"][0]["s3_key"] == "actions/x.json"
    assert [a["status"] for a in client.get("/api/actions", headers=h).json()] == ["pending", "success"]
    assert [a["action"] for a in client.get("/api/actions/pending?older_than_s=300", headers=h).json()] == ["scale_nodes"]
    assert client.get("/api/forecast", headers=h).json()["forecast"]["rps_peak"] == 200.0
    assert client.get("/api/security", headers=h).json()["status"] == "warning"
    assert client.get("/api/failures/open", headers=h).json()[0]["type"] == "crash_loop"
    lat = client.get("/api/latency", headers=h).json()
    assert lat["decision_ms"]["p50"] == 12.5 and lat["pass_ms"]["max"] == 900.0
    rp = client.get("/api/replay", params={"start": (NOW - timedelta(hours=1)).isoformat()}, headers=h).json()
    assert len(rp["passes"]) == 1 and len(rp["actions"]) == 2
    pol = client.get("/api/policy", headers=h).json()
    assert pol["decision_policy"] == settings.decision_policy and pol["llm_chain"][-1] == "offline"
    assert client.get("/api/passes/999", headers=h).status_code == 404


def test_websocket_pushes_new_rows_and_action_updates(api):
    client, factory = api
    tok = token(client).json()["token"]
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/events?token=bad") as ws:
            ws.receive_json()
    with client.websocket_connect(f"/ws/events?token={tok}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["cursors"]["metrics"] >= 1
        with factory() as s:
            s.add(Metric(ts=datetime.now(timezone.utc), request_rate=160.0, extra={}))
            a = Action(ts=datetime.now(timezone.utc), action="scale_pods", params={"replicas": 5}, requested_by="agent",
                       mode="autonomous", dry_run=False, status="pending", message="started")
            s.add(a)
            s.commit()
            aid = a.id
        got = [ws.receive_json(), ws.receive_json()]
        assert {e["type"] for e in got} == {"metrics", "action"}
        with factory() as s:
            s.get(Action, aid).status = "success"
            s.commit()
        upd = ws.receive_json()
        assert upd["type"] == "action_update" and upd["data"]["status"] == "success"


def test_llm_plan_is_never_applied(api, monkeypatch):
    client, _ = api
    from backend import llm
    monkeypatch.setattr(llm, "plan_command", lambda text: {"plan": {"tasks": []}, "source": "offline"})
    r = client.post("/api/llm/plan", json={"text": "scale to 4 pods"}, headers=H(client)).json()
    assert "nothing is applied" in r["note"]


def test_backend_never_imports_core_actions():
    import ast
    tree = ast.parse(open(main.__file__).read())
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
           {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert "core.actions" not in mods


def test_replay_sessions_group_passes_by_gap(api):
    client, factory = api
    with factory() as s:      # a second run 2 h earlier: two sessions, newest first
        for k in range(3):
            s.add(LoopPass(ts=NOW - timedelta(hours=2) + timedelta(seconds=30 * k), policy="rules_v2",
                           mode="recommend", pass_ms=1.0, decide_ms=1.0, summary={}))
        s.commit()
    r = client.get("/api/replay/sessions", headers=H(client)).json()
    assert [x["passes"] for x in r] == [1, 3]
    assert r[0]["policies"] == ["hybrid_p1"] and r[0]["actions"] == 1
    assert r[1]["modes"] == ["recommend"] and r[1]["actions"] == 0


def test_operator_role_is_accepted_and_unknown_roles_are_not(api):
    client, factory = api
    auth.add_user("op1", "operator pass", "operator", factory)
    r = client.post("/api/auth/login", json={"username": "op1", "password": "operator pass"}).json()
    assert r["user"] == {"username": "op1", "role": "operator"}
    with pytest.raises(ValueError):
        auth.add_user("x", "long enough", "root", factory)
