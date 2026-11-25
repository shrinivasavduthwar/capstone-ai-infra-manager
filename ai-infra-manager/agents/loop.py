"""The agent loop (LangGraph), one pass every 30 s:

    collect -> monitoring -> (failure | cost | security, in parallel) -> recovery -> decision
            -> execute (core.actions.execute, respecting the mode) -> verify -> log

- collect      read-only: Prometheus snapshot + demand extras, Kubernetes observation, cluster
               state, cost and security observations
- decision     DecisionAgent (rules); the Decision row is stored before execution so the action
               row can point to it
- execute      only through core.actions.execute(requested_by="agent", mode=...). In "recommend"
               or "manual" mode the request is stored as a recommendation, nothing runs. "wait"
               is not sent (nothing to do)
- verify       for actions that really ran (status success): after verify_after_seconds compare p95,
               availability and 5xx rate with the values before. A clearly worse scale_pods is
               reverted (requested_by="verifier", skip_cooldown=True) and marked rolled_back;
               other actions are only flagged for a human
- log          agent reports + decision details to Postgres, open failures persisted, one JSON
               line per pass to --out

    python -m agents.loop --mode recommend --minutes 60 --out experiments/results/shadow.jsonl
    python -m agents.loop --once --mode recommend
Autonomous mode without --dry-run needs --allow-autonomous (live tests only after the user confirms).
"""

import argparse
import json
import operator
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from agents import cost, monitoring, recovery, security
from agents.decision import DecisionAgent
from agents.failure import FailureAgent
from core.config import settings
from core.schemas import AgentReport

NS = settings.k8s_namespace


def forecast_curve(fc: dict | None) -> dict | None:
    """The forecaster's full curve (recorded for the dashboard; never used to decide)."""
    if not fc or not fc.get("usable") or not isinstance(fc.get("rps"), list):
        return None
    return {"made_at": fc.get("made_at"), "model": fc.get("model"), "step_s": 15, "rps": list(fc["rps"])}


class LoopState(TypedDict, total=False):
    now: datetime
    snapshot: dict
    observation: dict
    demand: dict
    state: dict
    cost_obs: dict
    security_obs: dict
    forecast: dict | None          # ml.forecast_night3.predict_live() (Night 3 model)
    anomaly: dict | None           # ml.anomaly.score() (Day 5)
    monitoring: AgentReport
    failure: AgentReport
    cost: AgentReport
    security: AgentReport
    recovery: AgentReport
    decision: Any
    details: dict
    decision_id: int
    action: dict | None
    verification: list
    known_good: dict | None        # known-good image tracking (rollback target), see track_known_good
    errors: Annotated[dict, operator.or_]          # parallel nodes may each add errors
    timings: Annotated[dict, operator.or_]         # ms per node (decision latency = timings["decision"])


# ---------------- default (live, read-only) collectors ----------------

def live_demand(snapshot: dict) -> dict:
    from core.metrics import prom_value
    out = {"rps_1m": snapshot.get("request_rate"), "p95": snapshot.get("p95_latency"),
           "cpu_util": snapshot.get("cpu_util"), "replicas_available": snapshot.get("replicas")}
    out["rps_5m"] = prom_value(f'sum(rate(http_requests_total{{namespace="{NS}"}}[5m]))')
    out["error_rate_5xx"] = prom_value(f'sum(rate(http_requests_total{{namespace="{NS}",status=~"5..|5xx"}}[1m]))') or 0.0
    return out


def live_state(snapshot: dict) -> dict:
    from core.actions import get_state                 # read-only (deployment + ASG)
    s = get_state()
    workers = snapshot.get("worker_nodes") or {}
    return {"replicas_spec": s["replicas_spec"], "replicas_available": s["replicas_available"],
            "image": s["image"], "revision": s.get("revision"), "replicas_updated": s.get("replicas_updated"),
            "asg_desired": s["asg_desired"],
            # only workers web can run on (the load-generator worker is excluded)
            "workers_ready": workers.get("k8s_ready_web", workers.get("k8s_ready", 0)),
            # requested from the ASG but not Ready in k3s yet (a scale_nodes +1 in progress)
            "workers_joining": max(0, s["asg_desired"] - workers.get("k8s_ready", 0)),
            "web_node_selector": s.get("node_selector")}


def live_collectors() -> dict[str, Callable]:
    from agents.failure import collect_observation
    from core.metrics import get_current_metrics
    from ml import anomaly, forecast_night3            # read-only: Prometheus + saved models
    return {"snapshot": get_current_metrics, "observation": collect_observation, "demand": live_demand,
            "state": live_state, "cost": cost.collect, "security": security.collect,
            "forecast": forecast_night3.predict_live, "anomaly": anomaly.score}


# ---------------- the loop ----------------

class Loop:
    def __init__(self, collectors: dict[str, Callable] | None = None, execute: Callable | None = None,
                 session_factory=None, mode: str | None = None, dry_run: bool = False, out_path: str | None = None,
                 clock: Callable | None = None, policy: str | None = None):
        self.collectors = collectors or live_collectors()
        if execute is None:
            from core.actions import execute                 # the only way to change anything
        self.execute = execute
        self.session_factory = session_factory
        self.mode = mode or settings.mode
        self.dry_run = dry_run
        self.out_path = out_path
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.policy = policy or settings.decision_policy
        self.decider = DecisionAgent(policy=self.policy, mode=self.mode, model_path=settings.hybrid_model)
        self.pending: list[dict] = []                         # actions waiting for verification
        from concurrent.futures import ThreadPoolExecutor
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="collect")
        self._inflight: dict = {}                             # collector -> Future still running
        self._started: dict = {}
        self._last: dict = {}                                 # collector -> (time, last good result)
        self._good_since: tuple[str, datetime] | None = None  # (image, since) for known-good recording
        from core.db import get_session, init_db
        if session_factory is None:
            init_db()
        with get_session(self.session_factory) as s:
            self.failure_agent = FailureAgent.load(s)          # open failures survive restarts
        self.graph = self.build()

    # -- nodes --

    def n_collect(self, st: LoopState) -> dict:
        errors, out, detail = {}, {}, {}
        for key in ("snapshot", "observation"):
            t0 = time.perf_counter()
            try:
                out[key] = self.collectors[key]()
            except Exception as e:
                errors[key] = f"{type(e).__name__}: {e}"
                out[key] = {}
            detail[key] = round((time.perf_counter() - t0) * 1000, 1)
        out["now"] = self.clock()
        for key, coll in (("demand", "demand"), ("state", "state")):
            t0 = time.perf_counter()
            try:
                out[key] = self.collectors[coll](out["snapshot"])
            except Exception as e:
                errors[key] = f"{type(e).__name__}: {e}"
                out[key] = {}
            detail[key] = round((time.perf_counter() - t0) * 1000, 1)
        # Optional collectors run time-boxed: the pass never waits longer than collector_timeout_seconds
        # for one of them (Day 7: a Trivy scan inside the security collector held a pass for 311 s).
        for key, coll in (("cost_obs", "cost"), ("security_obs", "security"),
                          ("forecast", "forecast"), ("anomaly", "anomaly")):
            if coll not in self.collectors:                    # forecast / anomaly are optional
                out[key] = None
                continue
            t0 = time.perf_counter()
            out[key], err = self._bounded(coll, self.collectors[coll])
            if err:
                errors[key] = err
            detail[key] = round((time.perf_counter() - t0) * 1000, 1)
        out["errors"] = errors
        out["timings"] = {"collect_detail": detail}
        return out

    def _bounded(self, key: str, fn: Callable) -> tuple[Any, str | None]:
        """Run fn in a background thread and wait at most collector_timeout_seconds. On a timeout the
        call keeps running (it is not started again while it runs) and this pass uses the previous result
        of that collector (None if there is none), saying so in the errors."""
        from concurrent.futures import TimeoutError as FutTimeout
        timeout = settings.collector_timeout_seconds
        fut = self._inflight.get(key)
        if fut is not None and not fut.done():
            prev = self._last.get(key)
            return (prev[1] if prev else None,
                    f"still running from an earlier pass ({time.monotonic() - self._started[key]:.0f} s): "
                    + (f"using the result from {prev[0]:%H:%M:%S}" if prev else "no result yet"))
        if fut is not None and fut.done():                     # finished after its pass gave up on it
            self._inflight.pop(key)
        fut = self._pool.submit(fn)
        self._inflight[key], self._started[key] = fut, time.monotonic()
        try:
            res = fut.result(timeout=timeout)
        except FutTimeout:
            prev = self._last.get(key)
            return (prev[1] if prev else None,
                    f"timed out after {timeout:.0f} s (still running in the background): "
                    + (f"using the result from {prev[0]:%H:%M:%S}" if prev else "no result"))
        except Exception as e:
            self._inflight.pop(key, None)
            return None, f"{type(e).__name__}: {e}"
        self._inflight.pop(key, None)
        self._last[key] = (datetime.now(timezone.utc), res)
        return res, None

    def n_monitoring(self, st):
        return {"monitoring": monitoring.evaluate(st["snapshot"], st.get("forecast"), st.get("anomaly"))}

    def n_failure(self, st):
        if not st["observation"]:
            return {"failure": AgentReport(agent="failure", status="normal", confidence=0.0,
                                           findings={"failures": [], "context": {}, "missing_signals": ["observation"]})}
        return {"failure": self.failure_agent.run(st["observation"], st["now"])}

    def n_cost(self, st):
        if st.get("cost_obs") is None:
            return {"cost": AgentReport(agent="cost", status="normal", confidence=0.0, findings={"proposals": []})}
        return {"cost": cost.evaluate(st["cost_obs"], st["now"])}

    def n_security(self, st):
        if st.get("security_obs") is None:
            return {"security": AgentReport(agent="security", status="normal", confidence=0.0,
                                            findings={"proposals": [], "vetoes": [], "findings": []})}
        return {"security": security.evaluate(st["security_obs"], st["now"])}

    def n_recovery(self, st):
        from core.db import get_session, known_good_images
        try:
            with get_session(self.session_factory) as s:
                good = known_good_images(s)
        except Exception:
            good = []                                         # no target -> recovery proposes wait + human
        return {"recovery": recovery.run(st["failure"], known_good=good)}

    def n_decision(self, st):
        from agents.policy_v2 import cluster_view
        from core.cooldown import in_cooldown_fn
        prices = (st["cost"].findings or {}).get("prices") or {}
        inputs = {"monitoring": st["monitoring"], "failure": st["failure"], "recovery": st["recovery"],
                  "cost": st["cost"], "security": st["security"], "demand": st["demand"], "state": st["state"],
                  "prices": prices, "cluster": cluster_view(st.get("observation")),
                  # read-only: what core/actions.py would refuse (policies avoid proposing it)
                  "in_cooldown": in_cooldown_fn(self.session_factory, st["state"].get("replicas_spec"), st["now"])}
        decision, details = self.decider.decide(inputs, st["now"])
        from core.db import DecisionRow, get_session
        with get_session(self.session_factory) as s:
            row = DecisionRow(ts=decision.ts, action=decision.action, params=decision.params, reasons=decision.reasons,
                              simulated=decision.simulated, policy=decision.policy, mode=decision.mode)
            s.add(row)
            s.commit()
            decision_id = row.id
        return {"decision": decision, "details": details, "decision_id": decision_id}

    def n_execute(self, st):
        d = st["decision"]
        if d.action == "wait":
            return {"action": None}
        r = self.execute(d.action, d.params, requested_by="agent", decision_id=st["decision_id"],
                         mode=self.mode, dry_run=self.dry_run)
        if r.status == "success":
            self.decider.note_executed(st["details"]["chosen_key"], st["now"])   # no repeat for the same finding
            self.pending.append({"action_id": r.action_id, "action": r.action, "params": r.params,
                                 "at": st["now"], "before": dict(st["demand"]),
                                 "replicas_before": st["state"].get("replicas_spec")})
        return {"action": {"id": r.action_id, "status": r.status, "message": r.message}}

    def n_verify(self, st):
        events, keep = [], []
        for p in self.pending:
            if (st["now"] - p["at"]).total_seconds() < settings.verify_after_seconds:
                keep.append(p)
                continue
            worse = self.worse(p["before"], st["demand"], st["state"])
            event = {"action_id": p["action_id"], "action": p["action"], "params": p["params"],
                     "before": {k: p["before"].get(k) for k in ("p95", "replicas_available", "error_rate_5xx")},
                     "after": {k: st["demand"].get(k) for k in ("p95", "replicas_available", "error_rate_5xx")},
                     "worse": worse}
            removed_pods = (p["action"] == "scale_pods" and p["replicas_before"]
                            and p["params"].get("replicas", p["replicas_before"]) < p["replicas_before"])
            if worse and removed_pods:
                r = self.execute("scale_pods", {"replicas": p["replicas_before"]}, requested_by="verifier",
                                 decision_id=None, mode=self.mode, dry_run=self.dry_run, skip_cooldown=True)
                event["revert"] = {"id": r.action_id, "status": r.status, "message": r.message}
            elif worse and p["action"] == "scale_pods":
                # A scale-UP that "looks worse" (load still rising, new pods still starting): undoing it
                # removes capacity and cannot help. Kept; the decision agent keeps scaling if needed.
                rb, ra = p["before"].get("rps_1m"), st["demand"].get("rps_1m")
                event["revert"] = ("not reverted: it added pods; removing them cannot help"
                                   + (f" (demand {rb:.1f} -> {ra:.1f} req/s)" if rb is not None and ra is not None else ""))
            elif worse:
                event["revert"] = "not automatic for this action: flagged for a human"
            self.mark_verified(p["action_id"], event)
            events.append(event)
        self.pending = keep
        return {"verification": events, "known_good": self.track_known_good(st)}

    POD_FAILURES = ("crash_loop", "oom_killed", "image_pull")

    def track_known_good(self, st) -> dict:
        """Record the running image as KNOWN GOOD once it has passed verification: rollout complete (all
        replicas updated and available), no crash / OOM / image-pull failure, p95 within the SLA, held
        continuously for known_good_after_seconds. Rollbacks only ever go TO such an image (core.actions)."""
        state, now = st.get("state") or {}, st["now"]
        image, spec = state.get("image"), state.get("replicas_spec") or 0
        fails = [f for f in st["failure"].findings.get("failures", []) if f.get("type") in self.POD_FAILURES]
        p95 = (st.get("demand") or {}).get("p95")
        problems = []
        if not image or spec < 1:
            problems.append("no web deployment state")
        if state.get("replicas_available") != spec:
            problems.append(f"{state.get('replicas_available')} of {spec} available")
        if state.get("replicas_updated") is not None and state.get("replicas_updated") != spec:
            problems.append(f"rollout not complete ({state.get('replicas_updated')} of {spec} updated)")
        if fails:
            problems.append(", ".join(f"{f['type']} {f['target']}" for f in fails[:3]))
        if p95 is not None and p95 > settings.sla_p95_seconds:
            problems.append(f"p95 {p95 * 1000:.0f} ms above the SLA")
        if problems:
            self._good_since = None
            return {"image": image, "healthy": False, "why": problems}
        if self._good_since is None or self._good_since[0] != image:
            self._good_since = (image, now)
        held = (now - self._good_since[1]).total_seconds()
        out = {"image": image, "healthy": True, "healthy_for_s": round(held), "recorded": False}
        if held >= settings.known_good_after_seconds:
            from core.db import KnownGood, get_session
            with get_session(self.session_factory) as s:
                row = s.query(KnownGood).filter_by(image=image).one_or_none()
                if row is None:
                    row = KnownGood(image=image, first_verified=now)
                    s.add(row)
                row.revision, row.last_verified = state.get("revision"), now
                row.evidence = {"healthy_for_s": round(held), "replicas": spec,
                                "p95_ms": None if p95 is None else round(p95 * 1000)}
                s.commit()
            out["recorded"] = True
        return out

    @staticmethod
    def worse(before: dict, after: dict, state: dict) -> list[str]:
        """Clearly worse = p95 above the SLA and >= 1.5x before, fewer pods available than desired,
        or 5xx rate up by more than 1/s."""
        out = []
        b, a = before.get("p95"), after.get("p95")
        if a is not None and b is not None and a > settings.sla_p95_seconds and a >= 1.5 * b:
            out.append(f"p95 {b * 1000:.0f} -> {a * 1000:.0f} ms")
        spec, avail = state.get("replicas_spec"), after.get("replicas_available")
        if spec and avail is not None and avail < spec:
            out.append(f"only {avail:.0f} of {spec} pods available")
        if (after.get("error_rate_5xx") or 0) > (before.get("error_rate_5xx") or 0) + 1.0:
            out.append(f"5xx {before.get('error_rate_5xx') or 0:.2f} -> {after['error_rate_5xx']:.2f}/s")
        return out

    def mark_verified(self, action_id, event):
        from core.db import Action, get_session
        with get_session(self.session_factory) as s:
            row = s.get(Action, action_id)
            if row is None:
                return
            row.verified = True
            row.after = {**(row.after or {}), "verification": json.loads(json.dumps(event, default=str))}
            if event.get("worse") and isinstance(event.get("revert"), dict) and event["revert"]["status"] == "success":
                row.status = "rolled_back"
            s.commit()

    def n_log(self, st):
        from core.db import AgentReportRow, LoopPass, Metric, get_session
        reports = [st[k] for k in ("monitoring", "failure", "cost", "security", "recovery")]
        decision_report = AgentReport(agent="decision", status="normal", confidence=1.0,
                                      findings={"decision_id": st["decision_id"], **st["details"]},
                                      proposed_action={"action": st["decision"].action, "params": st["decision"].params})
        with get_session(self.session_factory) as s:
            for r in reports + [decision_report]:
                s.add(AgentReportRow(ts=r.ts, agent=r.agent, status=r.status,
                                     findings=json.loads(r.model_dump_json())["findings"],
                                     proposed_action=r.proposed_action, confidence=r.confidence))
            self.failure_agent.save(s)
            snap = st.get("snapshot") or {}
            num = lambda v: None if v is None else int(v)
            s.add(Metric(ts=st["now"], cpu_util=snap.get("cpu_util"), cpu_cores=snap.get("cpu_cores"),
                         memory_bytes=snap.get("memory_bytes"), request_rate=snap.get("request_rate"),
                         p95_latency=snap.get("p95_latency"), net_rx_bytes=snap.get("net_rx_bytes"),
                         net_tx_bytes=snap.get("net_tx_bytes"), data_disk_max_bytes=snap.get("data_disk_max_bytes"),
                         node_disk_used_frac=snap.get("node_disk_used_frac"), replicas=num(snap.get("replicas")),
                         restarts=num(snap.get("restarts")),
                         worker_nodes=(snap.get("worker_nodes") or {}).get("k8s_ready"),
                         ec2_cpu=snap.get("ec2_server_cpu"),
                         extra={"login_failures": snap.get("login_failures_by_ip") or {},
                                "rps_5m": st["demand"].get("rps_5m"), "replicas_spec": st["state"].get("replicas_spec"),
                                "asg_desired": st["state"].get("asg_desired"),
                                "workers_ready": st["state"].get("workers_ready")}))
            summary = self.summary(st)
            s.add(LoopPass(ts=st["now"], decision_id=st["decision_id"], policy=self.policy, mode=self.mode,
                           pass_ms=summary["timings"].get("pass_ms"), decide_ms=summary["timings"].get("decision"),
                           summary=json.loads(json.dumps(summary, default=str))))
            s.commit()
        if self.out_path:
            with open(self.out_path, "a") as f:
                f.write(json.dumps(summary, default=str) + "\n")
        return {}

    # -- graph --

    def build(self):
        g = StateGraph(LoopState)
        for name in ("collect", "monitoring", "failure", "cost", "security", "recovery", "decision",
                     "execute", "verify", "log"):
            g.add_node(name, self._timed(name, getattr(self, f"n_{name}")))
        g.add_edge(START, "collect")
        g.add_edge("collect", "monitoring")
        for branch in ("failure", "cost", "security"):           # in parallel, joined at recovery
            g.add_edge("monitoring", branch)
            g.add_edge(branch, "recovery")
        for a, b in (("recovery", "decision"), ("decision", "execute"), ("execute", "verify"),
                     ("verify", "log"), ("log", END)):
            g.add_edge(a, b)
        return g.compile()

    @staticmethod
    def _timed(name: str, fn: Callable) -> Callable:
        def node(st):
            t0 = time.perf_counter()
            out = fn(st) or {}
            return {**out, "timings": {**(out.get("timings") or {}), name: round((time.perf_counter() - t0) * 1000, 1)}}
        return node

    def run_once(self) -> dict:
        return self.graph.invoke({"errors": {}, "timings": {}})

    @staticmethod
    def summary(st: dict) -> dict:
        d, mon, fail = st["decision"], st["monitoring"], st["failure"]
        tim = st.get("timings") or {}
        pass_ms = round(sum(v for k, v in tim.items() if k != "log" and isinstance(v, (int, float))), 1)
        budget_ms = settings.pass_budget_seconds * 1000
        overrun = None
        if pass_ms > budget_ms:                       # logged (summary, DB row, stdout); never silently absorbed
            slow = sorted(((k, v) for k, v in {**tim.get("collect_detail", {}),
                                               **{k: v for k, v in tim.items() if isinstance(v, (int, float))
                                                  and k not in ("collect", "log")}}.items()),
                          key=lambda kv: -kv[1])[:3]
            overrun = {"pass_ms": pass_ms, "budget_ms": budget_ms, "over_ms": round(pass_ms - budget_ms, 1),
                       "slowest": [f"{k} {v / 1000:.1f} s" for k, v in slow]}
        return {
            "time": st["now"].isoformat(),
            "demand": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in st["demand"].items()},
            "state": {k: st["state"].get(k) for k in ("replicas_spec", "replicas_available", "asg_desired",
                                                      "workers_ready", "workers_joining", "web_node_selector")},
            "monitoring": {"status": mon.status, "problems": mon.findings.get("problems", []),
                           "forecast": mon.findings.get("forecast"),
                           "anomaly": {k: (mon.findings.get("anomaly_score") or {}).get(k)
                                       for k in ("score", "threshold", "anomalous", "unusual_features")}},
            "failures": [f"{f['severity']} {f['type']} {f['target']}" for f in fail.findings.get("failures", [])],
            "cost": {"status": st["cost"].status,
                     "usd_per_hour": (st["cost"].findings.get("cost_now") or {}).get("total_usd_per_hour"),
                     "proposals": [(p["action"], p["params"]) for p in st["cost"].findings.get("proposals", [])]},
            "security": {"status": st["security"].status, "counts": st["security"].findings.get("counts"),
                         "posture_status": st["security"].findings.get("posture_status"),
                         "posture_counts": st["security"].findings.get("posture_counts"),
                         "proposals": [(p["action"], p["params"]) for p in st["security"].findings.get("proposals", [])],
                         "vetoes": [v["rule"] for v in st["security"].findings.get("vetoes", [])]},
            "recovery": st["recovery"].proposed_action,
            "decision": {"id": st["decision_id"], "action": d.action, "params": d.params, "mode": d.mode,
                         "reasons": d.reasons, "considered": st["details"]["considered"]},
            "action": st.get("action"),
            "verification": st.get("verification"),
            "errors": st.get("errors"),
            "policy": st["details"].get("policy"),
            "scaling": st["details"].get("scaling"),
            "timings": {**tim,
                        # collect .. verify (the log node runs after this summary is built)
                        "pass_ms": pass_ms,
                        "decide_ms": st["details"].get("decide_ms")},
            "overrun": overrun,
            "known_good": st.get("known_good"),
            # recording only (dashboard): the full 10-min curve the forecaster returned this pass, 15-s steps from
            # made_at. Nothing reads it back for deciding; the decision uses the peak in monitoring.forecast.
            "forecast_curve": forecast_curve(st.get("forecast")),
        }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=["manual", "recommend", "autonomous"], default=settings.mode)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--policy", choices=["hybrid_p1", "rules_v2", "rules"], default=settings.decision_policy)
    ap.add_argument("--allow-autonomous", action="store_true")
    ap.add_argument("--interval", type=float, default=30.0)
    ap.add_argument("--minutes", type=float, default=None, help="stop after this long")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--out", default=None, help="append one JSON line per pass")
    a = ap.parse_args(argv)
    if a.mode == "autonomous" and not a.dry_run and not a.allow_autonomous:
        sys.exit("autonomous mode changes the cluster: add --dry-run, or --allow-autonomous after the user confirms")
    # One active loop (laptop OR cluster): every pass first takes / renews the lease in core.actions, and
    # core.actions refuses agent requests from a process without a fresh lease.
    import socket
    from core.actions import acquire_loop_lease
    settings.require_loop_lease = True
    holder = f"{settings.loop_location}/{socket.gethostname()}/{os.getpid()}"
    loop = Loop(mode=a.mode, dry_run=a.dry_run, out_path=a.out, policy=a.policy)
    end = time.time() + a.minutes * 60 if a.minutes else None
    run(loop, a.interval, end, a.once, guard=lambda: acquire_loop_lease(settings.loop_location, holder))


def _print_pass(st, seconds):
    d = st["decision"]
    print(f"{st['now']:%H:%M:%S} rps={st['demand'].get('rps_1m') and round(st['demand']['rps_1m'], 1)} "
          f"p95={st['demand'].get('p95') and round(st['demand']['p95'] * 1000)}ms "
          f"spec={st['state'].get('replicas_spec')} -> {d.action} {d.params} "
          f"[{(st.get('action') or {}).get('status', '-')}] ({seconds:.1f} s, decision "
          f"{(st.get('timings') or {}).get('decision', 0):.0f} ms)", flush=True)
    if seconds > settings.pass_budget_seconds:
        print(f"PASS OVERRUN {seconds:.1f} s > budget {settings.pass_budget_seconds:.0f} s; collect detail (ms): "
              f"{(st.get('timings') or {}).get('collect_detail')}", flush=True)


def run(loop, interval, end=None, once=False, now=time.time, sleep=time.sleep, report=_print_pass, guard=None):
    """Run passes every `interval` s. A pass is never STARTED at or after `end` (epoch s), so a
    --minutes N run finishes within N minutes + one pass. Start and stop lines (with the PID)
    go to stdout, so the log shows that the run ended and a waiter can use `kill -0 <pid>`."""
    def stamp(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%SZ")
    print(f"loop start pid={os.getpid()} mode={loop.mode} dry_run={loop.dry_run} interval={interval}s "
          f"until={stamp(end) if end else 'none'}", flush=True)
    passes, reason, idle_why = 0, "once", None
    while True:
        started = now()
        g = guard() if guard else {"ok": True}
        if g["ok"]:
            if idle_why is not None:
                print(f"{stamp(started)} ACTIVE again: {g['why']}", flush=True)
                idle_why = None
            report(loop.run_once(), now() - started)
            passes += 1
        elif g["why"] != idle_why:                    # idle: no pass, nothing collected or executed
            print(f"{stamp(started)} IDLE (not the active loop): {g['why']}", flush=True)
            idle_why = g["why"]
        if once:
            break
        next_start = started + interval
        if end is not None and max(next_start, now()) >= end:
            reason = "time limit"
            break
        sleep(max(0.0, next_start - now()))
    print(f"loop stop pid={os.getpid()} passes={passes} reason={reason} at={stamp(now())}", flush=True)
    return passes


if __name__ == "__main__":
    main()
