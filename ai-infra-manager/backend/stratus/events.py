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

import re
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


def pass_events(p: dict, actions: list[dict], sla_ms: int, include_steps: bool = True,
                reports: dict | None = None) -> list[dict]:
    """Events of one recorded loop pass. p = j_pass(...) with summary; actions = audit rows of its decision;
    reports = {agent: findings} of that pass from agent_reports (live DB; None in older replays)."""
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
                   "posture": (s.get("security") or {}).get("posture_status"),
                   "securityProposals": (s.get("security") or {}).get("proposals"),
                   "vetoes": (s.get("security") or {}).get("vetoes"), "recovery": s.get("recovery"),
                   "anomaly": mon.get("anomaly"), "reasons": agent_reasons(s, reports)},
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


# ---------------- why each agent chip says what it says (AI Activity, 2026-11-25) ----------------

_PROBLEM = re.compile(r"^(\w+)=([-\d.e+]+) is (warning|critical) \(warning ([-\d.e+]+), critical ([-\d.e+]+)\)$")
_SEC_KIND = {"iam_wildcard_action": "IAM permissions", "image_vulnerabilities": "image scan", "brute_force": "login check",
             "s3_account_block_public_access": "S3 account setting", "s3_public_bucket": "S3 bucket",
             "open_security_group": "security group", "missing_limits": "pod spec", "may_run_as_root": "pod spec",
             "privileged_pod": "pod spec"}


def _problem_text(line: str) -> str:
    """'cpu_util=1.04 is critical (warning 0.7, critical 0.9)' -> plain words, same numbers."""
    m = _PROBLEM.match(line or "")
    if not m:
        return str(line)
    name, v, sev, w, c = m.group(1), float(m.group(2)), m.group(3), float(m.group(4)), float(m.group(5))
    lim = c if sev == "critical" else w
    if name == "cpu_util":
        return (f"CPU use {v:.2f}× the app copies' requested CPU ({sev} at ≥ {lim:g}×; a copy at its measured "
                f"response-time limit uses ~2× its request)")
    if name == "node_cpu":
        return f"machine CPU {v * 100:.0f}% busy ({sev} at ≥ {lim * 100:.0f}%)"
    if name == "p95_latency":
        return f"response time (p95) {v * 1000:.0f} ms ({sev} at ≥ {lim * 1000:.0f} ms)"
    if name == "login_fail_rate_max":
        return f"failed logins {v:.2f}/s from one address ({sev} at ≥ {lim:g}/s)"
    if name == "mem_util":
        return f"memory {v * 100:.0f}% of the app copies' limit ({sev} at ≥ {lim * 100:.0f}%)"
    if name in ("data_disk", "node_disk"):
        return f"{'app data disk' if name == 'data_disk' else 'machine disk'} {v * 100:.0f}% full ({sev} at ≥ {lim * 100:.0f}%)"
    return f"{name} {v:g} ({sev} at ≥ {lim:g})"


def agent_reasons(s: dict, reports: dict | None = None) -> dict:
    """The recorded reason behind each agent's status, in plain words (never guessed).
    s = the pass summary; reports = {agent: findings} from agent_reports for that pass (live DB only)."""
    reports = reports or {}
    out: dict = {}
    mon = s.get("monitoring") or {}
    st = mon.get("status")
    if st:
        probs = mon.get("problems") or []
        worst = [p for p in probs if f" is {st} " in str(p)] or probs
        out["monitoring"] = "; ".join(_problem_text(p) for p in worst if not str(p).startswith("anomaly")) \
            or ("all measured values within their limits" if st == "normal" else None)
    sec = s.get("security") or {}
    st = sec.get("status")
    split = "posture_status" in sec            # passes from 2026-11-25 on: status = active threats only
    f = reports.get("security")
    items = (f or {}).get("findings") if isinstance(f, dict) else None

    def top_of(xs, sev):
        xs = [x for x in xs if isinstance(x, dict) and x.get("severity") == sev] if sev not in (None, "normal") else []
        return ("; ".join(f"{_SEC_KIND.get(x.get('kind'), x.get('kind'))}: {x.get('message')}" for x in xs[:3])
                + (f" (+{len(xs) - 3} more)" if len(xs) > 3 else ""))

    if st:
        if items is not None:
            pool = [x for x in items if x.get("category") == "threat"] if split else items
            out["security"] = top_of(pool, st) or ("no active threat (no brute force detected)" if split
                                                   else "no warning or critical finding")
        else:
            c = sec.get("counts") or {}
            out["security"] = (f"{c.get('critical', 0)} critical, {c.get('warning', 0)} warning findings "
                               "(their details are not part of this recording)") if c else None
    if split:
        pst = sec.get("posture_status")
        if items is not None:
            out["posture"] = top_of([x for x in items if x.get("category") == "posture"], pst) or "no configuration finding"
        else:
            c = sec.get("posture_counts") or {}
            out["posture"] = f"{c.get('critical', 0)} critical, {c.get('warning', 0)} warning configuration findings"
    cost = s.get("cost") or {}
    st = cost.get("status")
    if st:
        why = []
        for p in cost.get("proposals") or []:
            if isinstance(p, dict):
                why.append(f"proposes {p.get('action')} {p.get('params')}")
            elif isinstance(p, (list, tuple)) and p:         # some recorded passes store [action, params, ...]
                why.append(f"proposes {p[0]} {p[1] if len(p) > 1 else ''}".rstrip())
        f = reports.get("cost") if isinstance(reports.get("cost"), dict) else None
        if f is not None:
            for v in f.get("unattached_volumes") or []:
                why.append(f"unattached EBS volume {v.get('id')} ({v.get('size_gb')} GB) still billed")
            for x in f.get("cross_zone_risk") or []:
                why.append(f"worker in another zone than the server: {x}")
            for x in f.get("unassociated_eips") or []:
                why.append(f"Elastic IP not attached: {x}")
        out["cost"] = "; ".join(why) or ("nothing to save" if st == "normal" else
                                          "warning (its details are not part of this recording)")
    return out
