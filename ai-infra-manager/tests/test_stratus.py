"""Stratus dashboard backend: sentence template, outcome judging, capacity math, cost math, the What-If
module's isolation from core.actions, role enforcement on every state-changing endpoint, and the main routes.
SQLite in memory; no cluster, Prometheus, AWS or LLM."""
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from backend import auth, main
from backend.stratus import capacity, cost, events as E, explain as ex, router as R
from core.config import settings
from core.db import Action, DecisionRow, InfraEvent, LoopPass, init_db

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
SLA = 300


def summary(action="scale_pods", params=None, trigger="rules_v2", source="hybrid_p1", rps=120.0, p95=0.15,
            spec=3, ready=3, workers=0, reasons=None, forecast=None, failures=None, mode="autonomous"):
    params = params or {"replicas": 4}
    return {"time": NOW.isoformat(),
            "demand": {"rps_1m": rps, "rps_5m": None if rps is None else rps - 5, "p95": p95, "error_rate_5xx": 0.0, "replicas_available": ready},
            "state": {"replicas_spec": spec, "replicas_available": ready, "workers_ready": workers, "workers_joining": 0},
            "monitoring": {"status": "normal", "forecast": forecast or {"model": "seasonal_naive", "usable": False,
                                                                        "why": "less than one compressed day of history"}},
            "failures": failures or [],
            "decision": {"id": 7, "action": action, "params": params, "mode": mode,
                         "reasons": reasons or [f"pods {spec} (Ready per node [{ready}, 0]), web workers {workers}"],
                         "considered": [{"source": source, "action": action, "params": params, "why_not": None}]},
            "scaling": {"action": action, "trigger": trigger} if source == "hybrid_p1" else {"action": "wait"},
            "timings": {"collect": 1800.0, "monitoring": 0.1, "failure": 0.1, "cost": 0.2, "security": 0.3,
                        "recovery": 1.0, "decision": 12.0, "execute": 900.0, "verify": 0.1, "pass_ms": 2714.0}}


# ---------------- capacity ----------------

def test_capacity_model_from_csv():
    m = capacity.MODEL
    assert m.per_pod_rps == 52.7                       # median of 44.84, 52.94, 52.44, 56.45
    assert m.slots_per_machine == 4                    # the server saturated at 4 pods
    assert m.saturated_rps == 225.79
    assert any("not measured" in a for a in m.assumptions)


def test_capacity_math():
    assert capacity.capacity_rps(pods_per_node=[3, 0]) == round(3 * 52.7, 1)
    assert capacity.capacity_rps(pods_per_node=[6, 2]) == round((4 + 2) * 52.7, 1)     # slot limit per machine
    assert capacity.capacity_rps(ready_pods=10, ready_machines=2) == round(8 * 52.7, 1)
    assert capacity.capacity_rps(ready_pods=None, ready_machines=None) is None


# ---------------- cost ----------------

def test_cost_math():
    assert cost.worker_usd_per_hour() == 0.0923                          # pilot1's value
    assert abs(cost.worker_usd_formula() - 0.0923) < 0.0001              # same table, formula
    assert cost.server_usd_per_hour() == round(0.10075 + 0.005, 5)
    c = cost.cost_now(2)
    assert c["worker_usd_per_hour"] == round(2 * 0.0923, 4) and c["label"] == "estimate at AWS list price"
    assert cost.cost_now(None) is None


# ---------------- decided by + sentence ----------------

@pytest.mark.parametrize("trigger,label", [("forecast", "Rules v2 + forecast"), ("ppo", "RL policy (PPO)"),
                                           ("twin_safety", "Twin safety override"), ("rules_v2", "Rules v2"),
                                           ("sla", "Rules v2 (SLA rule)")])
def test_decided_by_from_trigger(trigger, label):
    assert ex.decided_by(summary(trigger=trigger))["label"] == label


def test_safety_label_only_for_the_twin_override():
    """'Safety' is reserved for policy_v2's twin safety override; every label is a real component name."""
    assert [k for k, v in ex.DECIDED_BY.items() if "afety" in v] == ["twin_safety"]
    import agents.policy_v2 as pv2
    src = Path(pv2.__file__).read_text()
    for trig in ("forecast", "sla", "rules_v2", "twin_safety", "ppo"):
        assert f'"{trig}"' in src, trig                    # each trigger key exists in the policy code


def test_decided_by_agents_and_missing():
    assert ex.decided_by(summary("block_ip", {"ip": "198.51.100.7", "ttl_minutes": 30}, source="security"))["label"] \
        == "Security agent"
    assert ex.decided_by(summary("rollback", {"to_image": "a:v1"}, source="recovery"))["label"] == "Recovery agent"
    assert ex.decided_by(None)["label"] == "Not recorded"
    assert ex.decided_by(summary(), "human")["label"] == "Operator"


def dec(action="scale_pods", params=None, mode="autonomous"):
    return {"id": 7, "ts": NOW.isoformat(), "action": action, "params": params or {"replicas": 4}, "mode": mode,
            "policy": "hybrid_p1"}


def test_sentence_scale_up_sla_executed():
    s = summary(p95=0.42, trigger="sla", reasons=["pods 3 (Ready per node [3, 0]), web workers 0",
                                                  "rules v2: p95 0.420 s above the SLA: pods -> 4 now"])
    out = ex.explain(dec(), s, {"id": 1, "status": "success", "requested_by": "agent", "message": "scaled web 3 -> 4"}, SLA)
    assert out["sentence"] == ("Added 1 app copy because response time reached 420 ms, above the 300 ms target, so the "
                               "rule runs as many app copies as the ready machines can (4).")
    assert out["decided_by"]["label"] == "Rules v2 (SLA rule)"
    assert out["did"]["text"] == "+1 app copy (3 → 4)"
    assert "Executed" in out["did"]["execution"]


def test_sentence_recommend_mode_says_recommends():
    s = summary(p95=0.42, mode="recommend", trigger="sla", reasons=["rules v2: p95 0.420 s above the SLA: pods -> 4 now"])
    out = ex.explain(dec(mode="recommend"), s, {"id": 1, "status": "recommended", "requested_by": "agent"}, SLA)
    assert out["sentence"].startswith("Recommends adding 1 app copy because")
    assert "not executed (recommend mode)" in out["did"]["execution"]


def test_sentence_forecast_uses_recorded_numbers_only():
    fc = {"model": "seasonal_naive", "usable": True, "trusted": True, "horizon_s": 600, "rps_peak": 140.0,
          "demand_peak_conservative": 128.9, "peak_in_s": 420}
    s = summary("scale_nodes", {"delta": 1}, trigger="forecast", rps=38.9, p95=0.117, spec=4, ready=4, forecast=fc,
                reasons=["pods 4 (Ready per node [4, 0]), web workers 0",
                         "rules v2: planned demand 129 req/s (projected 49, forecast 129) > 60% of the server's 208",
                         "proactive: without the forecast the rules would not scale up now"])
    out = ex.explain(dec("scale_nodes", {"delta": 1}), s, {"id": 2, "status": "success", "requested_by": "agent"}, SLA)
    # the Day 7 22:54 decision: the real rule (60 % of the server's planned 208 req/s), not "close to" capacity
    assert out["sentence"] == ("Added a machine because the forecast expects about 129 req/s within 10 minutes (after "
                               "subtracting its validation error), above the rule's limit of 60% of the server's "
                               "planned 208 req/s (125 req/s).")
    assert out["decided_by"]["key"] == "forecast"
    assert "trusted" in out["predicted"]["text"]


def test_sentence_block_ip_and_rollback():
    s = summary("block_ip", {"ip": "198.51.100.77", "ttl_minutes": 30}, source="security",
                reasons=["brute-force from 198.51.100.77: 300 failed logins in 10 min (app logs, exact), 100% failure ratio"])
    out = ex.explain(dec("block_ip", {"ip": "198.51.100.77", "ttl_minutes": 30}), s,
                     {"id": 3, "status": "success", "requested_by": "agent"}, SLA)
    assert out["sentence"] == ("Blocked 1 address for 30 minutes because it made 300 failed logins in 10 minutes "
                               "(100% of its attempts failed), over the agent's limit of 30 failed logins in 10 "
                               "minutes with at least 50% failing.")
    s = summary("rollback", {"to_image": "shrinivas02/web:v1.1", "from_image": "shrinivas02/web:v2-broken"},
                source="recovery", failures=["critical crash_loop web-5ffb"])
    out = ex.explain(dec("rollback", {"to_image": "shrinivas02/web:v1.1", "from_image": "shrinivas02/web:v2-broken"}), s,
                     {"id": 4, "status": "success", "requested_by": "agent"}, SLA)
    assert out["sentence"] == ("Rolled back to the last version that passed checks (web:v1.1) because an app copy kept "
                               "crashing after the new version web:v2-broken was deployed.")


def test_sentence_without_numbers_leaves_cause_out():
    s = summary(rps=None, p95=None)
    s["decision"]["reasons"] = []
    out = ex.explain(dec(), s, None, SLA)
    assert "because" not in out["sentence"]           # never filled in


# ---------------- outcome ----------------

def W(*vals, start=60, step=30, ready=4, spec=4):
    return [{"ts": (NOW + timedelta(seconds=start + i * step)).isoformat(), "p95_ms": v, "ready": ready, "spec": spec}
            for i, v in enumerate(vals)]


def judge(kind="pods_up", status="success", window=None, before=None, now=NOW + timedelta(minutes=5), ip=None):
    return ex.judge_outcome(kind, status, NOW.isoformat(), before or {"p95_ms": 420}, window or [], now, SLA, ip=ip)


def test_outcome_rules():
    assert judge(window=W(200, 180, 150, 140, 130))["state"] == "worked"
    assert judge(window=W(380, 320, 290))["state"] == "partly"
    assert judge(window=W(450, 480, 500))["state"] == "didnt"
    assert judge(now=NOW + timedelta(seconds=100))["state"] == "checking"
    assert judge(window=[])["state"] == "not_judged"
    assert judge(status="rolled_back")["state"] == "didnt"
    assert judge(status="recommended")["state"] == "not_executed"
    # outside the 60-180 s window: ignored
    early = [{"ts": (NOW + timedelta(seconds=10)).isoformat(), "p95_ms": 900, "ready": 4, "spec": 4}]
    assert judge(window=early + W(150))["state"] == "worked"
    # recovery needs every app copy ready at the end
    assert judge("rollback", window=W(150, 140, ready=3, spec=4))["state"] == "didnt"
    assert judge("rollback", window=W(150, 140))["state"] == "worked"
    dip = W(150, 140) + W(145, start=150, ready=3, spec=4)          # all ready, then a one-pass dip
    assert judge("rollback", window=dip)["state"] == "worked"


def test_outcome_block_ip():
    w = W(100)
    assert judge("block_ip", window=w, ip="198.51.100.7")["state"] == "not_judged"
    w[0]["login_failures"] = {"198.51.100.7": 0.0}
    b = {"login_failures": {"198.51.100.7": 2.5}}
    assert judge("block_ip", window=w, before=b, ip="198.51.100.7")["state"] == "worked"


def test_step_events_follow_recorded_timings():
    evs = E.step_events(5, NOW.isoformat(), summary()["timings"])
    assert [e["data"]["step"] for e in evs[:-1]] == list(E.STEPS)
    assert evs[0]["data"]["durationMs"] == 1800.0
    assert E.to_dt(evs[1]["ts"]) == NOW + timedelta(milliseconds=1800)
    assert all(e["serverTs"] for e in evs)


# ---------------- what-if isolation ----------------

def test_whatif_has_no_import_path_to_actions():
    code = ("import sys; import backend.stratus.whatif as w; r = w.run(150, 4, 0, False, 300); "
            "bad = [m for m in sys.modules if m == 'core.actions' or m.startswith('core.actions.')]; "
            "print('BAD' if bad else 'OK', r.get('available'))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().startswith("OK"), out.stdout


def test_whatif_source_never_mentions_actions_import():
    src = (ROOT / "backend" / "stratus" / "whatif.py").read_text()
    assert "core.actions" not in src.replace("NO import path to core.actions", "")


# ---------------- API + roles ----------------

@pytest.fixture
def api(monkeypatch, tmp_path):
    # one connection per thread (see tests/test_backend_api.py: a shared StaticPool connection made the WS test flaky)
    engine = create_engine(f"sqlite:///{tmp_path / 'stratus.db'}", connect_args={"check_same_thread": False, "timeout": 30},
                           poolclass=NullPool)
    init_db(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SESSION_FACTORY", factory)
    monkeypatch.setenv("JWT_SECRET", "test-only-secret-not-used-anywhere-else-0123456789")
    monkeypatch.setenv("FAULT_LAB_LIVE", "false")
    monkeypatch.setattr(settings, "prometheus_url", "http://127.0.0.1:9")      # unreachable on purpose
    from backend.stratus import test_traffic                                    # never the real cluster in tests
    monkeypatch.setattr(test_traffic, "read", lambda apps_api=None: {"running": False, "rps": None, "source": "test"})
    monkeypatch.setitem(test_traffic._cache, "v", None)
    auth.add_user("viewer1", "pw-viewer", "viewer", factory)
    auth.add_user("op1", "pw-operator", "operator", factory)
    t = datetime.now(timezone.utc) - timedelta(minutes=10)
    with factory() as s:
        d = DecisionRow(ts=t, action="scale_pods", params={"replicas": 4}, reasons=["pods 3 (Ready per node [3, 0])"],
                        policy="hybrid_p1", mode="autonomous")
        s.add(d)
        s.flush()
        s.add(Action(ts=t, decision_id=d.id, action="scale_pods", params={"replicas": 4}, requested_by="agent",
                     mode="autonomous", status="success", message="scaled web 3 -> 4"))
        s.add(LoopPass(ts=t, decision_id=d.id, policy="hybrid_p1", mode="autonomous", pass_ms=2714.0, decide_ms=12.0,
                       summary=summary(p95=0.42)))
        for i in range(1, 8):
            w = DecisionRow(ts=t + timedelta(seconds=30 * i), action="wait", params={}, reasons=[], policy="hybrid_p1",
                            mode="autonomous")
            s.add(w)
            s.flush()
            s.add(LoopPass(ts=t + timedelta(seconds=30 * i), decision_id=w.id, policy="hybrid_p1", mode="autonomous",
                           summary=summary("wait", {}, p95=0.15, spec=4, ready=4)))
        s.add(Action(ts=t, action="block_ip", params={"ip": "198.51.100.77", "ttl_minutes": 30}, requested_by="agent",
                     mode="autonomous", status="success", message="blocked"))
        s.add(InfraEvent(ts=t + timedelta(seconds=5), kind="pod.ready", name="web-x", node="ip-1", decision_id=d.id, data={}))
        s.commit()
    return TestClient(main.app)


def H(c, who="viewer1", pw="pw-viewer"):
    return {"Authorization": f"Bearer {c.post('/api/auth/login', json={'username': who, 'password': pw}).json()['token']}"}


STATE_CHANGING = {("POST", "/api/stratus/actions"), ("POST", "/api/stratus/faults/{name}"), ("POST", "/api/stratus/faults-stop")}
READ_ONLY_POSTS = {("POST", "/api/stratus/whatif"), ("POST", "/api/stratus/ask"), ("POST", "/api/stratus/decisions/{did}/explain")}


def test_every_post_route_is_classified():
    posts = {("POST", r.path) for r in R.router.routes if "POST" in getattr(r, "methods", set())}
    assert posts == STATE_CHANGING | READ_ONLY_POSTS


def test_role_enforced_on_every_state_changing_endpoint(api, monkeypatch):
    from backend.stratus import operator
    calls = []
    monkeypatch.setattr(operator, "request", lambda a, p, u, r=None: calls.append((a, p, u)) or {"status": "success"})
    hv, ho = H(api), H(api, "op1", "pw-operator")
    for path, body in (("/api/stratus/actions", {"action": "scale_pods", "params": {"replicas": 4}, "confirm": True}),
                       ("/api/stratus/faults/memory-leak", None), ("/api/stratus/faults-stop", None)):
        r = api.post(path, json=body, headers=hv)
        assert r.status_code == 403 and r.json()["detail"] == R.OPERATOR_ONLY, path
        assert api.post(path, json=body).status_code == 401
    assert calls == []
    r = api.post("/api/stratus/actions", json={"action": "scale_pods", "params": {"replicas": 4}, "confirm": True}, headers=ho)
    assert r.status_code == 200 and calls == [("scale_pods", {"replicas": 4}, "op1")]
    assert api.post("/api/stratus/actions", json={"action": "scale_pods", "params": {}}, headers=ho).status_code == 400
    r = api.post("/api/stratus/faults/memory-leak", headers=ho)            # operator, but the flag is off
    assert r.status_code == 403 and "FAULT_LAB_LIVE" in r.json()["detail"]


def test_operator_module_allows_only_existing_actions():
    from backend.stratus import operator
    assert operator.request("delete_cluster", {}, "op1")["status"] == "rejected"
    assert set(operator.REQUESTABLE) == {"scale_pods", "restart_pod", "rollback", "scale_nodes", "replace_node", "block_ip"}


def test_routes(api):
    h = H(api)
    c = api.get("/api/stratus/config", headers=h).json()
    assert c["test_traffic"] == {"running": False, "rps": None, "source": "test"}
    assert c["sla_ms"] == round(settings.sla_p95_seconds * 1000) and c["max_machines"] == 1 + settings.max_nodes
    assert c["capacity"]["per_pod_rps"] == 52.7 and c["forecast_band"] is None
    d = api.get("/api/stratus/decisions", headers=h).json()
    assert len(d["items"]) == 1 and d["items"][0]["decided_by"]["label"] == "Rules v2"
    assert d["items"][0]["result"]["state"] == "worked"
    assert d["summary"]["acted"] == 1 and d["summary"]["worked"] == 1 and d["summary"]["checks"] == 8
    assert len(api.get("/api/stratus/decisions?include_waits=true", headers=h).json()["items"]) == 8
    hist = api.get("/api/stratus/history?minutes=30", headers=h).json()
    assert hist["prometheus"] is False and hist["why"]
    types = {e["type"] for e in hist["events"]}
    assert {"decision.created", "decision.executing", "decision.verified", "metrics.tick", "pod.ready",
            "block.created", "capacity.updated", "cost.updated", "pass.summary"} <= types
    assert all("serverTs" in e for e in hist["events"])
    sec = api.get("/api/stratus/security", headers=h).json()
    assert sec["active"][0]["ip"] == "198.51.100.77" and sec["unblock_available"] is False
    csv_text = api.get("/api/stratus/audit?format=csv", headers=h).text
    assert csv_text.splitlines()[0].startswith("id,time_utc,actor")
    assert len(api.get("/api/stratus/audit", headers=h).json()["items"]) == 2
    f = api.get("/api/stratus/faults", headers=h).json()
    assert f["live_enabled"] is False and {e["recovered_s"] for e in f["episodes"]} == {141, 30, 72, 25}
    assert api.post("/api/stratus/ask", json={"question": "please scale to 6 app copies"}, headers=h).json()["proposal"] \
        == {"action": "scale_pods", "params": {"replicas": 6}, "title": "Set app copies to 6?",
            "body": "The app runs this many identical copies. You can change it back the same way."}


def test_ws_stream_carries_server_ts_and_stratus_events(api, monkeypatch):
    monkeypatch.setattr(settings, "api_ws_poll_seconds", 0.05)
    tok = H(api)["Authorization"].split()[1]
    with api.websocket_connect(f"/ws/events?token={tok}&since_minutes=30&stratus=1") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["serverTs"]
        first = ws.receive_json()
        assert first.get("serverTs")


# ---------------- audit actor (2026-11-24) ----------------

def test_dashboard_action_records_username_and_role(api, monkeypatch):
    """An Operator's confirmed action goes through core.actions.execute (faked cluster/S3) and the audit row names
    the logged-in user and role, not just "human"; the audit API, its actor filter and the CSV show it."""
    from core import actions
    monkeypatch.setattr(actions, "SESSION_FACTORY", main.SESSION_FACTORY)
    monkeypatch.setattr(actions, "get_state", lambda action=None: {"replicas_spec": 3, "replicas_available": 3})
    monkeypatch.setattr(actions, "audit_to_s3", lambda row: f"actions/test/{row.id}-{row.actor}.json")
    monkeypatch.setattr(actions, "OPERATIONS", {n: (lambda p, st: "ran") for n in actions.ALLOWED_ACTIONS})
    monkeypatch.setattr(settings, "dry_run", False)
    ho = H(api, "op1", "pw-operator")
    r = api.post("/api/stratus/actions", json={"action": "scale_pods", "params": {"replicas": 4}, "confirm": True},
                 headers=ho)
    assert r.status_code == 200, r.text
    with main.SESSION_FACTORY() as s:
        row = s.get(Action, r.json()["action_id"])
        assert (row.requested_by, row.actor, row.actor_role) == ("human", "op1", "operator")
        assert row.s3_key.endswith("-op1.json")                 # the S3 copy is built from the same row
    a = api.get("/api/stratus/audit?actor=op1", headers=H(api)).json()
    assert [(x["actor"], x["actor_role"]) for x in a["items"]] == [("op1", "operator")]
    assert "op1" in a["facets"]["actors"]
    csv_text = api.get("/api/stratus/audit?actor=op1&format=csv", headers=H(api)).text
    assert csv_text.splitlines()[0].endswith("actor_user,actor_role") and csv_text.splitlines()[1].endswith("op1,operator")


def test_actor_columns_added_to_an_existing_actions_table():
    """The cluster's actions table predates the actor columns: init_db adds them (nullable) and keeps old rows."""
    from sqlalchemy import inspect, text
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE actions (id INTEGER PRIMARY KEY, requested_by VARCHAR(20))"))
        c.execute(text("INSERT INTO actions (id, requested_by) VALUES (1, 'agent')"))
    init_db(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("actions")}
    assert {"actor", "actor_role"} <= cols
    with engine.begin() as c:
        assert c.execute(text("SELECT requested_by, actor FROM actions")).all() == [("agent", None)]
    from core.db import add_missing_columns
    assert add_missing_columns(engine) == []                     # idempotent


# ---------------- forecast curve recording (2026-11-24) ----------------

def test_loop_records_full_forecast_curve_only():
    from agents.loop import forecast_curve
    fc = {"usable": True, "made_at": "2026-11-24T10:00:00+00:00", "model": "seasonal_naive", "rps": [1.0] * 40,
          "rps_peak": 1.0, "peak_in_s": 15}
    assert forecast_curve(fc) == {"made_at": fc["made_at"], "model": "seasonal_naive", "step_s": 15, "rps": [1.0] * 40}
    assert forecast_curve({"usable": False, "why": "reactive only"}) is None and forecast_curve(None) is None


def test_forecast_event_carries_recorded_curve():
    fc = {"usable": True, "model": "seasonal_naive", "made_at": "2026-11-20T11:59:50+00:00", "rps_peak": 130.0,
          "peak_in_s": 300, "demand_peak_conservative": 122.6, "horizon_s": 600, "trusted": True}
    s = summary(forecast=fc)
    curve = [100.0 + i for i in range(40)]
    s["forecast_curve"] = {"made_at": fc["made_at"], "model": "seasonal_naive", "step_s": 15, "rps": curve}
    p = {"id": 1, "ts": NOW.isoformat(), "mode": "recommend", "policy": "hybrid_p1", "summary": s}
    f = next(e for e in E.pass_events(p, [], SLA) if e["type"] == "forecast.updated")["data"]
    assert f["curve"] == curve and f["curveStepS"] == 15 and f["curveSource"] == "recorded"
    s["forecast_curve"]["made_at"] = "2026-11-20T11:00:00+00:00"            # a curve from another forecast: dropped
    f = next(e for e in E.pass_events(p, [], SLA) if e["type"] == "forecast.updated")["data"]
    assert "curve" not in f


# ---------------- sentences vs the policy code (2026-11-24) ----------------

def _obs(**kw):
    o = {"rps_1m": 40.0, "rps_5m": 40.0, "p95": 0.12, "forecast": None, "spec": 4, "workers": 0, "workers_ready": 0,
         "workers_joining": 0, "demand_window": [], "in_cooldown": lambda a, p: False}
    o.update(kw)
    return o


def _cause(kind, by, line, params=None):
    f = ex.facts(summary(reasons=[line]))
    return ex.cause_for(kind, by, f, params or {}, SLA)


def test_every_rules_v2_reason_line_gives_a_sentence_with_its_threshold():
    """Drive the REAL rules (agents/rules_v2.py, live params) and check each line it writes is turned into a sentence
    that states that rule's own threshold, never a paraphrase like 'close to'."""
    from agents.policy_v2 import load_rules_params
    from agents.rules_v2 import RulesV2
    r = RulesV2(load_rules_params())
    p = r.p
    cap = r.server_cap()
    # node up from projected traffic (no forecast)
    a, prm, why = r.decide(_obs(rps_1m=150.0, rps_5m=140.0))
    assert a == "scale_nodes"
    s = _cause("node_up", "rules_v2", f"rules v2: {why}")
    assert f"{p.node_up_frac:.0%} of the server's planned {cap:.0f} req/s ({p.node_up_frac * cap:.0f} req/s)" in s
    # node up from the forecast
    fc = {"usable": True, "rps": [130.0] * 40, "val_mae_at_peak": 1.0}
    a, prm, why = r.decide(_obs(forecast=fc))
    assert a == "scale_nodes"
    s = _cause("node_up", "forecast", f"rules v2: {why}")
    assert s.startswith("the forecast expects about 129 req/s") and "close to" not in s
    # pods follow the Ready machines (the 22:55 decision)
    a, prm, why = r.decide(_obs(spec=4, workers=1, workers_ready=1))
    assert (a, prm) == ("scale_pods", {"replicas": 8})
    assert _cause("pods_up", "rules_v2", f"rules v2: {why}") == "the rule fills every ready machine: 2 machines × 4 app copies"
    # SLA rule
    a, prm, why = r.decide(_obs(p95=0.5, spec=3))
    assert _cause("pods_up", "sla", f"rules v2: {why}").startswith("response time reached 500 ms, above the 300 ms target")
    # pods back to what the Ready machines run
    a, prm, why = r.decide(_obs(spec=8, workers=0, workers_ready=0))
    assert _cause("pods_down", "rules_v2", f"rules v2: {why}") == "only 1 machine is ready, and they run 4 app copies"
    # slow worker removal
    window = [10.0] * (p.down_window_min * 2)
    a, prm, why = r.decide(_obs(rps_1m=10.0, rps_5m=10.0, spec=8, workers=1, workers_ready=1, demand_window=window))
    assert (a, prm) == ("scale_nodes", {"delta": -1})
    s = _cause("node_down", "rules_v2", f"rules v2: {why}")
    assert s == (f"traffic stayed below {p.down_frac:.0%} of the server's planned {cap:.0f} req/s "
                 f"({p.down_frac * cap:.0f} req/s) for {p.down_window_min} minutes")


def test_ppo_twin_and_day4_reason_lines_give_sentences():
    ppo = "PPO (hybrid_p1) removes the web worker (P(remove) 0.61): the twin predicts the server alone holds the planned 113 req/s below the SLA"
    assert _cause("node_down", "ppo", ppo) == ("the RL policy chose to remove the worker (probability 0.61) once the "
                                               "digital twin predicted the server alone keeps the planned 113 req/s "
                                               "under the 300 ms target")
    twin = "safety override: the twin predicts p95 412 ms > SLA for the Ready pods [3, 0] at the planned 160 req/s"
    assert _cause("pods_up", "twin_safety", twin) == ("the digital twin predicted 412 ms response time at the planned "
                                                      "160 req/s, above the 300 ms target")
    d4 = "4 pods; at 36.4 req/s per pod (70% of the measured 52) demand needs 5"
    assert _cause("pods_up", "capacity", d4) == "traffic needs 5 app copies at 36.4 req/s per app copy (70% of the measured 52)"
    f = ex.facts(summary(reasons=[d4, "needs 5 pods, more than the 4 the nodes can run (the server saturates)"]))
    assert ex.cause_for("node_up", "capacity", f, {}, SLA) == ("traffic needs 5 app copies at 36.4 req/s per app copy "
                                                               "(70% of the measured 52), more than the 4 the machines can run")
    # no rule line -> no cause (never guessed)
    assert _cause("pods_up", "rules_v2", "pods 3 (Ready per node [3, 0])") is None


# ---------------- capacity line while the loop is idle (2026-11-24) ----------------

def test_prometheus_capacity_only_when_asked_and_from_ready_copies():
    from backend.stratus import service as S
    series = {"rps": [[1795000000.0, 40.0]], "ready": [[1795000000.0, 3]], "machines": [[1795000000.0, 1]],
              "spec": [[1795000000.0, 3]], "p95_ms": [], "err": []}
    plain = S.prom_ticks(series)
    assert [e["type"] for e in plain] == ["metrics.tick"]                 # exports / passes present: never
    evs = S.prom_ticks(series, capacity=True)
    cap = [e for e in evs if e["type"] == "capacity.updated"]
    assert len(cap) == 1 and cap[0]["data"]["rps"] == round(3 * 52.7, 1) and cap[0]["data"]["source"] == "prometheus"
    # 6 ready copies on 1 machine: at most 4 count (slots per machine)
    series["ready"] = [[1795000000.0, 6]]
    assert [e for e in S.prom_ticks(series, capacity=True) if e["type"] == "capacity.updated"][0]["data"]["rps"] == round(4 * 52.7, 1)
    series["machines"] = []                                                 # unknown machines -> no line, not a guess
    assert [e["type"] for e in S.prom_ticks(series, capacity=True)] == ["metrics.tick"]


# ---------------- Ask the AI (2026-11-25 review) ----------------

class _FakeProvider:
    """Stands in for Groq: answers with a JSON object citing the first record."""
    model = "fake"
    calls = 0

    def __init__(self, model=None):
        pass

    def complete(self, system, user):
        _FakeProvider.calls += 1
        import json as _j, re as _re
        ids = [int(x) for x in _re.findall(r'"id": (\d+)', user)][:1]
        return {"text": _j.dumps({"answer": "Nothing is at risk in the recorded checks.", "cited_decision_ids": ids}),
                "prompt_tokens": 10, "output_tokens": 5, "total_tokens": 15, "finish": "stop"}


def test_usage_log_never_breaks_an_answer_on_a_read_only_filesystem(tmp_path, monkeypatch):
    """Live bug: the in-cluster backend has a read-only root filesystem; writing /app/.cache/llm_usage.jsonl raised
    OSError and every LLM answer ("Is anything at risk right now?") became HTTP 500."""
    from backend import llm
    blocker = tmp_path / "ro"
    blocker.write_text("a file, so nothing can be created under it")      # mkdir/open below it fail with OSError
    monkeypatch.setattr(llm, "USAGE_LOG", blocker / ".cache" / "llm_usage.jsonl")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmpdir"))
    (tmp_path / "tmpdir").mkdir()
    llm.log_usage({"provider": "groq", "ok": True})                         # must not raise
    assert (tmp_path / "tmpdir" / "llm_usage.jsonl").read_text().count("\n") == 1
    # and if the fallback is not writable either, the line is dropped, still no exception
    monkeypatch.setattr(llm, "USAGE_LOG", blocker / "x.jsonl")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(blocker))
    llm.log_usage({"provider": "groq", "ok": True})


def test_ask_at_risk_answers_with_a_read_only_usage_log(api, tmp_path, monkeypatch):
    from backend import llm
    blocker = tmp_path / "ro"
    blocker.write_text("x")
    monkeypatch.setattr(llm, "USAGE_LOG", blocker / ".cache" / "llm_usage.jsonl")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setitem(llm.PROVIDERS, "groq", _FakeProvider)
    monkeypatch.setattr(llm.cfg, "llm_provider", "groq:fake")
    monkeypatch.setattr(llm.cfg, "llm_min_interval_s", 0.0)
    monkeypatch.setattr(llm, "load_decisions", lambda **k: [{"id": 41, "ts": "2026-11-25 10:00:00 UTC", "action": "wait",
                                                              "params": {}, "mode": "recommend", "reasons": ["p95 125 ms"],
                                                              "executed": None}])
    r = api.post("/api/stratus/ask", json={"question": "Is anything at risk right now?"}, headers=H(api))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "groq" and body["cited_decision_ids"] == [41] and body["proposal"] is None


@pytest.mark.parametrize("q", ["Why did the AI add a machine?", "Why was the bad version rolled back?",
                               "Is anything at risk right now?", "What did the AI do to the node?"])
def test_questions_are_never_change_requests(q):
    assert R.detect_intent(q) is None


@pytest.mark.parametrize("q,action", [("Scale to 6 app copies", "scale_pods"), ("Add a machine", "scale_nodes"),
                                      ("please remove a worker", "scale_nodes"), ("block 203.0.113.9 for 10 min", "block_ip")])
def test_change_requests_still_become_proposals(q, action):
    assert R.detect_intent(q)["action"] == action


@pytest.mark.parametrize("q,exp", [
    ("if we switch to 2 app copies, what happens?", {"pods": 2, "rps": None, "rps_factor": None}),
    ("What if traffic doubles?", {"rps_factor": 2.0, "pods": None}),
    ("what if traffic is 250 req/s with 6 app copies and 1 worker", {"rps": 250.0, "pods": 6, "workers": 1}),
    ("What if we lose a worker machine?", {"lose_machine": True}),
    ("what if traffic rises by 50%", {"rps_factor": 1.5}),
])
def test_whatif_questions_are_parsed(q, exp):
    w = R.detect_whatif(q)
    assert w is not None
    for k, v in exp.items():
        assert w[k] == v, (k, w)


def test_non_whatif_questions_are_not_routed_to_the_twin():
    for q in ["Why did the AI add a machine?", "Is anything at risk right now?", "Scale to 6 app copies", "what if?"]:
        assert R.detect_whatif(q) is None


def test_whatif_answer_uses_the_twins_numbers_and_says_estimate():
    from backend.stratus import whatif
    latest = {"ts": NOW, "rps": 150.0, "pods": 3, "workers": 0}
    out = R.answer_whatif(R.detect_whatif("what if traffic doubles?"), latest, SLA)
    r = whatif.run(300.0, 3, 0, False, SLA)
    assert out["source"] == "twin" and "Twin estimate" in out["answer"] and "nothing is changed" in out["answer"]
    assert f"{r['current']['p95_ms']} ms" in out["answer"]
    assert out["whatif"]["needed"] == r["needed"]
    assert "150 req/s measured" in out["answer"]


def test_ask_routes_whatif_to_the_twin_not_to_a_proposal(api):
    r = api.post("/api/stratus/ask", json={"question": "If we switch to 2 app copies, are we OK?"}, headers=H(api)).json()
    assert r["source"] == "twin" and r["proposal"] is None and "2 app copies" in r["answer"]


# ---------------- What-If: the SMALLEST setup that meets the target ----------------

def test_whatif_needed_is_the_smallest_setup_not_the_slider():
    from backend.stratus import whatif
    r = whatif.run(100, 8, 2, False, SLA)
    n = r["needed"]
    assert (n["workers"], n["app_copies"]) < (2, 8)              # fewer than the slider's 8 copies / 2 workers
    assert n["p95_ms"] <= SLA
    # nothing smaller meets the target
    assert whatif.smallest_setup(lambda rps, p, w: whatif._p95(__import__("ml.twin", fromlist=["load"]).load(), rps, p, w),
                                 100, SLA) == (n["workers"], n["app_copies"])
    assert r["curve"]["rps"][0] == 10 and r["curve"]["rps"][-1] == 340 and not r["curve"]["needed_is_max"]
    assert r["current"]["workers"] == 2 and r["needed"]["machines"] == 1 + n["workers"]


def test_whatif_says_when_even_the_largest_setup_misses():
    from backend.stratus import whatif
    r = whatif.run(340, 4, 0, False, 120)        # 120 ms target: unreachable at 340 req/s
    assert r["needed"] is None and r["needed_why"].startswith("Even the largest setup")
    assert r["curve"]["needed_is_max"]


def test_smallest_setup_search_order():
    from backend.stratus import whatif
    # fake twin: meets the target only with >= 1 worker and >= 5 copies, or 0 workers and >= 9 copies
    ok = lambda rps, p, w: 0.1 if (w >= 1 and p >= 5) or (w == 0 and p >= 9) else 1.0
    assert whatif.smallest_setup(ok, 200, SLA) == (0, 9)         # fewest workers first (they cost money)
    assert whatif.smallest_setup(lambda *a: 1.0, 200, SLA) is None


def test_why_questions_read_the_decisions_they_are_about():
    from backend import llm
    assert llm.actions_asked("Why did the AI add a machine?") == ["scale_nodes", "replace_node"]
    assert llm.actions_asked("Why was the bad version rolled back?") == ["rollback"]
    assert llm.actions_asked("Is anything at risk right now?") == []


# ---------------- AI Activity: the recorded reason behind each agent chip ----------------

def test_agent_reasons_quote_the_recorded_problem_and_finding():
    s = summary("wait", {})
    s["monitoring"] = {"status": "critical", "problems": ["cpu_util=1.04 is critical (warning 0.7, critical 0.9)",
                                                          "anomaly score 0.7 above 0.68 (evidence only)"]}
    s["security"] = {"status": "critical", "counts": {"critical": 1, "warning": 11, "info": 9}}
    s["cost"] = {"status": "warning", "proposals": []}
    rep = {"security": {"findings": [{"kind": "iam_wildcard_action", "severity": "critical", "target": "user:admin",
                                      "message": "user:admin / AdministratorAccess: Action \"*\" on Resource ['*']"},
                                     {"kind": "missing_limits", "severity": "warning", "target": "x", "message": "no limits"}]},
           "cost": {"unattached_volumes": [{"id": "vol-1", "size_gb": 20}]}}
    r = E.agent_reasons(s, rep)
    assert r["monitoring"].startswith("CPU use 1.04× the app copies' requested CPU (critical at ≥ 0.9×")
    assert "anomaly" not in r["monitoring"]
    assert r["security"] == "IAM permissions: user:admin / AdministratorAccess: Action \"*\" on Resource ['*']"
    assert r["cost"] == "unattached EBS volume vol-1 (20 GB) still billed"
    old = E.agent_reasons(s, None)                      # a replay without agent reports: counts, said honestly
    assert old["security"] == "1 critical, 11 warning findings (their details are not part of this recording)"


def test_pass_summary_event_carries_reasons(api):
    ev = api.get("/api/stratus/activity?limit=3", headers=H(api)).json()["events"]
    ps = [e for e in ev if e["type"] == "pass.summary"]
    assert ps and all("reasons" in e["data"]["agents"] for e in ps)


def test_security_chip_is_threats_only_and_configuration_is_apart():
    s = summary("wait", {})
    s["security"] = {"status": "normal", "posture_status": "critical", "counts": {"critical": 1},
                     "posture_counts": {"critical": 1, "warning": 11}}
    rep = {"security": {"findings": [{"kind": "iam_wildcard_action", "severity": "critical", "category": "posture",
                                      "target": "user:admin", "message": "user:admin / AdministratorAccess"}]}}
    r = E.agent_reasons(s, rep)
    assert r["security"] == "no active threat (no brute force detected)"
    assert r["posture"] == "IAM permissions: user:admin / AdministratorAccess"
    assert E.agent_reasons(s, None)["posture"] == "1 critical, 11 warning configuration findings"


def test_ask_reads_times_and_dates_as_times_not_decision_ids(monkeypatch):
    """Bug found by docs/analysis/explanations.md: every number in a question was a decision id."""
    from datetime import datetime as dt, timezone as tz
    from backend import llm
    now = dt(2026, 11, 26, 12, 0, tzinfo=tz.utc)
    assert llm.ID_RE.findall("What did the AI decide at 01:07:06 UTC on 23 Nov?") == []
    assert llm.ID_RE.findall("Why was decision #7355 made?") == ["7355"]
    assert llm.ID_RE.findall("Explain decision 42") == ["42"]
    assert llm.ID_RE.findall("Why was 203.0.113.50 blocked?") == []
    a, b = llm.question_window("What did the AI decide at 01:07:06 UTC on 23 Nov?", now)
    assert a == dt(2026, 11, 23, 1, 6, 6, tzinfo=tz.utc) and b == dt(2026, 11, 23, 1, 8, 6, tzinfo=tz.utc)
    a, b = llm.question_window("When did the AI first add a worker during the pilot run (22-23 Nov)?", now)
    assert (a, b) == (dt(2026, 11, 22, tzinfo=tz.utc), dt(2026, 11, 24, tzinfo=tz.utc))
    assert llm.question_window("Why did the AI add a machine?", now) is None
    calls = []
    monkeypatch.setattr(llm, "load_decisions", lambda **k: calls.append(k) or [])
    out = llm.answer_why("What did the AI decide at 01:07:06 UTC on 23 Nov?")
    assert "No decision is recorded between" in out["answer"] and calls[-1]["non_wait"] is False
    llm.answer_why("When did the AI first add a worker during the pilot run (22-23 Nov)?")
    first = [c for c in calls if c.get("actions")][-1]
    assert first["oldest"] is True and first["actions"] == ["scale_nodes", "replace_node"]
