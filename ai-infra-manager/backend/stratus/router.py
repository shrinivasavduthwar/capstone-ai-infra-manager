"""/api/stratus routes for the dashboard. Read-only except two Operator-only POSTs:

  POST /api/stratus/actions        -> backend/stratus/operator.py -> core.actions.execute (guarded, audited)
  POST /api/stratus/faults/{name}  -> disabled (FAULT_LAB_LIVE=false); even when on: 501, see docs/dashboard_plan.md

Every state-changing route checks the role on the SERVER (require_operator); hiding a button is not security.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import or_

from backend import auth
from backend.stratus import events as E
from backend.stratus import service as S
from core.config import settings
from core.db import Action, DecisionRow, LoopPass, get_session

ROOT = Path(__file__).resolve().parents[2]
REPLAYS = ROOT / "experiments" / "replays"
router = APIRouter(prefix="/api/stratus")
RANK = {"viewer": 0, "operator": 1, "admin": 2}
OPERATOR_ONLY = "You need the Operator role to do this."


def sf():
    from backend import main
    return main.SESSION_FACTORY


def user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    claims = auth.read_token(authorization.split(" ", 1)[1])
    if claims is None:
        raise HTTPException(401, "invalid or expired token")
    return {"username": claims["sub"], "role": claims.get("role", "viewer")}


def require_operator(u=Depends(user)) -> dict:
    if RANK.get(u["role"], 0) < RANK["operator"]:
        raise HTTPException(403, OPERATOR_ONLY)
    return u


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ---------------- config / snapshot ----------------

@router.get("/config")
def config(u=Depends(user)):
    out = E.config_public(settings)
    with get_session(sf()) as s:
        p = s.query(LoopPass).order_by(LoopPass.id.desc()).first()
    fresh = p is not None and (now_utc() - E.to_dt(p.ts)).total_seconds() < 180
    # the mode of a RUNNING loop is the one in its newest pass; an idle loop shows the configured mode (not the
    # mode of an old run, e.g. the autonomous pilot)
    out["live_mode"] = p.mode if fresh else settings.mode
    out["live_policy"] = p.policy if fresh else settings.decision_policy
    out["loop_active"] = fresh
    out["last_pass"] = E.iso(p.ts) if p else None
    out["fault_lab_live"] = os.environ.get("FAULT_LAB_LIVE", "false").lower() == "true"
    out["infra_watch"] = _watch_state()
    from backend.stratus import test_traffic
    out["test_traffic"] = test_traffic.state()          # scripts/demo_traffic.sh, read-only
    return out


def _watch_state():
    from backend.stratus import infra
    w = infra.WATCH
    return {"enabled": w is not None and w.running, "error": None if w is None else w.error}


@router.get("/history")
def history(minutes: float = Query(30, gt=0, le=240), steps: bool = False, u=Depends(user)):
    """Snapshot for the live view: every dashboard event of the last `minutes` (Prometheus series when
    reachable), then the WebSocket sends what follows."""
    from backend.stratus import prom
    now = now_utc()
    t0 = now - timedelta(minutes=minutes)
    series, why = None, None
    try:
        series = prom.series(t0.timestamp(), now.timestamp(), 15)
    except Exception as e:
        why = f"Prometheus unreachable ({type(e).__name__}); traffic from loop passes only"
    with get_session(sf()) as s:
        # live only: with no loop pass in the window, the capacity line comes from Prometheus (exports never do this)
        evs = S.history(s, t0, now, now, include_steps=steps, prom_series=series, prom_capacity_ok=True)
    return {"now": E.iso(now), "from": E.iso(t0), "events": evs, "prometheus": series is not None, "why": why,
            "machines": machines_snapshot()}


def machines_snapshot() -> dict:
    from backend.stratus import infra, prom
    w = infra.WATCH
    snap = w.snapshot() if (w and w.running) else None
    source = "watch"
    if snap is None:
        try:
            now = time.time()
            r = prom.infra_range(now - 45, now, 15)
            last = r["initial"]
            # apply the events to get the newest state
            nodes = {n["name"]: n for n in last["nodes"]}
            pods = {p["name"]: p for p in last["pods"]}
            for _, kind, d in r["events"]:
                obj, st = kind.split(".")
                tgt = nodes if obj == "node" else pods
                if st == "removed":
                    tgt.pop(d["name"], None)
                else:
                    tgt.setdefault(d["name"], {**d})["state"] = st
            snap = {"available": True, "nodes": list(nodes.values()), "pods": list(pods.values())}
            source = "kube-state-metrics"
        except Exception as e:
            return {"available": False, "why": f"no infra watch and Prometheus unreachable ({type(e).__name__})",
                    "nodes": [], "pods": []}
    try:
        usage = prom.node_usage()
    except Exception:
        usage = {}
    for n in snap["nodes"]:
        n["usage"] = usage.get(n["name"])
        if not n.get("instanceType"):
            n["instanceType"] = prom.TYPE_BY_ROLE.get(n.get("role"))
            n["instanceTypeSource"] = "cluster setup (node label not available)"
    snap["source"] = source
    return snap


@router.get("/machines")
def machines(u=Depends(user)):
    return machines_snapshot()


# ---------------- decisions ----------------

@router.get("/decisions")
def decisions(limit: int = Query(100, gt=0, le=1000), include_waits: bool = False, since: str | None = None,
              until: str | None = None, u=Depends(user)):
    t0 = E.to_dt(since) if since else None
    t1 = E.to_dt(until) if until else None
    with get_session(sf()) as s:
        return S.decisions_view(s, limit, include_waits, now_utc(), t0, t1)


@router.get("/decisions/{did}")
def decision(did: int, u=Depends(user)):
    with get_session(sf()) as s:
        d = s.get(DecisionRow, did)
        if d is None:
            raise HTTPException(404, "no such decision")
        out = S.explain_decision(s, d, now_utc())
        p = s.query(LoopPass).filter(LoopPass.decision_id == did).first()
        if p is not None:     # 10 minutes before the decision, for the "What it saw" mini chart
            prior = s.query(LoopPass).filter(LoopPass.ts >= p.ts - timedelta(minutes=10), LoopPass.ts <= p.ts) \
                .order_by(LoopPass.ts).all()
            out["saw"]["series"] = [{"ts": E.iso(x.ts), "rps": ((x.summary or {}).get("demand") or {}).get("rps_1m"),
                                     "p95": ((x.summary or {}).get("demand") or {}).get("p95")} for x in prior]
        return out


@router.post("/decisions/{did}/explain")
def explain_more(did: int, u=Depends(user)):
    """Optional 'Explain more' (LLM chain with the grounding check; offline fallback = the record's own text)."""
    from backend import llm
    return llm.explain_decision(did)


# ---------------- security ----------------

@router.get("/security")
def security(hours: float = Query(24, gt=0, le=24 * 14), u=Depends(user)):
    from core.db import AgentReportRow
    now = now_utc()
    with get_session(sf()) as s:
        bl = S.blocks(s, now, hours)
        rep = s.query(AgentReportRow).filter(AgentReportRow.agent == "security").order_by(AgentReportRow.id.desc()).first()
        refused = (s.query(Action).filter(Action.action == "block_ip", Action.status.in_(("rejected", "failed")),
                                          Action.ts >= now - timedelta(hours=hours)).order_by(Action.id.desc()).limit(20).all())
    f = (rep.findings or {}) if rep else {}
    scan = f.get("image_scan") or f.get("trivy") or None
    return {"now": E.iso(now), "blocks": bl, "active": [b for b in bl if b["active"]],
            "refused": [S.j_action(a) for a in refused],
            "report": None if rep is None else {"ts": E.iso(rep.ts), "status": rep.status, "counts": f.get("counts"),
                                                "findings": (f.get("findings") or [])[:30], "scan": scan},
            "unblock_available": False,
            "unblock_why": "core/actions.py has no unblock action; blocks expire on their TTL"}


# ---------------- audit ----------------

@router.get("/audit")
def audit(limit: int = Query(500, gt=0, le=20000), actor: str | None = None, action: str | None = None,
          status: str | None = None, since: str | None = None, until: str | None = None, format: str = "json",
          u=Depends(user)):
    with get_session(sf()) as s:
        q = s.query(Action)
        if actor:
            q = q.filter(or_(Action.requested_by == actor, Action.actor == actor))
        if action:
            q = q.filter(Action.action == action)
        if status:
            q = q.filter(Action.status == status)
        if since:
            q = q.filter(Action.ts >= E.to_dt(since))
        if until:
            q = q.filter(Action.ts <= E.to_dt(until))
        rows = [S.j_action(a) for a in q.order_by(Action.id.desc()).limit(limit).all()]
        facets = {"actors": sorted({r for (r,) in s.query(Action.requested_by).distinct()}
                                    | {r for (r,) in s.query(Action.actor).distinct() if r}),
                  "actions": sorted({r for (r,) in s.query(Action.action).distinct()}),
                  "statuses": sorted({r for (r,) in s.query(Action.status).distinct()})}
    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "time_utc", "actor", "action", "params", "status", "verified", "decision_id", "mode",
                    "dry_run", "message", "s3_key", "actor_user", "actor_role"])
        for r in rows:
            w.writerow([r["id"], r["ts"], r["requested_by"], r["action"], json.dumps(r["params"]), r["status"],
                        r["verified"], r["decision_id"], r["mode"], r["dry_run"], r["message"], r["s3_key"],
                        r["actor"] or "", r["actor_role"] or ""])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=audit_log.csv"})
    return {"items": rows, "facets": facets}


# ---------------- forecast accuracy ----------------

@router.get("/forecast")
def forecast(hours: float = Query(2, gt=0, le=48), until: str | None = None, u=Depends(user)):
    """Each usable forecast (peak expected within its horizon) vs the measured maximum over that horizon."""
    t1 = E.to_dt(until) if until else now_utc()
    t0 = t1 - timedelta(hours=hours)
    with get_session(sf()) as s:
        ps = s.query(LoopPass).filter(LoopPass.ts >= t0, LoopPass.ts <= t1).order_by(LoopPass.ts).all()
    return forecast_accuracy([S.j_pass(p) for p in ps])


def forecast_accuracy(passes: list[dict]) -> dict:
    pts = [(E.to_dt(p["ts"]), ((p["summary"].get("demand") or {}).get("rps_1m")),
            ((p["summary"].get("monitoring") or {}).get("forecast") or {})) for p in passes]
    rows, errs, within = [], [], []
    for i, (t, rps, fc) in enumerate(pts):
        if not fc.get("usable") or fc.get("rps_peak") is None or not fc.get("horizon_s"):
            continue
        h = timedelta(seconds=fc["horizon_s"])
        if not pts or pts[-1][0] < t + h:
            continue           # the horizon is not over yet: nothing to compare
        fut = [r for (tt, r, _) in pts[i + 1:] if t < tt <= t + h and r is not None]
        if not fut:
            continue
        actual = max(fut)
        pred = fc["rps_peak"]
        row = {"ts": E.iso(t), "predicted_peak": pred, "actual_max": round(actual, 2), "trusted": fc.get("trusted"),
               "model": fc.get("model"), "val_mae": fc.get("val_mae_at_peak")}
        rows.append(row)
        if actual > 0:
            errs.append(abs(pred - actual) / actual)
        if fc.get("val_mae_at_peak") is not None:
            within.append(abs(pred - actual) <= fc["val_mae_at_peak"])
    errs.sort()
    last = next((fc for (_, _, fc) in reversed(pts) if fc), None)
    actual_series = [{"ts": E.iso(t), "rps": r} for (t, r, _) in pts]
    return {"rows": rows, "actual": actual_series,
            "typical_error_pct": round(100 * errs[len(errs) // 2], 1) if errs else None,
            "within_val_mae_pct": round(100 * sum(within) / len(within)) if within else None,
            "compared": len(rows), "latest": last}


# ---------------- AI activity ----------------

@router.get("/activity")
def activity(limit: int = Query(20, gt=0, le=200), u=Depends(user)):
    with get_session(sf()) as s:
        ps = s.query(LoopPass).order_by(LoopPass.id.desc()).limit(limit).all()
        ps = list(reversed(ps))
        reps = S.reports_by_pass(s, ps)
        out = []
        for p in ps:
            out += [e for e in E.pass_events(S.j_pass(p), [], S.SLA_MS, include_steps=True, reports=reps.get(p.id))
                    if e["type"] in ("pass.summary", "ai.step", "ai.idle")]
    return {"events": out}


# ---------------- replays / results / faults ----------------

_REPLAY_META: dict = {}


@router.get("/replays")
def replays(u=Depends(user)):
    out = []
    for f in sorted(REPLAYS.glob("*.json")):
        st = f.stat().st_mtime
        if f.name not in _REPLAY_META or _REPLAY_META[f.name][0] != st:
            try:
                meta = json.loads(f.read_text()).get("meta", {})
            except (OSError, ValueError):
                continue
            _REPLAY_META[f.name] = (st, meta)
        out.append({"file": f.stem, **_REPLAY_META[f.name][1]})
    return out


@router.get("/replays/{name}")
def replay_file(name: str, u=Depends(user)):
    if not re.fullmatch(r"[\w.-]+", name):
        raise HTTPException(400, "bad name")
    f = REPLAYS / f"{name}.json"
    if not f.is_file():
        raise HTTPException(404, "no such recorded run")
    return Response(f.read_text(), media_type="application/json")


FAULT_EPISODES = [
    {"id": "dead-node", "title": "A machine stops", "fault": "stop-node", "recovered_s": 141, "without_agent_s": 373,
     "what": "A worker was stopped. The agent replaced the machine (replace_node) and all app copies were back "
             "after 2 min 21 s. Without the agent (Day 3) it took 6 min 13 s.",
     "source": "experiments/results/day4_live.md (Day 4 e); fault_log.csv stop-node (Day 3)", "replay": "day4_e_dead_node"},
    {"id": "bad-version", "title": "A bad version is deployed", "fault": "broken-deploy", "recovered_s": 30,
     "what": "A crashing version (web:v2-broken) was deployed. The agent rolled back to the last known-good "
             "version 30 s after the fault.", "source": "experiments/results/day7_live.md (re-test b, action 225)",
     "replay": "day7r_bad_version"},
    {"id": "memory-leak", "title": "A memory leak", "fault": "memory-leak", "recovered_s": 72,
     "what": "A leaking version made app copies run out of memory repeatedly. The agent rolled back 72 s after the "
             "fault.", "source": "experiments/results/day7_live.md (fault c re-run, action 230)", "replay": "day7c_memory_leak"},
    {"id": "brute-force", "title": "A password-guessing attack", "fault": "brute-force", "recovered_s": 25,
     "what": "One address sent 300 failed logins. The security agent blocked it 25 s after the attack began "
             "(block_ip, 30 min, auto-expires).", "source": "experiments/results/day7_live.md (re-test f, action 226)",
     "replay": "day7r_brute_force"},
]


@router.get("/faults")
def faults(u=Depends(user)):
    live = os.environ.get("FAULT_LAB_LIVE", "false").lower() == "true"
    available = {r["file"] for r in replays(u)} if REPLAYS.exists() else set()
    return {"live_enabled": live, "live_available": False,
            "live_why": ("Injecting a fault is an infrastructure change that core/actions.py does not offer, and new "
                         "action types are not allowed; faults stay CLI-only experiment scripts."),
            "never_from_ui": ["Kill a machine", "Simulate an attack"],
            "episodes": [{**e, "replay_available": e["replay"] in available} for e in FAULT_EPISODES]}


@router.post("/faults/{name}")
def inject_fault(name: str, u=Depends(require_operator)):
    if os.environ.get("FAULT_LAB_LIVE", "false").lower() != "true":
        raise HTTPException(403, "Live fault injection is off (FAULT_LAB_LIVE=false).")
    raise HTTPException(501, "Not available: fault injection would need an infrastructure path outside core/actions.py.")


@router.post("/faults-stop")
def stop_faults(u=Depends(require_operator)):
    if os.environ.get("FAULT_LAB_LIVE", "false").lower() != "true":
        raise HTTPException(403, "Live fault injection is off (FAULT_LAB_LIVE=false).")
    raise HTTPException(501, "Not available: no live faults can be started from the dashboard.")


# ---------------- what-if ----------------

class WhatIf(BaseModel):
    rps: float = Field(ge=0, le=10000)
    pods: int = Field(ge=0, le=100)
    workers: int = Field(ge=0, le=10)
    lose_machine: bool = False


@router.post("/whatif")
def what_if(body: WhatIf, u=Depends(user)):
    from backend.stratus import whatif
    return whatif.run(body.rps, body.pods, body.workers, body.lose_machine, S.SLA_MS)


# ---------------- ask the AI ----------------

class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


IP = r"(\d{1,3}(?:\.\d{1,3}){3})"


QUESTION = re.compile(r"^\s*(why|what|when|where|which|who|how|is|are|was|were|did|does|do|has|have|had)\b", re.I)
WHATIF = re.compile(r"\bwhat\s+if\b|\bwhat\s+would\s+happen\b|\bsuppose\b|\bimagine\b|^\s*if\b|\bwould\s+(?:we|it|the\s+app)\b.*\b(?:cope|handle|meet|be\s+ok)", re.I)
MULT = {"double": 2.0, "doubles": 2.0, "doubled": 2.0, "triple": 3.0, "triples": 3.0, "tripled": 3.0,
        "halve": 0.5, "halves": 0.5, "halved": 0.5}


def detect_whatif(text: str) -> dict | None:
    """A what-if question -> inputs for the read-only twin What-If (None = not a what-if question).
    Missing values are taken from the newest loop pass; relative traffic ("doubles", "+50%") is applied to it."""
    t = text.lower()
    if not WHATIF.search(t):
        return None
    out: dict = {"rps": None, "rps_factor": None, "pods": None, "workers": None, "lose_machine": False}
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:req(?:uests)?\s*/\s*s|req/s|rps|requests?\s+(?:per|a)\s+second)", t)
    if m:
        out["rps"] = float(m.group(1))
    else:
        m = re.search(r"traffic\b[^.?!]*?\b(" + "|".join(MULT) + r")\b", t) or re.search(r"\b(" + "|".join(MULT) + r")\b[^.?!]*\btraffic", t)
        if m:
            out["rps_factor"] = MULT[m.group(1)]
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:x|times)\b[^.?!]*traffic|traffic\b[^.?!]*?\b(\d+(?:\.\d+)?)\s*(?:x|times)\b", t)
        if m:
            out["rps_factor"] = float(m.group(1) or m.group(2))
        m = re.search(r"traffic\b[^.?!]*?\b(?:rises|grows|goes\s+up|increases|jumps)\s+(?:by\s+)?(\d+(?:\.\d+)?)\s*%", t)
        if m:
            out["rps_factor"] = 1 + float(m.group(1)) / 100
        m = re.search(r"traffic\b[^.?!]*?\b(?:falls|drops|goes\s+down|decreases)\s+(?:by\s+)?(\d+(?:\.\d+)?)\s*%", t)
        if m:
            out["rps_factor"] = max(0.0, 1 - float(m.group(1)) / 100)
    m = re.search(r"(\d+)\s*(?:app\s*cop(?:y|ies)|pods?|replicas?|copies)\b", t)
    if m:
        out["pods"] = int(m.group(1))
    m = re.search(r"(\d+)\s*(?:extra\s+|more\s+)?(?:worker|worker\s+machine|machine|node)s?\b", t)
    if m:
        out["workers"] = int(m.group(1))
    if re.search(r"\b(lose|lost|loses|fails?|dies|goes\s+down|crash(?:es)?)\b[^.?!]*\b(worker|machine|node)\b|\b(worker|machine|node)\b[^.?!]*\b(fails?|dies|goes\s+down|crash(?:es)?|is\s+lost)\b", t):
        out["lose_machine"] = True
    if all(out[k] is None for k in ("rps", "rps_factor", "pods", "workers")) and not out["lose_machine"]:
        return None      # "what if ..." with nothing the twin can vary -> normal grounded answer
    return out


def _latest_state() -> dict | None:
    """Newest loop pass: traffic and setup (read-only)."""
    with get_session(sf()) as s:
        p = s.query(LoopPass).order_by(LoopPass.id.desc()).first()
        if p is None:
            return None
        sm = p.summary or {}
        st, dm = sm.get("state") or {}, sm.get("demand") or {}
        return {"ts": p.ts, "rps": dm.get("rps_1m"), "pods": st.get("replicas_spec"), "workers": st.get("workers_ready")}


def answer_whatif(w: dict, latest: dict | None, sla_ms: int) -> dict:
    """Answer a what-if question with the twin's numbers only, labelled as a twin estimate."""
    from backend.stratus import whatif
    base = latest or {}
    notes = []
    rps = w["rps"]
    if rps is None:
        if base.get("rps") is None:
            return {"answer": "I can't run that what-if: no traffic value was given and no recent loop check has a "
                              "measured request rate. Ask with a number, e.g. \"what if traffic is 250 req/s?\"",
                    "cited_decision_ids": [], "source": "twin", "grounded": True}
        rps = float(base["rps"]) * (w["rps_factor"] or 1.0)
        notes.append(f"traffic {'= ' if not w['rps_factor'] else ''}{base['rps']:.0f} req/s measured at "
                     f"{base['ts']:%H:%M} UTC" + (f" × {w['rps_factor']:g}" if w["rps_factor"] else ""))
    pods = w["pods"] if w["pods"] is not None else base.get("pods")
    workers = w["workers"] if w["workers"] is not None else base.get("workers")
    if pods is None or workers is None:
        return {"answer": "I can't run that what-if: the current setup is not recorded. Say how many app copies and "
                          "workers to assume.", "cited_decision_ids": [], "source": "twin", "grounded": True}
    if w["pods"] is None or w["workers"] is None:
        notes.append(f"setup from the newest check: {base.get('pods')} app copies, {base.get('workers')} workers")
    lo, hi = whatif.LIMITS["rps"]
    if not lo <= rps <= hi or not 1 <= pods <= 10 or not 0 <= workers <= 2:
        notes.append(f"clamped to the twin's validated range (10–340 req/s, 1–10 app copies, 0–2 workers)")
    r = whatif.run(rps, pods, workers, w["lose_machine"], sla_ms)
    if not r.get("available"):
        return {"answer": f"The twin can't answer that: {r.get('why')}.", "cited_decision_ids": [], "source": "twin",
                "grounded": True}
    c, n, i = r["current"], r["needed"], r["input"]
    meets = c["p95_ms"] <= sla_ms
    def setup(x: dict) -> str:
        return (f"{x['app_copies']} app cop{'y' if x['app_copies'] == 1 else 'ies'} and "
                f"{x['workers']} worker{'' if x['workers'] == 1 else 's'}")

    txt = (f"Twin estimate (simulation only — nothing is changed): at {i['rps']:.0f} req/s with {setup(c)}"
           + (" (after losing one worker)" if i["lose_machine"] else "")
           + f", the expected p95 is about {c['p95_ms']} ms — {'within' if meets else 'above'} the {sla_ms} ms target.")
    if n:
        same = n["app_copies"] == c["app_copies"] and n["workers"] == c["workers"]
        cost = ("" if n["worker_usd_per_hour"] == c["worker_usd_per_hour"] else
                f", worker cost ${n['worker_usd_per_hour']:.3f}/h vs ${c['worker_usd_per_hour']:.3f}/h now")
        txt += (" That is already the smallest setup that meets the target." if same else
                f" The smallest setup that meets the target is {setup(n)} (p95 about {n['p95_ms']} ms{cost}).")
    else:
        txt += f" {r['needed_why']}"
    if notes:
        txt += " Assumed: " + "; ".join(notes) + "."
    txt += " Twin v1 is a steady-state model and is optimistic during fast ramps."
    return {"answer": txt, "cited_decision_ids": [], "source": "twin", "grounded": True,
            "whatif": {"input": i, "current": c, "needed": n, "sla_ms": sla_ms}}


def detect_intent(text: str) -> dict | None:
    """Deterministic: a state-changing request becomes a PROPOSED action (never executed here).
    A question ("Why did the AI add a machine?") is never a request."""
    t = text.lower()
    if QUESTION.match(t):
        return None
    m = re.search(r"(?:scale|set|go)\b.*?\bto\s+(\d+)\s*(?:app\s*cop(?:y|ies)|pods?|replicas?)", t)
    if m:
        return {"action": "scale_pods", "params": {"replicas": int(m.group(1))},
                "title": f"Set app copies to {m.group(1)}?",
                "body": "The app runs this many identical copies. You can change it back the same way."}
    if re.search(r"\b(add|start|launch)\b.*\b(machine|worker|node)\b", t):
        return {"action": "scale_nodes", "params": {"delta": 1}, "title": "Add a machine?",
                "body": "Starts one more worker (about 1–2 minutes) and adds its cost per hour. It can be removed later."}
    if re.search(r"\b(remove|stop|drop)\b.*\b(machine|worker|node)\b", t):
        return {"action": "scale_nodes", "params": {"delta": -1}, "title": "Remove a machine?",
                "body": "Moves its app copies to other machines first, then stops it. Response time may rise if traffic grows."}
    m = re.search(r"\bblock\b.*?" + IP + r"(?:.*?(\d+)\s*min)?", t)
    if m:
        ttl = int(m.group(2)) if m.group(2) else 30
        return {"action": "block_ip", "params": {"ip": m.group(1), "ttl_minutes": ttl},
                "title": f"Block {m.group(1)}?",
                "body": f"Requests from this address get refused for {ttl} minutes, then the block expires by itself."}
    m = re.search(r"\brestart\b.*?\b(web-[a-z0-9-]+)", t)
    if m:
        return {"action": "restart_pod", "params": {"pod": m.group(1)}, "title": f"Restart {m.group(1)}?",
                "body": "Deletes that app copy; Kubernetes starts a fresh one. Other copies keep serving."}
    return None


@router.post("/ask")
def ask(body: Ask, u=Depends(user)):
    from backend import llm
    w = detect_whatif(body.question)
    if w:
        out = answer_whatif(w, _latest_state(), S.SLA_MS)
        out["proposal"] = None
        return out
    prop = detect_intent(body.question)
    if prop:
        why = llm.safety_check(body.question)
        if why:
            return {"answer": f"I can't propose that: {why}", "cited_decision_ids": [], "source": "safety_check",
                    "proposal": None}
        return {"answer": "That would change the system, so I won't do it directly. Here is the proposed action; "
                          "an Operator can review and confirm it. The usual guardrails and cooldowns still apply.",
                "cited_decision_ids": [], "source": "intent", "proposal": prop}
    out = llm.answer_why(body.question)
    out["proposal"] = None
    return out


class ActionRequest(BaseModel):
    action: str
    params: dict = {}
    confirm: bool = False


@router.post("/actions")
def request_action(body: ActionRequest, u=Depends(require_operator)):
    if not body.confirm:
        raise HTTPException(400, "confirmation required")
    from backend.stratus import operator
    return operator.request(body.action, body.params, u["username"], u["role"])
