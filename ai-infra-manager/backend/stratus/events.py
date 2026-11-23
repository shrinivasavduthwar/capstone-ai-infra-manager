"""Dashboard event messages (H1, H13), the SAME for the live stream and for replay files.

Envelope: {"type": <name>, "ts": <event time ISO>, "serverTs": <send time ISO>, "data": {...}}
(replay files: serverTs = ts, the recorded time). Types:

  metrics.tick       measured traffic / response time / app copies (Prometheus, or the loop pass)
  forecast.updated   the forecast the loop used (peak + when, horizon, trust) - no path, no band: not recorded
  capacity.updated   measured capacity model applied to the ready app copies
  cost.updated       worker / server cost at list price
  mode               loop mode + policy
  ai.step            Watch / Predict / Decide / Act / Check / Explain at the recorded node timings
  decision.created   id, sentence, decided_by, saw / predicted / did / expected (non-wait only)
  decision.executing the audit row of an executed action (act mode only)
  decision.verified  outcome (Worked / Partly / Didn't help / Not judged), 180 s after the action
  node.* / pod.*     infra watch (live) or reconstructed from kube-state-metrics (replay)
  block.created / block.expired

Built from loop_passes + actions; never a second loop.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.stratus import capacity as cap_mod
from backend.stratus import cost as cost_mod
from backend.stratus import explain as ex

STEPS = ("watch", "predict", "decide", "act", "check", "explain")
STEP_NODES = {"watch": ("collect",), "predict": ("monitoring",), "decide": ("failure", "cost", "security", "recovery", "decision"),
              "act": ("execute",), "check": ("verify",), "explain": ("log",)}
STEP_AGENTS = {"watch": ["monitoring"], "predict": ["forecaster", "digital twin"],
               "decide": ["decision (hybrid_p1)", "failure", "security", "cost", "recovery"],
               "act": ["actions executor"], "check": ["verifier"], "explain": ["explanation (template)"]}


def iso(t) -> str | None:
    if t is None:
        return None
    if isinstance(t, str):
        t = datetime.fromisoformat(t.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).isoformat()


def to_dt(t) -> datetime:
    if isinstance(t, datetime):
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def ev(typ: str, ts, data: dict, server_ts=None) -> dict:
    t = iso(ts)
    return {"type": typ, "ts": t, "serverTs": iso(server_ts) or t, "data": data}


def step_events(pass_id, ts, timings: dict | None) -> list[dict]:
    """ai.step events at the recorded node timings (parallel nodes failure/cost/security: their max)."""
    tim = timings or {}
    t = to_dt(ts)
    out, off = [], 0.0
    for step in STEPS:
        nodes = STEP_NODES[step]
        if step == "decide":
            dur = max((tim.get(n) or 0) for n in ("failure", "cost", "security")) + (tim.get("recovery") or 0) + (tim.get("decision") or 0)
        else:
            dur = sum((tim.get(n) or 0) for n in nodes)
        out.append(ev("ai.step", t + timedelta(milliseconds=off),
                      {"step": step, "passId": pass_id, "durationMs": round(dur, 1), "nodes": list(nodes),
                       "agents": STEP_AGENTS[step], "detail": (tim.get("collect_detail") if step == "watch" else None)}))
        off += dur
    out.append(ev("ai.idle", t + timedelta(milliseconds=off), {"passId": pass_id, "passMs": tim.get("pass_ms")}))
    return out


def forecast_curve_fields(s: dict, fc: dict) -> dict:
    """The full forecast curve when the loop recorded it for this pass (summary.forecast_curve, since 2026-11-24).
    Older passes have none: the UI then draws only the peak level."""
    c = s.get("forecast_curve") or {}
    if not fc.get("usable") or not isinstance(c.get("rps"), list) or c.get("made_at") != fc.get("made_at"):
        return {}
    return {"curve": [float(v) for v in c["rps"]], "curveStepS": int(c.get("step_s") or 15), "curveSource": "recorded"}


def pass_events(p: dict, actions: list[dict], sla_ms: int, include_steps: bool = True) -> list[dict]:
    """Events of one recorded loop pass. p = j_pass(...) with summary; actions = audit rows of its decision."""
    s = p.get("summary") or {}
    ts = p["ts"]
    f = ex.facts(s)
    out = [ev("mode", ts, {"mode": p.get("mode"), "policy": p.get("policy")})]
    out.append(ev("metrics.tick", ts, {"source": "loop pass", "rps": f["rps"], "rps5": f["rps5"], "p95_ms": f["p95_ms"],
                                       "ready": f["ready"], "spec": f["spec"], "machines": f["machines"],
                                       "workers_ready": f["workers_ready"], "joining": f["joining"],
                                       "error_pct": f["error_pct"], "passId": p.get("id")}))
    fc = f["forecast"]
    out.append(ev("forecast.updated", ts, {
        "usable": fc["usable"], "trusted": fc["trusted"], "model": fc["model"], "horizonS": fc["horizon_s"],
        "madeAt": fc["made_at"], "peak": fc["peak"], "peakConservative": fc["peak_conservative"],
        "peakInS": fc["peak_in_s"], "why": fc["why"], "errorRatio": fc["error_ratio"],
        "rpsNow": ex._num(((s.get("monitoring") or {}).get("forecast") or {}).get("rps_now")),
        "valMaeAtPeak": ex._num(((s.get("monitoring") or {}).get("forecast") or {}).get("val_mae_at_peak")),
        **forecast_curve_fields(s, fc)}))
    out.append(ev("capacity.updated", ts, {"rps": f["capacity_rps"], "podsPerNode": f["pods_per_node"],
                                           "ready": f["ready"], "machines": f["machines"]}))
    c = cost_mod.cost_now(f["workers_ready"])
    if c:
        out.append(ev("cost.updated", ts, c))
    d0 = s.get("decision") or {}
    mon = s.get("monitoring") or {}
    out.append(ev("pass.summary", ts, {
        "passId": p.get("id"), "mode": p.get("mode"), "policy": p.get("policy"), "passMs": p.get("pass_ms"),
        "timings": {k: v for k, v in (s.get("timings") or {}).items() if k != "collect_detail"},
        "collectDetail": (s.get("timings") or {}).get("collect_detail"),
        "agents": {"monitoring": mon.get("status"), "problems": mon.get("problems"),
                   "failure": s.get("failures") or [], "cost": (s.get("cost") or {}).get("status"),
                   "costProposals": (s.get("cost") or {}).get("proposals"),
                   "security": (s.get("security") or {}).get("status"),
                   "securityProposals": (s.get("security") or {}).get("proposals"),
                   "vetoes": (s.get("security") or {}).get("vetoes"), "recovery": s.get("recovery"),
                   "anomaly": mon.get("anomaly")},
        "decision": {"id": d0.get("id"), "action": d0.get("action"), "params": d0.get("params")},
        "considered": d0.get("considered") or [], "decidedBy": ex.decided_by(s) if s else None,
        "scaling": s.get("scaling"), "errors": s.get("errors") or {}, "overrun": s.get("overrun")}))
    if include_steps:
        out += step_events(p.get("id"), ts, s.get("timings"))
    d = s.get("decision") or {}
    if d.get("action") and d["action"] != "wait":
        act = next((a for a in actions if a.get("decision_id") == d.get("id") and a.get("requested_by") == "agent"), None) \
            or (actions[0] if actions else None)
        exp = ex.explain({"id": d.get("id"), "ts": ts, "action": d["action"], "params": d.get("params") or {},
                          "mode": d.get("mode") or p.get("mode"), "policy": p.get("policy")}, s, act, sla_ms)
        out.append(ev("decision.created", ts, exp))
        if act and act.get("status") in ex.EXECUTED:
            out.append(ev("decision.executing", act.get("ts") or ts,
                          {"decisionId": d.get("id"), "actionId": act.get("id"), "status": act.get("status"),
                           "message": act.get("message"), "action": act.get("action"), "params": act.get("params")}))
        if d["action"] == "block_ip" and act and act.get("status") == "success":
            out.append(block_event(act, exp))
    return out


def block_event(act: dict, exp: dict | None = None) -> dict:
    prm = act.get("params") or {}
    ttl = prm.get("ttl_minutes")
    t0 = to_dt(act["ts"])
    return ev("block.created", act["ts"], {
        "ip": prm.get("ip"), "ttlMinutes": ttl, "blockedAt": iso(t0),
        "expiresAt": iso(t0 + timedelta(minutes=ttl)) if ttl else None, "actionId": act.get("id"),
        "reason": (exp or {}).get("sentence"), "decisionId": act.get("decision_id")})


def outcome_for(decision: dict, act: dict | None, before_summary: dict | None, window_passes: list[dict],
                now, sla_ms: int, login_series: list[dict] | None = None) -> dict:
    """decision.verified payload. window_passes: j_pass dicts after the action (any number; filtered inside)."""
    kind = ex.kind_of(decision["action"], decision.get("params") or {}, ex.facts(before_summary)["spec"])
    before = ex.facts(before_summary)
    win = []
    for wp in window_passes:
        fw = ex.facts(wp.get("summary"))
        fw["ts"] = wp["ts"]
        win.append(fw)
    ip = (decision.get("params") or {}).get("ip")
    if login_series is not None and ip:
        t_act = to_dt(act["ts"]) if act else to_dt(decision["ts"])
        prior = [m for m in login_series if to_dt(m["ts"]) <= t_act]
        before["login_failures"] = (prior[-1]["login_failures"] if prior else None)
        for w in win:
            prior = [m for m in login_series if to_dt(m["ts"]) <= to_dt(w["ts"])]
            w["login_failures"] = prior[-1]["login_failures"] if prior else None
    return ex.judge_outcome(kind, (act or {}).get("status"), (act or {}).get("ts") or decision["ts"], before, win, now,
                            sla_ms, ip=ip)


def config_public(settings) -> dict:
    m = cap_mod.MODEL
    return {"sla_ms": round(settings.sla_p95_seconds * 1000), "max_pods": settings.max_pods, "min_pods": settings.min_pods,
            "max_worker_nodes": settings.max_nodes, "max_machines": 1 + settings.max_nodes, "mode": settings.mode,
            "policy": settings.decision_policy, "forecaster": settings.forecaster, "loop_interval_s": 30,
            "verify_after_s": settings.verify_after_seconds,
            "outcome_window_s": [ex.WINDOW_START_S, ex.WINDOW_END_S],
            "capacity": m.public() if m else None, "prices": cost_mod.public(),
            "forecast_band": None,   # no empirical residual quantiles are served for the live forecaster
            "forecast_band_reason": "the live forecaster gives one value; validation margins are MAE, not quantiles",
            "trust_thresholds": {k: list(v) for k, v in settings.forecast_trust_thresholds.items()}}
