"""Decision explanations for the dashboard (H1), built ONLY from recorded numbers.

    decided_by(summary, requested_by)            -> which part of hybrid_p1 (or which agent) chose the action
    facts(summary)                               -> the measured inputs of one loop pass
    explain(decision, summary, action, ...)      -> sentence + Saw / Predicted / Did / Expected / Result
    judge_outcome(...)                           -> Worked / Partly / Didn't help / Checking / Not judged

Deterministic templates (spec section F). No LLM is used here: the LLM is only for Ask the AI and the optional
"Explain more" in the drawer. Every number in a sentence comes from the loop pass that made the decision, the
audit row, or the measured capacity model. When a number is missing the clause is left out, never filled in.

Outcome rule (docs/dashboard_plan.md section 4): window = loop passes 60..180 s after the action.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from backend.stratus import capacity as cap_mod
from backend.stratus import cost as cost_mod

WINDOW_START_S = 60
WINDOW_END_S = 180
EXECUTED = ("success", "rolled_back", "pending")
RECOVERY = ("rollback", "restart_pod", "replace_node")

DECIDED_BY = {
    "forecast": "Forecast rule",
    "ppo": "RL policy (PPO)",
    "twin_safety": "Twin safety override",
    "rules_v2": "Safety rule",
    "sla": "Safety rule",
    "capacity": "Capacity rule (Day 4 rules)",
    "security": "Fault handler (security agent)",
    "recovery": "Fault handler (recovery agent)",
    "human": "Operator",
    "verifier": "Verifier (undo)",
}
DECIDED_BY_DETAIL = {
    "forecast": "hybrid_p1: rules v2 scaled up because of the live forecast (it would not have scaled without it)",
    "ppo": "hybrid_p1: the PPO policy owns worker removal when its training mask allows it",
    "twin_safety": "hybrid_p1: the digital twin predicted an SLA breach, so capacity was added",
    "rules_v2": "hybrid_p1: reactive rules v2 (capacity and SLA rules on measured traffic)",
    "sla": "hybrid_p1: reactive rules v2, p95 above the SLA",
    "capacity": "policy 'rules' (Day 4 capacity model: needed pods = demand / planned per-pod capacity)",
    "security": "security agent proposal (brute-force detection from the app's login logs)",
    "recovery": "recovery agent proposal for a failure-agent finding",
    "human": "requested by a person through the guarded actions path",
    "verifier": "the verifier undid an action that made things clearly worse",
}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _r(v, d=0):
    v = _num(v)
    return None if v is None else (round(v) if d == 0 else round(v, d))


def plural(n, one, many):
    return one if n == 1 else many


# ---------------- decided by ----------------

def chosen_proposal(summary: dict | None) -> dict | None:
    d = (summary or {}).get("decision") or {}
    for c in d.get("considered") or []:
        if c.get("why_not") is None and c.get("action") == d.get("action"):
            return c
    return None


def decided_by(summary: dict | None, requested_by: str | None = None) -> dict:
    if requested_by in ("human", "verifier"):
        key = requested_by
    elif not summary:
        return {"key": "not_recorded", "label": "Not recorded", "detail": "no loop pass is recorded for this decision"}
    else:
        d = summary.get("decision") or {}
        ch = chosen_proposal(summary) or {}
        src = ch.get("source")
        sc = summary.get("scaling") or {}
        if src in ("security", "recovery"):
            key = src
        elif src == "capacity model":
            key = "capacity"
        elif sc.get("action") == d.get("action") and sc.get("trigger") in DECIDED_BY:
            key = sc["trigger"]
        elif d.get("action") == "wait":
            key = "wait"
        else:
            return {"key": "policy", "label": f"Policy ({summary.get('policy') or 'unknown'})",
                    "detail": "the record does not say which rule chose it"}
    if key == "wait":
        return {"key": "wait", "label": "No change", "detail": "no rule or agent proposed a change"}
    return {"key": key, "label": DECIDED_BY[key], "detail": DECIDED_BY_DETAIL[key]}


# ---------------- facts of one pass ----------------

PODS_PER_NODE = re.compile(r"Ready per node \[([\d,\s]+)\]")
PROJECTED = re.compile(r"projected 120 s ([\d.]+)")
PLANNED = re.compile(r"planned (?:demand )?([\d.]+) req/s")
LOGINS = re.compile(r"(\d+) failed logins in (\d+) min.*?(\d+)% failure ratio")


def facts(summary: dict | None) -> dict:
    s = summary or {}
    dm, st = s.get("demand") or {}, s.get("state") or {}
    mon = s.get("monitoring") or {}
    fc = mon.get("forecast") or {}
    reasons = " | ".join((s.get("decision") or {}).get("reasons") or [])
    ppn = None
    m = PODS_PER_NODE.search(reasons)
    if m:
        ppn = [int(x) for x in m.group(1).replace(" ", "").split(",") if x != ""]
    workers = _num(st.get("workers_ready"))
    ready = _num(st.get("replicas_available"))
    machines = None if workers is None else 1 + int(workers)
    p95 = _num(dm.get("p95"))
    rps = _num(dm.get("rps_1m"))
    err = _num(dm.get("error_rate_5xx"))
    capacity = cap_mod.capacity_rps(pods_per_node=ppn, ready_pods=ready, ready_machines=machines)
    pm = PROJECTED.search(reasons)
    pl = PLANNED.search(reasons)
    usable = bool(fc.get("usable"))
    return {
        "ts": s.get("time"),
        "rps": rps, "rps5": _num(dm.get("rps_5m")), "p95_ms": None if p95 is None else round(p95 * 1000),
        "ready": None if ready is None else int(ready), "spec": _num(st.get("replicas_spec")),
        "workers_ready": None if workers is None else int(workers), "joining": _num(st.get("workers_joining")),
        "machines": machines, "pods_per_node": ppn, "capacity_rps": capacity,
        "error_rate_5xx": err, "error_pct": (round(100 * err / rps, 2) if err is not None and rps else None),
        "failures": list(s.get("failures") or []),
        "projected_rps": float(pm.group(1)) if pm else None,
        "planned_rps": float(pl.group(1)) if pl else _num(((s.get("scaling") or {}).get("policy_detail") or {}).get("planned_rps")),
        "forecast": {
            "usable": usable, "trusted": fc.get("trusted"), "model": fc.get("model"),
            "horizon_s": _num(fc.get("horizon_s")), "peak": _num(fc.get("rps_peak")) if usable else None,
            "peak_conservative": _num(fc.get("demand_peak_conservative")) if usable else None,
            "peak_in_s": _num(fc.get("peak_in_s")) if usable else None, "why": fc.get("why") or fc.get("why_untrusted"),
            "why_untrusted": fc.get("why_untrusted"), "error_ratio": _num(fc.get("error_ratio")),
            "made_at": fc.get("made_at"),
        },
        "reasons": (s.get("decision") or {}).get("reasons") or [],
        "login_failures": None,
    }


# ---------------- sentence + blocks ----------------

VERBS = {   # (done, recommend, tried)
    "pods_up": ("Added", "Recommends adding", "Tried to add"),
    "pods_down": ("Removed", "Recommends removing", "Tried to remove"),
    "node_up": ("Added", "Recommends adding", "Tried to add"),
    "node_down": ("Removed", "Recommends removing", "Tried to remove"),
    "rollback": ("Rolled back to", "Recommends rolling back to", "Tried to roll back to"),
    "restart_pod": ("Restarted", "Recommends restarting", "Tried to restart"),
    "replace_node": ("Replaced", "Recommends replacing", "Tried to replace"),
    "block_ip": ("Blocked", "Recommends blocking", "Tried to block"),
}


def kind_of(action: str, params: dict, spec_before) -> str:
    if action == "scale_pods":
        n = params.get("replicas")
        if isinstance(n, int) and isinstance(spec_before, (int, float)) and n < spec_before:
            return "pods_down"
        return "pods_up"
    if action == "scale_nodes":
        return "node_down" if (params.get("delta") or 0) < 0 else "node_up"
    return action


def verb_form(mode: str | None, status: str | None) -> int:
    if status in EXECUTED:
        return 0
    if status in ("rejected", "failed"):
        return 2
    if status in ("recommended", None) and mode in ("recommend", "manual"):
        return 1
    if status == "dry_run":
        return 1
    return 1 if status == "recommended" else 0


def short_image(img: str | None) -> str | None:
    return None if not img else img.split("/")[-1]


def human_failure(f: str) -> str:
    parts = f.split()
    typ = parts[1] if len(parts) > 1 else f
    return {"crash_loop": "an app copy kept crashing", "oom_killed": "an app copy ran out of memory",
            "image_pull": "the new version could not be downloaded", "node_not_ready": "a machine stopped responding",
            "evicted": "an app copy was evicted (disk full)", "replica_dip": "fewer app copies were ready than wanted",
            "high_latency": "response time was high"}.get(typ, typ.replace("_", " "))


def cause_for(kind: str, by: str, f: dict, params: dict, sla_ms: int) -> str | None:
    rps, cap, p95 = f["rps"], f["capacity_rps"], f["p95_ms"]
    fc = f["forecast"]
    if by == "forecast":
        peak = fc["peak_conservative"] or fc["peak"]
        h = fc["horizon_s"]
        if peak is not None and h:
            rel = "more than" if cap is not None and peak > cap else "close to"
            tail = f", {rel} the {cap:.0f} req/s the current machines handle" if cap is not None else ""
            return f"the forecast expects about {peak:.0f} req/s within {h / 60:.0f} minutes{tail}"
        return None
    if by == "twin_safety":
        return (f"the digital twin predicted response time above the {sla_ms} ms target at {rps:.0f} req/s"
                if rps is not None else f"the digital twin predicted response time above the {sla_ms} ms target")
    if by == "ppo":
        if f["planned_rps"] is not None:
            return (f"the RL policy found the remaining machines hold the planned {f['planned_rps']:.0f} req/s "
                    f"under target, saving about ${cost_mod.worker_usd_per_hour():.3f} per hour")
        return None
    if by in ("rules_v2", "sla"):
        if kind in ("pods_up", "node_up"):
            if p95 is not None and p95 > sla_ms:
                return f"response time reached {p95} ms, above the {sla_ms} ms target"
            if kind == "pods_up" and any("(full" in r for r in f["reasons"]):
                m = cap_mod.MODEL
                return (f"the rules keep every ready machine full ({m.slots_per_machine} app copies each)"
                        if m else "the rules keep every ready machine full")
            if rps is not None and cap is not None:
                proj = f" (projected {f['projected_rps']:.0f} in 2 minutes)" if f["projected_rps"] is not None else ""
                return f"traffic of {rps:.0f} req/s{proj} is near the {cap:.0f} req/s the current setup handles"
            return None
        if kind in ("pods_down", "node_down") and rps is not None:
            if kind == "pods_down":
                return f"traffic of {rps:.0f} req/s needs only {params.get('replicas')} app copies"
            return (f"traffic of {rps:.0f} req/s fits on fewer machines, saving about "
                    f"${cost_mod.worker_usd_per_hour():.3f} per hour")
        return None
    if by == "security" and kind == "block_ip":
        for r in f["reasons"]:
            m = LOGINS.search(r)
            if m:
                return (f"it made {m.group(1)} failed logins in {m.group(2)} minutes "
                        f"({m.group(3)}% of its attempts failed)")
        return None
    if by == "recovery":
        fails = [human_failure(x) for x in f["failures"] if x.startswith("critical")] or \
                [human_failure(x) for x in f["failures"]]
        if kind == "rollback":
            frm = short_image(params.get("from_image"))
            base = fails[0] if fails else None
            if base and frm:
                return f"{base} after the new version {frm} was deployed"
            return base
        return fails[0] if fails else None
    return None


def object_text(kind: str, params: dict, spec_before) -> str:
    if kind in ("pods_up", "pods_down"):
        n = params.get("replicas")
        d = abs(n - spec_before) if isinstance(n, int) and isinstance(spec_before, (int, float)) else None
        if d is None:
            return f"app copies (to {n})"
        return f"{int(d)} {plural(d, 'app copy', 'app copies')}"
    if kind in ("node_up", "node_down"):
        return "a machine"
    if kind == "rollback":
        return f"the last version that passed checks ({short_image(params.get('to_image')) or 'known good'})"
    if kind == "restart_pod":
        return f"app copy {params.get('pod') or params.get('name') or ''}".strip()
    if kind == "replace_node":
        return f"machine {params.get('instance_id') or params.get('node') or ''}".strip()
    if kind == "block_ip":
        ttl = params.get("ttl_minutes")
        return f"1 address for {ttl} minutes" if ttl else "1 address"
    return ""


def did_text(kind: str, action: str, params: dict, f: dict) -> str:
    spec = f["spec"]
    if kind in ("pods_up", "pods_down"):
        n = params.get("replicas")
        if isinstance(n, int) and spec is not None:
            d = n - int(spec)
            return f"{d:+d} {plural(abs(d), 'app copy', 'app copies')} ({int(spec)} → {n})"
        return f"app copies → {n}"
    if kind == "node_up":
        return "+1 machine (worker)"
    if kind == "node_down":
        iid = params.get("instance_id")
        return "−1 machine" + (f" ({iid})" if iid else "") + ", app copies moved first"
    if kind == "rollback":
        return f"version {short_image(params.get('from_image')) or '?'} → {short_image(params.get('to_image')) or '?'}"
    if kind == "block_ip":
        return f"blocked {params.get('ip')} for {params.get('ttl_minutes')} min (auto-expires)"
    return action.replace("_", " ")


def expected_text(kind: str, params: dict, f: dict, sla_ms: int) -> str | None:
    m = cap_mod.MODEL
    if kind == "pods_up" and m and f["machines"]:
        n = params.get("replicas")
        if isinstance(n, int):
            after = cap_mod.capacity_rps(ready_pods=n, ready_machines=f["machines"])
            return f"Room for about {after:.0f} req/s once the new app copies are ready, keeping response time under {sla_ms} ms."
    if kind == "node_up" and m and f["machines"]:
        after = cap_mod.capacity_rps(ready_pods=m.slots_per_machine * (f["machines"] + 1), ready_machines=f["machines"] + 1)
        return (f"The machine joins in about 1–2 minutes; filled with app copies the setup handles about "
                f"{after:.0f} req/s, keeping response time under {sla_ms} ms.")
    if kind == "pods_down" and f["machines"]:
        n = params.get("replicas")
        after = cap_mod.capacity_rps(ready_pods=n, ready_machines=f["machines"]) if isinstance(n, int) else None
        if after is not None and f["rps"] is not None:
            return f"Room for about {after:.0f} req/s for today's {f['rps']:.0f} req/s; response time stays under {sla_ms} ms."
    if kind == "node_down":
        return f"Response time stays under {sla_ms} ms on the remaining machines; cost drops by about ${cost_mod.worker_usd_per_hour():.3f} per hour."
    if kind in RECOVERY:
        return f"All app copies ready again and response time under {sla_ms} ms within about 3 minutes."
    if kind == "block_ip":
        return f"Requests from {params.get('ip')} get refused (403) until the block expires; other requests are unaffected."
    return None


def explain(decision: dict, summary: dict | None, action: dict | None, sla_ms: int, outcome: dict | None = None) -> dict:
    """Everything the decision card and drawer show. `decision`: id, ts, action, params, mode, reasons."""
    act = decision["action"]
    params = decision.get("params") or {}
    f = facts(summary)
    requested_by = (action or {}).get("requested_by")
    by = decided_by(summary, requested_by)
    status = (action or {}).get("status")
    mode = decision.get("mode")
    kind = kind_of(act, params, f["spec"])
    if act == "wait":
        cap = f["capacity_rps"]
        if f["rps"] is not None and cap is not None:
            sentence = f"No change: {f['rps']:.0f} req/s is within the {cap:.0f} req/s the current machines handle."
        else:
            sentence = "No change needed in this check."
    else:
        verb = VERBS.get(kind, (act, act, act))[verb_form(mode, status)]
        cause = cause_for(kind, by["key"], f, params, sla_ms)
        sentence = f"{verb} {object_text(kind, params, f['spec'])}".strip()
        sentence += f" because {cause}." if cause else "."
    fc = f["forecast"]
    if fc["usable"]:
        trust = ("trusted" if fc["trusted"] else
                 f"not trusted — {fc['why_untrusted']}" if fc["trusted"] is False else "trust not recorded")
        pk = fc["peak_conservative"] or fc["peak"]
        predicted = (f"Forecast ({fc['model']}): about {pk:.0f} req/s within {fc['horizon_s'] / 60:.0f} min; {trust}."
                     if pk is not None and fc["horizon_s"] else f"Forecast ({fc['model']}): {trust}.")
    else:
        predicted = f"No forecast used: {fc['why']}." if fc["why"] else "No forecast in the record."
    twin = next((r for r in f["reasons"] if r.startswith("digital twin")), None)
    saw = []
    if f["rps"] is not None:
        saw.append(f"Traffic {f['rps']:.1f} req/s" + (f" (5-min average {f['rps5']:.1f})" if f["rps5"] is not None else ""))
    if f["p95_ms"] is not None:
        saw.append(f"response time {f['p95_ms']} ms (target {sla_ms} ms)")
    if f["ready"] is not None and f["spec"] is not None:
        saw.append(f"{f['ready']} of {int(f['spec'])} app copies ready"
                   + (f" on {f['machines']} {plural(f['machines'], 'machine', 'machines')}" if f["machines"] else ""))
    if status in EXECUTED:
        exec_line = f"Executed: {(action or {}).get('message') or status}"
    elif status == "recommended" or (status is None and mode in ("recommend", "manual")):
        exec_line = "Recommended only — not executed (recommend mode)"
    elif status in ("rejected", "failed"):
        exec_line = f"Not executed ({status}): {(action or {}).get('message') or ''}".strip()
    elif status == "dry_run":
        exec_line = "Dry run: nothing was changed"
    else:
        exec_line = "No action needed" if act == "wait" else "No audit row for this decision"
    return {
        "id": decision.get("id"), "ts": decision.get("ts"), "action": act, "params": params, "kind": kind,
        "mode": mode, "policy": decision.get("policy"), "sentence": sentence, "decided_by": by,
        "status": status, "action_id": (action or {}).get("id"),
        "saw": {"text": "; ".join(saw) + "." if saw else None, "failures": f["failures"], "facts": {
            k: f[k] for k in ("rps", "rps5", "p95_ms", "ready", "spec", "machines", "pods_per_node", "error_pct")}},
        "predicted": {"text": predicted, "capacity_rps": f["capacity_rps"], "twin": twin,
                      "trusted": fc["trusted"] if fc["usable"] else None, "forecast_usable": fc["usable"]},
        "did": {"text": did_text(kind, act, params, f) if act != "wait" else "Nothing", "technical":
                f"{act} " + " ".join(f"{k}={v}" for k, v in params.items()), "execution": exec_line},
        "expected": {"text": expected_text(kind, params, f, sla_ms) if act != "wait" else None},
        "result": outcome,
        "reasons": f["reasons"],
    }


# ---------------- outcome ----------------

def _t(v) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def judge_outcome(kind: str, status: str | None, action_ts, before: dict, window: list[dict], now, sla_ms: int,
                  ip: str | None = None) -> dict:
    """before / window items: facts-like dicts with ts, p95_ms, ready, spec, login_failures (dict ip -> rate).
    window = every loop pass after the action (filtered here to 60..180 s)."""
    t0 = _t(action_ts)
    span = {"from_s": WINDOW_START_S, "to_s": WINDOW_END_S}
    if status not in ("success", "rolled_back"):
        return {"state": "not_executed", "label": None, "text": None, "window": span}
    if status == "rolled_back":
        return {"state": "didnt", "label": "Didn't help", "text": "Didn't help — the verifier undid it.", "window": span}
    w = [x for x in window if x.get("ts") and WINDOW_START_S <= (_t(x["ts"]) - t0).total_seconds() <= WINDOW_END_S]
    if (_t(now) - t0).total_seconds() < WINDOW_END_S:
        return {"state": "checking", "label": "Checking…", "text": "Checking… (judged 3 minutes after the action)",
                "window": span}
    if kind == "block_ip":
        rate_b = ((before.get("login_failures") or {}).get(ip)) if ip else None
        rate_a = ((w[-1].get("login_failures") or {}).get(ip)) if (ip and w) else None
        if rate_b is None or rate_a is None:
            return {"state": "not_judged", "label": "Not judged",
                    "text": "Not judged — no login-failure rate for that address is recorded after the block.", "window": span}
        if rate_a < rate_b and rate_a < 0.5:
            return {"state": "worked", "label": "Worked",
                    "text": f"Worked — failed logins from {ip} fell from {rate_b:.2f}/s to {rate_a:.2f}/s.", "window": span}
        return {"state": "didnt", "label": "Didn't help",
                "text": f"Didn't help — failed logins from {ip}: {rate_b:.2f}/s → {rate_a:.2f}/s.", "window": span}
    p = [x["p95_ms"] for x in w if x.get("p95_ms") is not None]
    if not p:
        return {"state": "not_judged", "label": "Not judged",
                "text": "Not judged — no response-time samples were recorded 1–3 minutes after the action.", "window": span}
    b = before.get("p95_ms")
    mx, last = max(p), p[-1]
    detail = {"before_ms": b, "after_ms": last, "max_ms": mx, "samples": len(p)}
    ready_ok = True
    if kind in RECOVERY:      # recovered = every app copy ready at some point in the window
        ready_ok = any(x.get("ready") is not None and x.get("spec") is not None and x["ready"] >= x["spec"] for x in w)
    if mx <= sla_ms and ready_ok:
        txt = (f"Worked — all app copies ready, response time {last} ms." if kind in RECOVERY
               else f"Worked — response time stayed under {sla_ms} ms (max {mx} ms).")
        return {"state": "worked", "label": "Worked", "text": txt, "window": span, **detail}
    if b is not None and last < b and ready_ok:
        return {"state": "partly", "label": "Partly worked",
                "text": f"Partly worked — response time improved from {b} to {last} ms but reached {mx} ms (target {sla_ms} ms).",
                "window": span, **detail}
    txt = f"Didn't help — response time {b if b is not None else '?'} → {last} ms."
    if not ready_ok:
        txt = f"Didn't help — not all app copies were ready 1–3 minutes after the action (response time {last} ms)."
    return {"state": "didnt", "label": "Didn't help", "text": txt, "window": span, **detail}
