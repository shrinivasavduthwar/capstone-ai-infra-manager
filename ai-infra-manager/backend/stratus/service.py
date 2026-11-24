"""Queries shared by the REST routes, the live WebSocket stream and the replay exporter. Read-only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.config import settings
from core.db import Action, AgentReportRow, DecisionRow, InfraEvent, LoopPass, Metric
from backend.stratus import events as E
from backend.stratus import explain as ex

SLA_MS = round(settings.sla_p95_seconds * 1000)


def j_pass(p: LoopPass) -> dict:
    return {"id": p.id, "ts": E.iso(p.ts), "decision_id": p.decision_id, "policy": p.policy, "mode": p.mode,
            "pass_ms": p.pass_ms, "decide_ms": p.decide_ms, "summary": p.summary or {}}


def j_action(a: Action) -> dict:
    return {"id": a.id, "ts": E.iso(a.ts), "decision_id": a.decision_id, "action": a.action, "params": a.params or {},
            "requested_by": a.requested_by, "actor": a.actor, "actor_role": a.actor_role, "mode": a.mode, "dry_run": a.dry_run, "status": a.status,
            "message": a.message, "verified": a.verified, "before": a.before or {}, "after": a.after or {},
            "s3_key": a.s3_key}


def login_series(s, t0, t1) -> list[dict]:
    rows = s.query(Metric.ts, Metric.extra).filter(Metric.ts >= t0, Metric.ts <= t1).order_by(Metric.ts).all()
    return [{"ts": E.iso(ts), "login_failures": (extra or {}).get("login_failures") or {}} for ts, extra in rows]


def explain_decision(s, d: DecisionRow, now: datetime, with_outcome: bool = True) -> dict:
    p = s.query(LoopPass).filter(LoopPass.decision_id == d.id).first()
    acts = s.query(Action).filter(Action.decision_id == d.id).order_by(Action.id).all()
    act = next((a for a in acts if a.requested_by == "agent"), acts[0] if acts else None)
    summary = p.summary if p else None
    dec = {"id": d.id, "ts": E.iso(d.ts), "action": d.action, "params": d.params or {}, "mode": d.mode,
           "policy": d.policy}
    ja = j_action(act) if act else None
    out = ex.explain(dec, summary, ja, SLA_MS)
    if with_outcome and d.action != "wait":
        t_act = act.ts if act else d.ts
        win = s.query(LoopPass).filter(LoopPass.ts > t_act, LoopPass.ts <= t_act + timedelta(seconds=ex.WINDOW_END_S + 30)) \
            .order_by(LoopPass.ts).all()
        ls = login_series(s, t_act - timedelta(seconds=60), t_act + timedelta(seconds=ex.WINDOW_END_S + 30)) \
            if d.action == "block_ip" else None
        out["result"] = E.outcome_for(dec, ja, summary, [j_pass(w) for w in win], now, SLA_MS, ls)
    out["pass_id"] = p.id if p else None
    out["actions"] = [j_action(a) for a in acts]
    return out


def decisions_view(s, limit: int = 100, include_waits: bool = False, now: datetime | None = None,
                   since: datetime | None = None, until: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    q = s.query(DecisionRow)
    if since:
        q = q.filter(DecisionRow.ts >= since)
    if until:
        q = q.filter(DecisionRow.ts <= until)
    if not include_waits:
        q = q.filter(DecisionRow.action != "wait")
    rows = q.order_by(DecisionRow.id.desc()).limit(limit).all()
    items = [explain_decision(s, d, now) for d in rows]
    pq = s.query(LoopPass)
    if since:
        pq = pq.filter(LoopPass.ts >= since)
    if until:
        pq = pq.filter(LoopPass.ts <= until)
    checks = pq.count()
    acted = [i for i in items if i["action"] != "wait" and i["status"] in ex.EXECUTED + ("rolled_back",)]
    states = [((i.get("result") or {}).get("state")) for i in acted]
    recommended = sum(1 for i in items if i["action"] != "wait" and i["status"] == "recommended")
    summary = {"checks": checks, "shown": len(items), "acted": len(acted), "recommended": recommended,
               "worked": states.count("worked"), "partly": states.count("partly"), "didnt": states.count("didnt"),
               "checking": states.count("checking"), "not_judged": states.count("not_judged"),
               "note": f"counts over the newest {limit} decisions shown" if len(rows) >= limit else None}
    return {"items": items, "summary": summary}


def blocks(s, now: datetime, hours: float = 24) -> list[dict]:
    rows = (s.query(Action).filter(Action.action == "block_ip", Action.status == "success",
                                   Action.ts >= now - timedelta(hours=hours)).order_by(Action.ts.desc()).all())
    out = []
    for a in rows:
        d = s.get(DecisionRow, a.decision_id) if a.decision_id else None
        exp = explain_decision(s, d, now, with_outcome=False) if d else None
        ev = E.block_event(j_action(a), exp)["data"]
        exp_at = E.to_dt(ev["expiresAt"]) if ev["expiresAt"] else None
        ev["active"] = bool(exp_at and exp_at > now)
        ev["reasonText"] = next((r for r in (d.reasons or []) if "failed logins" in r), None) if d else None
        out.append(ev)
    return out


REPORT_AGENTS = ("security", "cost")


def reports_by_pass(s, passes: list) -> dict:
    """{pass id: {agent: findings}}: the security / cost agent reports written by each pass (same n_log commit;
    matched by the nearest report within 60 s of the pass). Read-only; {} where none are recorded."""
    if not passes:
        return {}
    t0, t1 = passes[0].ts - timedelta(seconds=60), passes[-1].ts + timedelta(seconds=60)
    try:
        rows = (s.query(AgentReportRow.ts, AgentReportRow.agent, AgentReportRow.findings)
                .filter(AgentReportRow.agent.in_(REPORT_AGENTS), AgentReportRow.ts >= t0, AgentReportRow.ts <= t1)
                .order_by(AgentReportRow.ts).all())
    except Exception:
        s.rollback()
        return {}
    by_agent: dict = {}
    for ts, agent, f in rows:
        by_agent.setdefault(agent, []).append((E.to_dt(ts), f))
    out = {}
    for p in passes:
        pt = E.to_dt(p.ts)
        rep = {}
        for agent, lst in by_agent.items():
            best = min(lst, key=lambda x: abs((x[0] - pt).total_seconds()))
            if abs((best[0] - pt).total_seconds()) <= 60:
                rep[agent] = best[1]
        out[p.id] = rep
    return out


def history(s, t0: datetime, t1: datetime, now: datetime, include_steps: bool = False,
            prom_series: dict | None = None, prom_capacity_ok: bool = False) -> list[dict]:
    """Every dashboard event between t0 and t1, in time order (the live snapshot AND the replay exporter)."""
    passes = s.query(LoopPass).filter(LoopPass.ts >= t0, LoopPass.ts <= t1).order_by(LoopPass.ts).all()
    dids = [p.decision_id for p in passes if p.decision_id]
    acts = s.query(Action).filter(Action.decision_id.in_(dids)).all() if dids else []
    by_d: dict[int, list] = {}
    for a in acts:
        by_d.setdefault(a.decision_id, []).append(j_action(a))
    reps = reports_by_pass(s, passes)
    out = []
    for p in passes:
        out += E.pass_events(j_pass(p), by_d.get(p.decision_id, []), SLA_MS, include_steps=include_steps,
                             reports=reps.get(p.id))
    # outcomes of executed decisions, at action + window end
    for p in passes:
        d = (p.summary or {}).get("decision") or {}
        if not d.get("id") or d.get("action") in (None, "wait"):
            continue
        a = next((x for x in by_d.get(p.decision_id, []) if x["status"] in ("success", "rolled_back")), None)
        if not a:
            continue
        t_res = E.to_dt(a["ts"]) + timedelta(seconds=ex.WINDOW_END_S)
        if t_res > now or t_res > t1 + timedelta(seconds=ex.WINDOW_END_S):
            continue
        row = s.get(DecisionRow, d["id"])
        if row is None:
            continue
        res = explain_decision(s, row, now)["result"]
        out.append(E.ev("decision.verified", t_res, {"decisionId": d["id"], "outcome": res}))
    # blocks (also ones made before the window or without a loop decision) and their expiries
    seen = {e["data"].get("actionId") for e in out if e["type"] == "block.created"}
    for a in s.query(Action).filter(Action.action == "block_ip", Action.status == "success",
                                    Action.ts >= t0 - timedelta(hours=1), Action.ts <= t1).all():
        b = E.block_event(j_action(a))
        if E.to_dt(a.ts) < t0:
            b["ts"] = b["serverTs"] = E.iso(t0)
        if a.id not in seen and (not b["data"]["expiresAt"] or E.to_dt(b["data"]["expiresAt"]) > t0):
            out.append(b)
        if b["data"]["expiresAt"] and E.to_dt(b["data"]["expiresAt"]) <= t1:
            out.append(E.ev("block.expired", b["data"]["expiresAt"], {"ip": b["data"]["ip"], "actionId": a.id}))
    try:
        for r in s.query(InfraEvent).filter(InfraEvent.ts >= t0, InfraEvent.ts <= t1).order_by(InfraEvent.ts).all():
            out.append(infra_event(r))
    except Exception:          # a database from before infra_events existed (older backend): no recorded infra events
        s.rollback()
    # capacity from Prometheus only when no loop pass in the window gives it (loop idle; never mixed with passes)
    out += prom_ticks(prom_series, capacity=prom_capacity_ok and not passes)
    out.sort(key=lambda e: e["ts"])
    return out


def prom_capacity(ts, d: dict) -> dict | None:
    """capacity.updated from Prometheus alone (ready app copies over ready web machines x the measured per-copy
    rate), for when NO loop pass gives the exact per-machine figure (loop idle). None when an input is missing."""
    from backend.stratus import capacity as cap_mod
    rps = cap_mod.capacity_rps(ready_pods=d.get("ready"), ready_machines=d.get("machines"))
    if rps is None:
        return None
    return E.ev("capacity.updated", ts, {"rps": rps, "podsPerNode": None, "ready": d.get("ready"),
                                        "machines": d.get("machines"), "source": "prometheus"})


def prom_ticks(series: dict | None, capacity: bool = False) -> list[dict]:
    """Prometheus range series -> metrics.tick events (one per sample time; a missing series stays missing).
    capacity=True also emits capacity.updated per sample (only when no loop pass covers the window)."""
    if not series:
        return []
    by_t: dict[float, dict] = {}
    for key in ("rps", "p95_ms", "ready", "spec", "machines"):
        for t, v in series.get(key, []):
            by_t.setdefault(t, {"source": "prometheus"})[key] = v
    for t, v in series.get("err", []):
        d = by_t.setdefault(t, {"source": "prometheus"})
        if d.get("rps"):
            d["error_pct"] = round(100 * v / d["rps"], 2)
    out = []
    for t, d in sorted(by_t.items()):
        ts = datetime.fromtimestamp(t, timezone.utc)
        out.append(E.ev("metrics.tick", ts, d))
        c = prom_capacity(ts, d) if capacity else None
        if c:
            out.append(c)
    return out


def infra_event(r: InfraEvent) -> dict:
    return E.ev(r.kind, r.ts, {**(r.data or {}), "name": r.name, "node": r.node, "decisionId": r.decision_id,
                               "recorded": True, "eventId": r.id})
