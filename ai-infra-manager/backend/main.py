"""Backend API (Day 7): everything the dashboard needs, read from PostgreSQL (what the agent loop and
core/actions.py wrote). Read-only: the API never changes infrastructure and never runs an action; LLM
plans are returned for a human to confirm, never applied.

    uvicorn backend.main:app --host 127.0.0.1 --port 8000          # from ai-infra-manager/
    python -m backend.main                                         # same, port 8000

Auth: POST /api/auth/login {username, password} -> {token}; every other /api route needs
`Authorization: Bearer <token>`; the WebSocket takes ?token=<token>. Users: python -m backend.auth.

REST (GET unless noted)
  /api/health                       no auth
  /api/overview                     latest metrics, decision, policy, timings, agent statuses, cost, open failures
  /api/metrics?minutes=60           metrics rows (one per loop pass)
  /api/passes?limit=50&before_id=   agent steps: one row per loop pass (all agents' outputs + timings)
  /api/passes/{id}
  /api/decisions?limit=50           decisions with reasons and twin what-if
  /api/decisions/{id}               + the actions it caused
  /api/actions?limit=100&status=    audit trail (incl. pending / refused / rolled back), S3 keys
  /api/actions/pending?older_than_s=300   write-ahead rows never finished (crash mid-action)
  /api/forecast                     latest forecast + the demand it was made from
  /api/agents/latest                latest report of every agent
  /api/security                     latest security report (findings, proposals, vetoes)
  /api/failures/open                open failures (failure agent)
  /api/latency?limit=500            decision / pass latency per loop pass + percentiles
  /api/experiments                  experiment rows
  /api/replay?start=&end=           loop passes + actions in a window (ISO times), for replaying a run
  /api/policy                       live policy, mode, forecaster, LLM provider chain
  POST /api/llm/why {question}      grounded answer from the decision log (Groq -> Gemini -> offline)
  POST /api/llm/plan {text}         text -> JSON plan for a human to confirm (never applied)
WebSocket /ws/events?token=         pushes new rows as they are written: metrics, pass (agent steps),
                                    decision, action, action_update (status change, e.g. pending ->
                                    success, verified), agent_report (incl. forecast + security)
"""
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend import auth
from core.config import settings
from core.db import (Action, AgentReportRow, DecisionRow, Experiment, LoopPass, Metric, OpenFailure, get_session,
                     init_db)

ROOT = Path(__file__).resolve().parents[1]
SESSION_FACTORY = None          # tests: SQLite
AGENTS = ("monitoring", "failure", "cost", "security", "recovery", "decision")

@asynccontextmanager
async def lifespan(_app):
    if SESSION_FACTORY is None:
        init_db()                       # creates missing tables (loop_passes on first start, infra_events)
        from backend.stratus import infra
        infra.start_if_enabled()        # INFRA_WATCH=1: read-only node / pod watch (Stratus H2)
    yield


app = FastAPI(title="ai-infra-manager API", version="day7", lifespan=lifespan)
from backend.stratus.router import router as stratus_router   # noqa: E402  (Stratus dashboard routes)
app.include_router(stratus_router)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])


def iso(t):
    if t is None:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.isoformat()


def parse_time(v: str | None, default: datetime | None = None) -> datetime | None:
    if not v:
        return default
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"bad time {v!r}")
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# ---------------- row -> JSON ----------------

def j_metric(m: Metric) -> dict:
    return {"id": m.id, "ts": iso(m.ts), "request_rate": m.request_rate, "p95_latency": m.p95_latency,
            "cpu_util": m.cpu_util, "cpu_cores": m.cpu_cores, "memory_bytes": m.memory_bytes,
            "net_rx_bytes": m.net_rx_bytes, "net_tx_bytes": m.net_tx_bytes, "data_disk_max_bytes": m.data_disk_max_bytes,
            "node_disk_used_frac": m.node_disk_used_frac, "replicas": m.replicas, "restarts": m.restarts,
            "worker_nodes": m.worker_nodes, "ec2_cpu": m.ec2_cpu, "extra": m.extra or {}}


def j_decision(d: DecisionRow) -> dict:
    return {"id": d.id, "ts": iso(d.ts), "action": d.action, "params": d.params, "reasons": d.reasons,
            "simulated": d.simulated, "policy": d.policy, "mode": d.mode}


def j_action(a: Action) -> dict:
    return {"id": a.id, "ts": iso(a.ts), "decision_id": a.decision_id, "action": a.action, "params": a.params,
            "requested_by": a.requested_by, "mode": a.mode, "dry_run": a.dry_run, "status": a.status,
            "message": a.message, "verified": a.verified, "before": a.before, "after": a.after, "s3_key": a.s3_key,
            "actor": a.actor, "actor_role": a.actor_role}


def j_report(r: AgentReportRow) -> dict:
    return {"id": r.id, "ts": iso(r.ts), "agent": r.agent, "status": r.status, "findings": r.findings,
            "proposed_action": r.proposed_action, "confidence": r.confidence}


def j_pass(p: LoopPass, full: bool = True) -> dict:
    out = {"id": p.id, "ts": iso(p.ts), "decision_id": p.decision_id, "policy": p.policy, "mode": p.mode,
           "pass_ms": p.pass_ms, "decide_ms": p.decide_ms}
    if full:
        out["summary"] = p.summary
    return out


# ---------------- auth ----------------

class Login(BaseModel):
    username: str
    password: str


def user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    claims = auth.read_token(authorization.split(" ", 1)[1])
    if claims is None:
        raise HTTPException(401, "invalid or expired token")
    return {"username": claims["sub"], "role": claims.get("role", "viewer")}


@app.get("/api/health")
def health():
    try:
        with get_session(SESSION_FACTORY) as s:
            last = s.query(LoopPass).order_by(LoopPass.id.desc()).first()
        return {"ok": True, "db": True, "last_pass": iso(last.ts) if last else None}
    except Exception as e:
        return {"ok": False, "db": False, "error": type(e).__name__}


@app.post("/api/auth/login")
def login(body: Login):
    u = auth.authenticate(body.username, body.password, SESSION_FACTORY)
    if u is None:
        raise HTTPException(401, "wrong username or password")
    return {"token": auth.make_token(u["username"], u["role"]), "user": u}


@app.get("/api/me")
def me(u=Depends(user)):
    return u


# ---------------- read endpoints ----------------

def latest_reports(s) -> dict:
    out = {}
    for a in AGENTS:
        r = s.query(AgentReportRow).filter(AgentReportRow.agent == a).order_by(AgentReportRow.id.desc()).first()
        out[a] = j_report(r) if r else None
    return out


@app.get("/api/overview")
def overview(u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        m = s.query(Metric).order_by(Metric.id.desc()).first()
        p = s.query(LoopPass).order_by(LoopPass.id.desc()).first()
        d = s.query(DecisionRow).order_by(DecisionRow.id.desc()).first()
        reps = latest_reports(s)
        nfail = s.query(OpenFailure).count()
        pending = s.query(Action).filter(Action.status == "pending").count()
    cost = (reps.get("cost") or {}).get("findings") or {}
    summ = (p.summary if p else {}) or {}
    return {"metrics": j_metric(m) if m else None, "decision": j_decision(d) if d else None,
            "pass": j_pass(p, full=False) if p else None, "policy": summ.get("policy"), "scaling": summ.get("scaling"),
            "timings": summ.get("timings"), "state": summ.get("state"),
            "agents": {a: (r and {"status": r["status"], "ts": r["ts"]}) for a, r in reps.items()},
            "cost_usd_per_hour": (cost.get("cost_now") or {}).get("total_usd_per_hour"),
            "open_failures": nfail, "pending_actions": pending}


@app.get("/api/metrics")
def metrics(minutes: float = Query(60, gt=0, le=60 * 24 * 7), limit: int = Query(5000, gt=0, le=50000),
            u=Depends(user)):
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    with get_session(SESSION_FACTORY) as s:
        rows = (s.query(Metric).filter(Metric.ts >= since).order_by(Metric.ts.desc()).limit(limit).all())
        return [j_metric(m) for m in reversed(rows)]


@app.get("/api/passes")
def passes(limit: int = Query(50, gt=0, le=1000), before_id: int | None = None, full: bool = True, u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        q = s.query(LoopPass)
        if before_id:
            q = q.filter(LoopPass.id < before_id)
        return [j_pass(p, full) for p in q.order_by(LoopPass.id.desc()).limit(limit).all()]


@app.get("/api/passes/{pid}")
def one_pass(pid: int, u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        p = s.get(LoopPass, pid)
        if p is None:
            raise HTTPException(404, "no such pass")
        return j_pass(p)


@app.get("/api/decisions")
def decisions(limit: int = Query(50, gt=0, le=1000), non_wait: bool = False, u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        q = s.query(DecisionRow)
        if non_wait:
            q = q.filter(DecisionRow.action != "wait")
        return [j_decision(d) for d in q.order_by(DecisionRow.id.desc()).limit(limit).all()]


@app.get("/api/decisions/{did}")
def one_decision(did: int, u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        d = s.get(DecisionRow, did)
        if d is None:
            raise HTTPException(404, "no such decision")
        acts = s.query(Action).filter(Action.decision_id == did).order_by(Action.id).all()
        return {**j_decision(d), "actions": [j_action(a) for a in acts]}


@app.get("/api/actions")
def actions(limit: int = Query(100, gt=0, le=2000), status: str | None = None, u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        q = s.query(Action)
        if status:
            q = q.filter(Action.status == status)
        return [j_action(a) for a in q.order_by(Action.id.desc()).limit(limit).all()]


@app.get("/api/actions/pending")
def actions_pending(older_than_s: int = Query(300, ge=0), u=Depends(user)):
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=older_than_s)
    with get_session(SESSION_FACTORY) as s:
        rows = s.query(Action).filter(Action.status == "pending").order_by(Action.id).all()
        return [j_action(a) for a in rows if parse_time(iso(a.ts)) <= cutoff]


@app.get("/api/forecast")
def forecast(u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        r = s.query(AgentReportRow).filter(AgentReportRow.agent == "monitoring").order_by(AgentReportRow.id.desc()).first()
    if r is None:
        return {"forecast": None}
    f = r.findings or {}
    return {"ts": iso(r.ts), "forecast": f.get("forecast"), "anomaly": f.get("anomaly_score"),
            "demand": {k: f.get(k) for k in ("request_rate", "p95_latency", "cpu_util", "replicas") if k in f}}


@app.get("/api/agents/latest")
def agents_latest(u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        return latest_reports(s)


@app.get("/api/security")
def security_latest(u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        r = s.query(AgentReportRow).filter(AgentReportRow.agent == "security").order_by(AgentReportRow.id.desc()).first()
        return j_report(r) if r else None


@app.get("/api/failures/open")
def failures_open(u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        return [{"type": f.type, "target": f.target, "first_seen": f.first_seen, "last_seen": iso(f.last_seen),
                 "seen_count": f.seen_count, "finding": f.finding} for f in s.query(OpenFailure).all()]


def pct(xs: list[float], q: float):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))], 1)


@app.get("/api/latency")
def latency(limit: int = Query(500, gt=0, le=20000), u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        rows = s.query(LoopPass).order_by(LoopPass.id.desc()).limit(limit).all()
    dec = [r.decide_ms for r in rows if r.decide_ms is not None]
    tot = [r.pass_ms for r in rows if r.pass_ms is not None]
    return {"passes": len(rows),
            "decision_ms": {"p50": pct(dec, 0.5), "p95": pct(dec, 0.95), "max": max(dec) if dec else None},
            "pass_ms": {"p50": pct(tot, 0.5), "p95": pct(tot, 0.95), "max": max(tot) if tot else None},
            "series": [{"id": r.id, "ts": iso(r.ts), "decide_ms": r.decide_ms, "pass_ms": r.pass_ms} for r in reversed(rows)]}


@app.get("/api/experiments")
def experiments(u=Depends(user)):
    with get_session(SESSION_FACTORY) as s:
        return [{"id": e.id, "name": e.name, "setup": e.setup, "scenario": e.scenario, "started_at": iso(e.started_at),
                 "ended_at": iso(e.ended_at), "results": e.results, "notes": e.notes}
                for e in s.query(Experiment).order_by(Experiment.id.desc()).all()]


@app.get("/api/replay")
def replay(start: str, end: str | None = None, u=Depends(user)):
    t0, t1 = parse_time(start), parse_time(end, datetime.now(timezone.utc))
    with get_session(SESSION_FACTORY) as s:
        ps = s.query(LoopPass).filter(LoopPass.ts >= t0, LoopPass.ts <= t1).order_by(LoopPass.ts).all()
        acts = s.query(Action).filter(Action.ts >= t0, Action.ts <= t1).order_by(Action.ts).all()
        return {"start": iso(t0), "end": iso(t1), "passes": [j_pass(p) for p in ps], "actions": [j_action(a) for a in acts]}


@app.get("/api/replay/sessions")
def replay_sessions(gap_minutes: float = Query(5, gt=0), u=Depends(user)):
    """Recorded runs: loop_passes grouped wherever two passes are more than `gap_minutes` apart.
    Newest first. The dashboard's replay mode plays one of them back."""
    with get_session(SESSION_FACTORY) as s:
        rows = s.query(LoopPass.ts, LoopPass.policy, LoopPass.mode).order_by(LoopPass.ts).all()
        out, cur = [], None
        for ts, pol, mode in rows:
            if cur is None or (ts - cur["_last"]).total_seconds() > gap_minutes * 60:
                cur = {"_first": ts, "_last": ts, "passes": 0, "policies": set(), "modes": set()}
                out.append(cur)
            cur["_last"] = ts
            cur["passes"] += 1
            cur["policies"].add(pol)
            cur["modes"].add(mode)
        res = []
        for c in reversed(out):
            n = s.query(Action).filter(Action.ts >= c["_first"], Action.ts <= c["_last"] + timedelta(seconds=90)).count()
            res.append({"start": iso(c["_first"]), "end": iso(c["_last"] + timedelta(seconds=1)), "passes": c["passes"],
                        "actions": n, "policies": sorted(c["policies"]), "modes": sorted(c["modes"])})
        return res


@app.get("/api/policy")
def policy(u=Depends(user)):
    from backend.llm import LLMSettings
    llm = LLMSettings()
    model = ROOT / settings.hybrid_model
    return {"decision_policy": settings.decision_policy, "hybrid_model": settings.hybrid_model,
            "hybrid_model_present": model.exists(), "mode": settings.mode, "forecaster": settings.forecaster,
            "llm_chain": [llm.llm_provider] + ([llm.llm_fallback_provider] if llm.llm_fallback_provider else []) + ["offline"]}


class Question(BaseModel):
    question: str


class Command(BaseModel):
    text: str


@app.post("/api/llm/why")
def llm_why(body: Question, u=Depends(user)):
    from backend import llm
    return llm.answer_why(body.question)


@app.post("/api/llm/plan")
def llm_plan(body: Command, u=Depends(user)):
    from backend import llm
    out = llm.plan_command(body.text)
    out["note"] = "plan only: nothing is applied; a human must confirm and apply it"
    return out


# ---------------- WebSocket event stream ----------------

STREAMS = (("metrics", Metric, j_metric), ("pass", LoopPass, lambda p: j_pass(p)), ("decision", DecisionRow, j_decision),
           ("action", Action, j_action), ("agent_report", AgentReportRow, j_report))


def cursors() -> dict:
    with get_session(SESSION_FACTORY) as s:
        return {name: (s.query(model.id).order_by(model.id.desc()).limit(1).scalar() or 0) for name, model, _ in STREAMS}


def poll(cur: dict, watched: dict, stratus: dict | None = None) -> list[dict]:
    """New rows since the cursors, plus status / verification changes of actions not final yet.
    stratus (Stratus dashboard state per connection): adds the dashboard events (backend/stratus/events.py) for
    every new pass, the recorded infra events, and decision.verified once an action's outcome window is over."""
    events = []
    with get_session(SESSION_FACTORY) as s:
        if stratus is not None:
            events += stratus_poll(s, stratus)
        for name, model, conv in STREAMS:
            rows = s.query(model).filter(model.id > cur[name]).order_by(model.id).limit(500).all()
            for r in rows:
                data = conv(r)
                events.append({"type": name, "id": r.id, "data": data})
                cur[name] = r.id
                if name == "action" and (r.status == "pending" or (r.status == "success" and not r.verified)):
                    watched[r.id] = (r.status, r.verified)
        for aid, seen in list(watched.items()):
            a = s.get(Action, aid)
            if a is None:
                watched.pop(aid)
                continue
            if (a.status, a.verified) != seen:
                events.append({"type": "action_update", "id": a.id, "data": j_action(a)})
                watched[aid] = (a.status, a.verified)
            if a.status not in ("pending", "success") or a.verified:
                watched.pop(aid, None)
    return events


def stratus_poll(s, st: dict) -> list[dict]:
    from backend.stratus import events as E
    from backend.stratus import explain as ex
    from backend.stratus import service as S
    from core.db import InfraEvent
    out = []
    now = datetime.now(timezone.utc)
    new = s.query(LoopPass).filter(LoopPass.id > st["pass"]).order_by(LoopPass.id).limit(50).all()
    reps = S.reports_by_pass(s, new)
    for p in new:
        acts = [S.j_action(a) for a in s.query(Action).filter(Action.decision_id == p.decision_id).all()]             if p.decision_id else []
        out += E.pass_events(S.j_pass(p), acts, S.SLA_MS, include_steps=True, reports=reps.get(p.id))
        st["pass"] = p.id
        for a in acts:
            if a["status"] in ("success", "rolled_back") and a["action"] != "wait":
                st["verify"][p.decision_id] = E.to_dt(a["ts"])
    for r in s.query(InfraEvent).filter(InfraEvent.id > st["infra"]).order_by(InfraEvent.id).limit(500).all():
        out.append(S.infra_event(r))
        st["infra"] = r.id
    for did, t_act in list(st["verify"].items()):
        if (now - t_act).total_seconds() >= ex.WINDOW_END_S:
            d = s.get(DecisionRow, did)
            if d is not None:
                out.append(E.ev("decision.verified", now, {"decisionId": did,
                                                           "outcome": S.explain_decision(s, d, now)["result"]}))
            st["verify"].pop(did)
    return out


def stratus_cursors() -> dict:
    from core.db import InfraEvent
    with get_session(SESSION_FACTORY) as s:
        return {"pass": s.query(LoopPass.id).order_by(LoopPass.id.desc()).limit(1).scalar() or 0,
                "infra": s.query(InfraEvent.id).order_by(InfraEvent.id.desc()).limit(1).scalar() or 0,
                "verify": {}, "tick": 0.0, "last_tick": None}


def prom_tick(st: dict) -> dict | None:
    """Live metrics from Prometheus, at most once per second (H13); None when unreachable or unchanged."""
    import time as _t
    if _t.monotonic() - st["tick"] < max(1.0, settings.stratus_tick_seconds):
        return None
    st["tick"] = _t.monotonic()
    from backend.stratus import prom
    try:
        d = prom.tick()
    except Exception:
        return None
    st["last_tick"] = d
    from backend.stratus import events as E
    now = datetime.now(timezone.utc)
    # loop idle (no pass in 3 min): the capacity line follows Prometheus' ready app copies (never mixed with passes)
    try:
        with get_session(SESSION_FACTORY) as s:
            last = s.query(LoopPass.ts).order_by(LoopPass.id.desc()).first()
        idle = last is None or (now - (last[0] if last[0].tzinfo else last[0].replace(tzinfo=timezone.utc))).total_seconds() > 180
    except Exception:
        idle = False
    if idle:
        from backend.stratus import service as S
        c = S.prom_capacity(now, d)
        if c:
            st["capacity"] = c
    try:
        st["usage"] = E.ev("usage.tick", now, {"nodes": prom.node_usage()})
    except Exception:
        st["usage"] = None
    return E.ev("metrics.tick", now, d)


@app.websocket("/ws/events")
async def events(ws: WebSocket, token: str = "", since_minutes: float = 0, stratus: int = 0):
    claims = auth.read_token(token)
    if claims is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    cur, watched = cursors(), {}
    if since_minutes > 0:          # backfill a short window, e.g. after a reconnect
        t0 = datetime.now(timezone.utc) - timedelta(minutes=since_minutes)
        with get_session(SESSION_FACTORY) as s:
            for name, model, _ in STREAMS:
                first = s.query(model.id).filter(model.ts >= t0).order_by(model.id).limit(1).scalar()
                if first:
                    cur[name] = first - 1
    # stratus=1 (the Stratus dashboard): also the dashboard events + live Prometheus ticks. Off by default so
    # the existing message sequence is unchanged for other clients.
    stratus = (await asyncio.to_thread(stratus_cursors)) if stratus else None
    await ws.send_json({"type": "hello", "user": claims["sub"], "role": claims.get("role", "viewer"), "cursors": cur,
                        "serverTs": datetime.now(timezone.utc).isoformat()})
    try:
        while True:
            batch = await asyncio.to_thread(poll, cur, watched, stratus)
            t = (await asyncio.to_thread(prom_tick, stratus)) if stratus is not None else None
            if t:
                batch.append(t)
                if stratus.get("usage"):
                    batch.append(stratus.pop("usage"))
                if stratus.get("capacity"):
                    batch.append(stratus.pop("capacity"))
            sent = datetime.now(timezone.utc).isoformat()
            for e in batch:
                e.setdefault("serverTs", sent)            # every message carries the server time (H13)
                await ws.send_json(e)
            await asyncio.sleep(settings.api_ws_poll_seconds)
    except (WebSocketDisconnect, RuntimeError):
        return


# Dashboard (in-cluster deployment, plan a): the built frontend (frontend/dist) is served by this same process,
# so one TLS NodePort carries both. Every /api and /ws route is matched first; anything else falls back to
# index.html (client-side routing). The dashboard itself shows nothing without a JWT login.
DIST = Path(os.environ.get("DASHBOARD_DIST", Path(__file__).resolve().parent.parent / "frontend" / "dist"))
if (DIST / "index.html").exists():
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    if (DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def dashboard(path: str):
        if path.startswith(("api/", "ws/")):
            raise HTTPException(404, "not found")
        f = (DIST / path).resolve()
        if path and f.is_file() and DIST.resolve() in f.parents:
            return FileResponse(f)
        return FileResponse(DIST / "index.html")


if __name__ == "__main__":
    import uvicorn
    # BACKEND_HOST / BACKEND_PORT / TLS_CERT / TLS_KEY: in the cluster 0.0.0.0:8443 with the self-signed cert;
    # on the laptop the defaults (127.0.0.1:8000, plain HTTP, local only).
    tls = {"ssl_certfile": os.environ["TLS_CERT"], "ssl_keyfile": os.environ["TLS_KEY"]} if os.environ.get("TLS_CERT") else {}
    uvicorn.run("backend.main:app", host=os.environ.get("BACKEND_HOST", "127.0.0.1"),
                port=int(os.environ.get("BACKEND_PORT", "8000")), **tls)
