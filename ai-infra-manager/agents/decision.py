"""Decision agent: one action per loop pass, with reasons built from real numbers.

Policy "rules" (Day 4 capacity model, below). Day 7: "hybrid_p1" and "rules_v2" (agents/policy_v2.py)
replace the capacity model's scaling candidate and own scale-down (the cost agent's scale-down proposals
are recorded but not used); security / recovery candidates and the veto are unchanged. "rl" / "hybrid"
(old names) fall back to the rules and say so. The digital twin (Day 6, ml/twin.py) adds a what-if line to the reasons
(chosen action vs wait over the next 5 min) and fills Decision.simulated; it never changes the choice.
It never imports core.actions; the loop executes the Decision through core.actions.execute.

    agent = DecisionAgent()
    decision, details = agent.decide(inputs, now)

inputs: monitoring / failure / recovery / cost / security AgentReports,
        demand {rps_1m, rps_5m, p95, error_rate_5xx, cpu_util},
        state  {replicas_spec, replicas_available, asg_desired, workers_ready, web_node_selector}

Order of candidates (lowest number wins, then confidence)
  1 security block_ip (confirmed brute-force)
  2 recovery: rollback, replace_node, restart_pod (a real failure)
  3 scale up for demand / SLA (capacity model below)
  5 scale down (cost agent's over-provisioned / idle-worker proposals, re-checked here)
  9 wait
Capacity model (measured, CLAUDE.md): plan per_pod_rps x target_utilisation (52 x 0.7 = 36.4
req/s per pod); needed_pods = ceil(demand / 36.4). The server runs at most server_max_pods (4,
saturation ~226 req/s); each worker is assumed to add pods_per_worker. Needed pods beyond what
the nodes can run -> scale_nodes +1 instead of more pods (a node takes ~1-2 min to join).
Never scale on the CPU label alone: CPU/request is reported, but scale-up needs demand above the
planned capacity or p95 at/above the warning level with real load behind it.
Hysteresis: scale-up needs 2 passes in a row unless p95 is already above the SLA; no scale-down
within 10 min of a scale-up, nor while demand is rising.
The security veto is applied last.
"""

import json
import math
import time
from datetime import datetime, timedelta, timezone

from agents.cost import needed_pods
from core import cooldown
from core.config import settings
from core.schemas import Decision

PRIORITY = {"block_ip": 1, "rollback": 2, "replace_node": 2, "restart_pod": 2, "scale_up": 3,
            "scale_down": 5, "wait": 9}
DISRUPTION = {
    "scale_pods_up": "none: new pods start next to the running ones",
    "scale_pods_down": "low: the removed pods stop (their in-flight requests are cut)",
    "scale_nodes_up": "none: a new worker joins in ~1-2 min",
    "scale_nodes_down": "medium: the worker is drained, its pods move",
    "rollback": "medium: every pod is replaced by the previous revision",
    "restart_pod": "low: one pod restarts",
    "replace_node": "medium: pods on that node move; the ASG launches a new one",
    "block_ip": "none for others; requests from that IP get 403",
    "wait": "none",
}
SCALE_DOWN_QUIET_MINUTES = 10
RISING = 1.10                  # rps_1m > 1.1 x rps_5m = demand rising


def ms(v):
    return "n/a" if v is None else f"{v * 1000:.0f} ms"


def node_hourly(prices: dict) -> float | None:
    """$/h of one more worker: instance + public IPv4 + its 20 GB gp3 root volume."""
    inst = (prices.get("ec2_hourly") or {}).get("c7i-flex.large")
    if inst is None:
        return None
    return round(inst + (prices.get("public_ipv4_hourly") or 0) + 20 * (prices.get("gp3_gb_month") or 0) / 730, 5)


class DecisionAgent:
    def __init__(self, policy: str = "rules", mode: str | None = None, use_twin: bool = True,
                 model_path: str | None = None):
        self.policy = policy
        self.v2 = None
        if policy in ("hybrid_p1", "rules_v2"):
            from agents.policy_v2 import ScalingPolicyV2
            self.v2 = ScalingPolicyV2(policy, model_path)
        self.use_twin = use_twin             # False inside the twin itself (ml/rl.py baselines)
        self.mode = mode or settings.mode
        self.history: list[dict] = []          # {"ts", "kind"} of chosen scale decisions
        self.pending_up: datetime | None = None
        self.executed: dict[str, datetime] = {}  # key -> when it was executed successfully (loop tells us)

    # ---------------- capacity model ----------------

    def capacity(self, state: dict) -> dict:
        pinned = (state.get("web_node_selector") or {}).get("capstone/role") == "server"
        workers = 0 if pinned else (state.get("workers_ready") or 0)
        pods = min(settings.max_pods, settings.server_max_pods + workers * settings.pods_per_worker)
        return {"pods": pods, "workers_usable": workers, "pinned_to_server": pinned,
                "rps_at_target": round(pods * settings.per_pod_rps * settings.target_utilisation, 1)}

    # ---------------- forecast (Day 5) and anomaly evidence ----------------

    @staticmethod
    def forecast_of(inp: dict) -> dict | None:
        mon = inp.get("monitoring")
        return (mon.findings or {}).get("forecast") if mon is not None else None

    def forecast_demand(self, inp: dict, rps: float | None) -> tuple[float | None, str]:
        """Demand used for needed pods: max(current, conservative forecast peak) when the forecast
        is usable (one compressed day of history, fresh, inside the trained range). Conservative =
        forecast peak over the next 10 min minus the validation MAE at that step. Without a usable
        forecast the agent scales on current demand only (reactive), and the reason says why."""
        fc = self.forecast_of(inp)
        if not fc:
            return rps, "forecast: no data (reactive only)"
        if not fc.get("usable"):
            why = fc.get("why") or "not usable"
            return rps, f"forecast not used: {why}" + ("" if "reactive" in why else " (reactive only)")
        peak, cons = fc.get("rps_peak"), fc.get("demand_peak_conservative")
        label = {"lstm_night3": "LSTM, time of day + seasonal", "seasonal_naive": "seasonal naive"}.get(
            fc.get("model"), fc.get("model") or "LSTM")
        head = (f"forecast ({label}): peak {peak} req/s in {fc.get('peak_in_s')} s, minus its validation MAE "
                f"{fc.get('val_mae_at_peak')} = {cons} req/s")
        if rps is None or cons is None or cons <= rps:
            return rps, head + " - not above current demand, so current demand is used"
        return cons, head + f" - above current demand ({rps:.1f}), so needed pods use it (proactive)"

    @staticmethod
    def anomaly_line(inp: dict) -> str | None:
        mon = inp.get("monitoring")
        a = (mon.findings or {}).get("anomaly_score") if mon is not None else None
        if not a or a.get("score") is None:
            return None
        unusual = ", ".join(f"{k}={v}" for k, v in (a.get("unusual_features") or {}).items())
        return (f"anomaly score {a['score']} (threshold {a['threshold']}): "
                + ("ANOMALOUS" if a.get("anomalous") else "normal")
                + (f", unusual {unusual}" if unusual else "") + " - evidence only, never acts alone")

    def scaling_candidate(self, inp: dict, now: datetime) -> dict:
        d, s = inp["demand"], inp["state"]
        rps, rps5, p95 = d.get("rps_1m"), d.get("rps_5m"), d.get("p95")
        spec = s.get("replicas_spec")
        cap = self.capacity(s)
        per_pod = settings.per_pod_rps * settings.target_utilisation
        warn, sla = settings.th_p95_latency[0], settings.sla_p95_seconds
        planned_rps, fc_line = self.forecast_demand(inp, rps)
        need = needed_pods(planned_rps)
        trend = None if not rps5 else (rps - rps5) / rps5 if rps is not None else None
        facts = [f"demand {rps:.1f} req/s now, {rps5:.1f} req/s 5-min average"
                 + (f" ({trend:+.0%})" if trend is not None else "") if rps is not None and rps5 is not None
                 else "demand: no data",
                 f"p95 {ms(p95)} (SLA {ms(sla)}, warning {ms(warn)})",
                 fc_line,
                 f"{spec} pods; at {per_pod:.1f} req/s per pod ({settings.target_utilisation:.0%} of the measured "
                 f"{settings.per_pod_rps:g}) " + (f"demand needs {need}" if planned_rps == rps
                                                  else f"the forecast demand needs {need}"),
                 f"the nodes can run {cap['pods']} pods (server {settings.server_max_pods}"
                 + (", web pinned to the server" if cap["pinned_to_server"] else f" + {cap['workers_usable']} worker(s)")
                 + f") = {cap['rps_at_target']} req/s planned",
                 f"CPU {d.get('cpu_util'):.2f} x request (info only, not used alone)" if d.get("cpu_util") is not None
                 else "CPU: no data"]
        out = {"kind": "scale_up", "action": "wait", "params": {}, "facts": facts, "confidence": 0.0}
        if spec is None or rps is None or need is None:
            out["why_not"] = "no demand or replica data"
            return out
        latency_load = p95 is not None and p95 >= warn and rps >= 0.5 * spec * per_pod
        target = max(need, spec + 1 if latency_load else 0)
        out["target"] = target
        wants = (f"{target} pods (demand alone needs {need}; +1 because p95 is at/above the warning level "
                 "under real load)" if target > need else f"{target} pods")
        if target <= spec:
            out["why_not"] = "planned capacity covers demand and p95 is below the warning level"
            if p95 is not None and p95 >= warn:
                out["why_not"] = (f"p95 is high but demand ({rps:.1f} req/s) is under half the planned capacity "
                                  f"of {spec} pods: not a capacity problem (see the failure agent)")
            self.pending_up = None
            return out
        urgent = p95 is not None and p95 > sla
        confirmed = urgent or (self.pending_up is not None and now - self.pending_up <= timedelta(seconds=90))
        self.pending_up = self.pending_up or now
        if target <= cap["pods"]:
            out.update(action="scale_pods", params={"replicas": min(target, settings.max_pods)},
                       confidence=0.85 if urgent else 0.75, usd_per_hour_delta=0.0, disruption=DISRUPTION["scale_pods_up"],
                       reasons=facts + [f"scale pods {spec} -> {min(target, settings.max_pods)} (straight to the target)",
                                        "cost +0 $/h (pods use the existing nodes)"])
        elif cap["pinned_to_server"]:
            pinned = (f"needs {wants} but the server saturates at {settings.server_max_pods} "
                      "(~226 req/s) and web is pinned to the server by the experiment (nodeSelector), "
                      "so a new worker would get no web pods")
            if spec < cap["pods"]:
                out.update(action="scale_pods", params={"replicas": cap["pods"]}, confidence=0.7,
                           usd_per_hour_delta=0.0, disruption=DISRUPTION["scale_pods_up"],
                           reasons=facts + [pinned, f"use what the server can still run: pods {spec} -> {cap['pods']}",
                                            "cost +0 $/h (pods use the existing nodes)"])
            else:
                out.update(action="wait", confidence=0.6, disruption=DISRUPTION["wait"],
                           reasons=facts + [pinned, "no useful action: a human must lift the pin or accept the overload"])
        else:
            # Beyond what the nodes can run. Order (2026-11-18): request the worker first (the slow
            # part, ~1-2 min), fill the nodes we have while it joins, then jump to the target in one
            # scale_pods when it is Ready (target <= capacity above).
            joining = inp["state"].get("workers_joining") or 0
            beyond = f"needs {wants}, more than the {cap['pods']} the nodes can run now"
            if not joining and (inp["state"].get("asg_desired") or 0) < settings.max_nodes:
                delta = node_hourly(inp.get("prices") or {})
                out.update(action="scale_nodes", params={"delta": 1}, confidence=0.8 if urgent else 0.7,
                           usd_per_hour_delta=delta, disruption=DISRUPTION["scale_nodes_up"],
                           reasons=facts + [beyond + f" (the server saturates at {settings.server_max_pods} pods / ~226 req/s)",
                                            "add a worker first: it takes ~1-2 min to join; meanwhile the next "
                                            "passes fill the nodes we have, then pods jump to the target",
                                            f"cost +{delta} $/h (Pricing API: instance + IPv4 + EBS)" if delta
                                            else "cost: price not available"])
            elif spec < cap["pods"]:
                why = (f"{joining} worker(s) requested from the ASG are not Ready in k3s yet" if joining
                       else f"no more workers allowed (guardrail max {settings.max_nodes})")
                out.update(action="scale_pods", params={"replicas": cap["pods"]}, confidence=0.75,
                           usd_per_hour_delta=0.0, disruption=DISRUPTION["scale_pods_up"],
                           reasons=facts + [beyond, why, f"use what the nodes can run now: pods {spec} -> {cap['pods']}",
                                            "cost +0 $/h (pods use the existing nodes)"])
            elif joining:
                out.update(action="wait", confidence=0.6, disruption=DISRUPTION["wait"],
                           reasons=facts + [beyond, f"{joining} worker(s) requested from the ASG are not "
                                            "Ready in k3s yet: wait for them, pods follow when they join"])
            else:
                out.update(action="wait", confidence=0.5, disruption=DISRUPTION["wait"],
                           reasons=facts + [f"at the guardrail maximum ({settings.max_nodes} workers, "
                                            f"{settings.max_pods} pods): nothing left to add"])
        if out["action"] != "wait" and not confirmed:
            out["why_not"] = "seen for the first time; hysteresis waits one more pass (p95 not above the SLA yet)"
            out["confidence"] = 0.0
        return out

    # ---------------- candidates ----------------

    def candidates(self, inp: dict, now: datetime) -> list[dict]:
        c = []
        for p in inp["security"].findings.get("proposals", []):
            c.append({**p, "source": "security", "kind": p["action"], "disruption": DISRUPTION[p["action"]],
                      "usd_per_hour_delta": 0.0})
        for p in inp["recovery"].findings.get("proposals", []):
            if p["action"] in ("rollback", "replace_node", "restart_pod"):
                c.append({**p, "source": "recovery", "kind": p["action"], "disruption": DISRUPTION[p["action"]],
                          "usd_per_hour_delta": 0.0})
        if self.v2 is not None:
            up = self.v2.decide(inp, now)
        else:
            up = self.scaling_candidate(inp, now)
            up["source"] = "capacity model"
        up["scaling"] = True
        c.append(up)
        for p in inp["cost"].findings.get("proposals", []):
            if self.v2 is not None:
                c.append({**p, "source": "cost", "kind": "scale_down", "usd_per_hour_delta": 0.0,
                          "why_not": f"policy {self.policy} owns scale-down (cost agent proposal recorded, not used)"})
            else:
                c.append(self.check_scale_down(p, inp, now))
        return c

    def check_scale_down(self, p: dict, inp: dict, now: datetime) -> dict:
        d = inp["demand"]
        cand = {**p, "source": "cost", "kind": "scale_down",
                "disruption": DISRUPTION["scale_pods_down" if p["action"] == "scale_pods" else "scale_nodes_down"]}
        if p["action"] == "scale_nodes":
            prices = (inp.get("prices") or {}).get("ec2_hourly") or {}
            cand["usd_per_hour_delta"] = -(prices.get("c7i-flex.large") or 0)
        else:
            cand["usd_per_hour_delta"] = 0.0
        recent_up = [h for h in self.history if h["kind"] == "scale_up"
                     and now - h["ts"] < timedelta(minutes=SCALE_DOWN_QUIET_MINUTES)]
        rps, rps5, p95 = d.get("rps_1m"), d.get("rps_5m"), d.get("p95")
        if recent_up:
            cand["why_not"] = f"scaled up less than {SCALE_DOWN_QUIET_MINUTES} min ago (hysteresis)"
        elif rps is not None and rps5 and rps > RISING * rps5:
            cand["why_not"] = f"demand is rising ({rps:.1f} vs {rps5:.1f} req/s 5-min average)"
        elif p95 is not None and p95 >= settings.th_p95_latency[0]:
            cand["why_not"] = f"p95 {ms(p95)} is at the warning level"
        elif p["action"] == "scale_pods" and inp["state"].get("replicas_spec") is not None \
                and p["params"]["replicas"] >= inp["state"]["replicas_spec"]:
            cand["why_not"] = "already at or below that replica count"
        else:
            planned, _ = self.forecast_demand(inp, rps)
            need = needed_pods(planned) if planned is not None else None
            if planned != rps and need is not None:
                after = p["params"]["replicas"] if p["action"] == "scale_pods" else settings.server_max_pods
                if need > after:
                    cand["why_not"] = (f"the forecast peak ({planned} req/s, conservative) needs {need} pods, "
                                       f"more than the {after} left after this change")
        return cand

    # ---------------- already executed for the same finding ----------------

    @staticmethod
    def key(c: dict) -> str:
        """Same action + params + the finding(s) it is for. Capacity-model candidates have no finding."""
        return json.dumps([c["action"], c.get("params") or {}, sorted(c.get("for_failures") or [])], sort_keys=True)

    @staticmethod
    def repeat_window(c: dict, spec: int | None) -> int:
        if c["action"] == "block_ip":                      # the block itself lasts its TTL
            return int((c.get("params") or {}).get("ttl_minutes", 0)) * 60
        return cooldown.rule(c["action"], c.get("params"), spec)[1]

    def note_executed(self, key: str, now: datetime) -> None:
        """Called by the loop after a SUCCESSFUL execution (not for recommendations or refusals)."""
        self.executed[key] = now

    def skip_repeats(self, cands: list[dict], spec: int | None, now: datetime) -> None:
        """Day 4 live (d, e, f): the same restart_pod / replace_node / block_ip was proposed again
        while its finding was still open; actions.py refused it, but it added audit rows."""
        for c in cands:
            if c["action"] == "wait" or c.get("why_not") or c.get("scaling"):
                continue
            done = self.executed.get(self.key(c))
            window = self.repeat_window(c, spec)
            if done is not None and (now - done).total_seconds() < window:
                c["why_not"] = (f"already executed at {done:%H:%M:%S} for the same finding; "
                                f"not proposed again within {window} s")
        self.executed = {k: t for k, t in self.executed.items() if now - t < timedelta(hours=2)}

    # ---------------- choose ----------------

    def decide(self, inp: dict, now: datetime | None = None) -> tuple[Decision, dict]:
        now = now or datetime.now(timezone.utc)
        policy_note = None
        t0 = time.perf_counter()
        if self.policy in ("rl", "hybrid"):
            policy_note = f"policy '{self.policy}' is not available until Day 7; used the rules"
        cands = self.candidates(inp, now)
        self.skip_repeats(cands, inp["state"].get("replicas_spec"), now)
        usable = [c for c in cands if c["action"] != "wait" and not c.get("why_not") and c.get("confidence", 0) >= 0.5]
        usable.sort(key=lambda c: (PRIORITY[c["kind"]], -c["confidence"]))
        chosen = usable[0] if usable else None
        if chosen is None:
            up = next(c for c in cands if c.get("scaling"))
            reasons = list(up.get("reasons") or up["facts"])
            if up.get("why_not") and not any(up["why_not"] in r for r in reasons):
                reasons.append(f"no change: {up['why_not']}")
            chosen = {"action": "wait", "params": {}, "kind": "wait", "source": up.get("source", "rules"), "reasons": reasons,
                      "confidence": 1.0, "disruption": DISRUPTION["wait"], "usd_per_hour_delta": 0.0}
        reasons = list(chosen["reasons"])
        veto = self.apply_veto(chosen, inp)
        if veto:
            reasons += [f"SECURITY VETO ({veto['rule']}): {veto['reason']}",
                        f"instead: {veto['instead']}"]
            chosen = {**chosen, "action": veto["instead"], "params": {}, "kind": veto["instead"]}
        spec = inp["state"].get("replicas_spec") or 0
        if chosen["action"] in ("scale_pods", "scale_nodes"):
            up = (chosen["params"].get("delta") == 1 if chosen["action"] == "scale_nodes"
                  else chosen["params"].get("replicas", 0) > spec)
            chosen["disruption"] = DISRUPTION[f"{chosen['action']}_{'up' if up else 'down'}"]
        reasons.append(f"disruption: {chosen.get('disruption') or DISRUPTION[chosen['action']]}"
                       if not veto else f"disruption: {DISRUPTION[chosen['action']]}")
        if chosen.get("usd_per_hour_delta") not in (None, 0.0) and not veto:
            reasons.append(f"cost change {chosen['usd_per_hour_delta']:+.5f} $/h")
        if not chosen.get("scaling") and self.v2 is None and not any(r.startswith("forecast") for r in reasons):
            reasons.append(self.forecast_demand(inp, inp["demand"].get("rps_1m"))[1])
        anomaly = self.anomaly_line(inp)
        if anomaly:
            reasons.append(anomaly)
        twin_line, simulated = self.twin_what_if(chosen, cands, inp)
        reasons.append(twin_line)
        if policy_note:
            reasons.append(policy_note)
        if chosen["action"] in ("scale_pods", "scale_nodes"):
            self.history.append({"ts": now, "kind": "scale_up" if up else "scale_down"})
            self.history = [h for h in self.history if now - h["ts"] < timedelta(hours=1)]
            if up:
                self.pending_up = None
        decision = Decision(action=chosen["action"], params=chosen["params"], reasons=reasons, simulated=simulated,
                            policy=self.policy if self.v2 is not None else "rules", mode=self.mode, ts=now)
        up = next(c for c in cands if c.get("scaling"))
        details = {"chosen_source": chosen["source"], "veto": veto, "chosen_key": self.key(chosen),
                   "policy": self.policy if self.v2 is not None else "rules",
                   "scaling": {k: up.get(k) for k in ("action", "params", "kind", "trigger", "proactive", "policy_detail",
                                                      "why_not")},
                   "decide_ms": round((time.perf_counter() - t0) * 1000, 1),
                   "considered": [{"source": c["source"], "action": c["action"], "params": c.get("params", {}),
                                   "confidence": c.get("confidence"), "why_not": c.get("why_not")} for c in cands]}
        return decision, details

    # ---------------- digital twin what-if (Day 6) ----------------

    def twin_what_if(self, chosen: dict, cands: list[dict], inp: dict) -> tuple[str, dict | None]:
        """Predict p95 / SLA risk / cost for the chosen action and for waiting (or, when the choice is
        wait, for the capacity model's proposal) over the next 5 min. Demand path: the forecast when
        usable, else current demand held constant. Evidence only."""
        if not self.use_twin:
            return "digital twin: off (this decision runs inside the twin)", None
        if chosen["action"] not in ("scale_pods", "scale_nodes", "wait"):
            return f"digital twin: not applicable to {chosen['action']} (it models capacity, not failures)", None
        try:
            from ml import twin
            d, s = inp["demand"], inp["state"]
            state = {"rps": d.get("rps_1m"), "replicas_spec": s.get("replicas_spec"),
                     "workers_ready": 0 if self.capacity(s)["pinned_to_server"] else (s.get("workers_ready") or 0),
                     "workers_joining": s.get("workers_joining") or 0, "max_workers": settings.max_nodes}
            fc = self.forecast_of(inp)
            path = fc["rps"][1::2][:10] if fc and fc.get("usable") and fc.get("rps") else None
            up = next((c for c in cands if c.get("scaling")), {})
            options = [{"action": "wait"}]
            other = chosen if chosen["action"] != "wait" else up
            if other.get("action") in ("scale_pods", "scale_nodes"):
                opt = {"action": other["action"], "params": other.get("params") or {}}
                if opt["action"] == "scale_nodes" and opt["params"].get("delta") == 1 and up.get("target"):
                    opt["then_replicas"] = min(settings.max_pods, up["target"])
                options.append(opt)
            sims = [twin.simulate(state, o, 300, path, prices=inp.get("prices")) for o in options]
            if any(x is None for x in sims):
                return "digital twin: not fitted or no demand data (python -m ml.twin measure && fit)", None
            line = twin.what_if_line(sims) + (" [demand: forecast]" if path else " [demand: current, held]")
            return line + "; steady-state model, optimistic under fast ramps (day6.md)", {"what_if": sims}
        except Exception as e:  # evidence only: never block a decision
            return f"digital twin: error {type(e).__name__}: {e}", None

    def apply_veto(self, chosen: dict, inp: dict) -> dict | None:
        spec = inp["state"].get("replicas_spec") or 0
        kind = None
        if chosen["action"] == "scale_pods" and chosen["params"].get("replicas", 0) > spec:
            kind = "scale_pods_up"
        elif chosen["action"] == "scale_nodes" and chosen["params"].get("delta") == 1:
            kind = "scale_nodes_up"
        elif chosen["action"] == "rollback":
            kind = "rollback"
        for v in inp["security"].findings.get("vetoes", []):
            if kind in v["blocks"]:
                return v
        return None
