"""Failure agent: finds broken things in demo/web and the worker nodes. Read-only.

Detects: crash_loop, oom_killed, image_pull, evicted / evicted_disk_full (pod status OR
Evicted events: on k3s an emptyDir eviction leaves the pod 'Succeeded'),
node_not_ready, node_missing, replica_dip (stuck dip or a pod replaced without a
planned change: the kill-pod signature), high_latency (p95 > SLA for 2 minutes).

    obs = collect_observation()                 # live, read-only
    agent = FailureAgent.load(session)          # open failures from Postgres
    report = agent.run(obs, now)                # pure; keeps first_seen across runs
    agent.save(session)                         # write back (resolved ones removed)

An observation is plain JSON (Kubernetes objects as `kubectl get -o json` shows them),
so every detector is unit-tested from saved fixtures.
"""

from datetime import datetime, timedelta, timezone

from core.config import settings
from core.schemas import AgentReport

NS, DEP = settings.k8s_namespace, settings.k8s_deployment
OOM_RECENT_MINUTES = 15          # an OOM older than this is history, not a current failure
RESOLVE_AFTER_SECONDS = 60       # a finding must be absent this long before it counts as resolved
                                 # (a crash-looping container is briefly "Running" between back-offs)
SEVERITY = {"crash_loop": "critical", "oom_killed": "critical", "image_pull": "critical",
            "evicted_disk_full": "critical", "evicted": "warning", "node_not_ready": "critical",
            "node_missing": "critical", "replica_dip": "warning", "high_latency": "critical"}


def ts(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def finding(type_, target, evidence, first_seen):
    return {"type": type_, "target": target, "severity": SEVERITY[type_],
            "evidence": evidence, "first_seen": iso(first_seen)}


# ---------------- context the recovery agent needs ----------------

def rollout_context(obs: dict, now: datetime) -> dict:
    """Current vs previous image, and whether the image changed recently."""
    rev = "deployment.kubernetes.io/revision"
    sets = sorted(obs.get("replicasets", []), key=lambda rs: int(rs["metadata"]["annotations"].get(rev, 0)))
    image = lambda rs: rs["spec"]["template"]["spec"]["containers"][0]["image"]
    dep = obs["deployment"]
    ctx = {"replicas_spec": dep["spec"]["replicas"],
           "replicas_available": dep.get("status", {}).get("availableReplicas", 0),
           "current_image": dep["spec"]["template"]["spec"]["containers"][0]["image"],
           "current_revision": sets[-1]["metadata"]["annotations"].get(rev) if sets else None,
           "previous_image": image(sets[-2]) if len(sets) >= 2 else None,
           "current_rs": sets[-1]["metadata"]["name"] if sets else None}
    # When did the current revision become active? Kubernetes REUSES an old ReplicaSet when an
    # earlier image is set again (seen live: broken-deploy run 2), keeping its old creation time.
    # A reused ReplicaSet starts with 0 pods, so its oldest pod tells when the rollout began.
    created = ts(sets[-1]["metadata"]["creationTimestamp"]) if sets else None
    pod_times = [ts(p["metadata"]["creationTimestamp"]) for p in obs.get("pods", [])
                 if any(o.get("name") == ctx["current_rs"] for o in p["metadata"].get("ownerReferences", []))]
    active_since = min(pod_times) if pod_times else created
    if created and active_since and active_since < created:
        active_since = created
    ctx["image_changed_recently"] = bool(
        active_since and len(sets) >= 2 and ctx["previous_image"] != ctx["current_image"]
        and now - active_since < timedelta(minutes=settings.recent_image_change_minutes))
    ctx["current_rs_created"] = iso(active_since)        # = when this revision became active
    ctx["current_rs_object_created"] = iso(created)
    return ctx


# ---------------- detectors (pure) ----------------

def pod_findings(obs: dict, now: datetime) -> list[dict]:
    out = []
    for pod in obs.get("pods", []):
        name, status = pod["metadata"]["name"], pod.get("status", {})
        if status.get("phase") == "Failed" and status.get("reason") == "Evicted":
            msg = status.get("message", "")
            # kubelet: 'Usage of EmptyDir volume "data" exceeds the limit "200Mi"' or
            # '... ephemeral local storage ...' / 'low on resource: ephemeral-storage'
            disk = any(word in msg.lower() for word in ("emptydir", "ephemeral"))
            out.append(finding("evicted_disk_full" if disk else "evicted", name,
                               {"message": msg[:200], "node": pod["spec"].get("nodeName")},
                               ts(status.get("startTime")) or now))
            continue
        for c in status.get("containerStatuses", []):
            waiting = (c.get("state") or {}).get("waiting") or {}
            last = (c.get("lastState") or {}).get("terminated") or {}
            base = {"container": c["name"], "image": c.get("image"), "restarts": c.get("restartCount", 0),
                    "last_exit_code": last.get("exitCode"), "last_reason": last.get("reason")}
            if waiting.get("reason") == "CrashLoopBackOff":
                out.append(finding("crash_loop", name, {**base, "message": waiting.get("message", "")[:200]},
                                   ts(last.get("finishedAt")) or now))
            if waiting.get("reason") in ("ImagePullBackOff", "ErrImagePull", "InvalidImageName"):
                out.append(finding("image_pull", name, {**base, "reason": waiting["reason"],
                                                        "message": waiting.get("message", "")[:200]},
                                   ts(pod["metadata"]["creationTimestamp"]) or now))
            current = (c.get("state") or {}).get("terminated") or {}
            oom = current if current.get("reason") == "OOMKilled" else last if last.get("reason") == "OOMKilled" else None
            if oom and now - (ts(oom.get("finishedAt")) or now) < timedelta(minutes=OOM_RECENT_MINUTES):
                out.append(finding("oom_killed", name, {**base, "oom_finished_at": oom.get("finishedAt"),
                                                        "memory_limit": settings.pod_memory_limit_bytes},
                                   ts(oom.get("finishedAt")) or now))
    return out


EVICTION_RECENT_MINUTES = 15


def eviction_event_findings(obs: dict, now: datetime) -> list[dict]:
    """Evictions from Kubernetes Events. Seen live on k3s 1.37 (fill-disk, 2026-11-15): an
    emptyDir eviction leaves the pod 'Succeeded' (graceful stop, exit 0), NOT 'Failed/Evicted',
    so the Event is the only place that says it was evicted and why."""
    out = []
    existing = {p["metadata"]["name"] for p in obs.get("pods", [])}
    for e in obs.get("events", []):
        obj = e.get("involvedObject", {})
        when_ = ts(e.get("lastTimestamp") or e.get("eventTime") or e.get("firstTimestamp"))
        if (e.get("reason") != "Evicted" or obj.get("kind") != "Pod" or not obj.get("name", "").startswith(f"{DEP}-")
                or not when_ or now - when_ > timedelta(minutes=EVICTION_RECENT_MINUTES)):
            continue
        if obj["name"] not in existing:      # the stopped pod was cleaned up: no longer a problem
            continue
        msg = e.get("message", "")
        disk = any(word in msg.lower() for word in ("emptydir", "ephemeral"))
        out.append(finding("evicted_disk_full" if disk else "evicted", obj["name"],
                           {"message": msg[:200], "source": "event", "event_time": iso(when_),
                            "node": (e.get("source") or {}).get("host")}, when_))
    return out


def node_findings(obs: dict, now: datetime) -> list[dict]:
    out, names = [], set()
    for node in obs.get("nodes", []):
        name = node["metadata"]["name"]
        names.add(name)
        ready = next((c for c in node["status"].get("conditions", []) if c["type"] == "Ready"), None)
        if ready is None or ready["status"] != "True":
            out.append(finding("node_not_ready", name, {
                "ready_status": ready["status"] if ready else "missing",
                "reason": ready.get("reason") if ready else None,
                "role": node["metadata"].get("labels", {}).get("capstone/role"),
                "in_asg": name in {i["InstanceId"] for i in obs.get("asg_instances", [])}},
                ts(ready.get("lastTransitionTime")) if ready else now))
    for inst in obs.get("asg_instances", []):
        launched = ts(inst.get("LaunchTime"))
        if (inst["InstanceId"] not in names and inst.get("LifecycleState") == "InService"
                and launched and (now - launched).total_seconds() > settings.node_join_grace_seconds):
            out.append(finding("node_missing", inst["InstanceId"], {
                "lifecycle": inst["LifecycleState"], "launched": inst.get("LaunchTime"),
                "note": f"in ASG for over {settings.node_join_grace_seconds} s but no Kubernetes node"},
                launched + timedelta(seconds=settings.node_join_grace_seconds)))
    return out


def planned_change(obs: dict, now: datetime, ctx: dict, seen_change_at: datetime | None = None) -> bool:
    """Was the deployment changed on purpose recently (scale, rollout, reset)?
    Three signals, because kube-state-metrics lags 15-30 s behind the API:
      - Prometheus: kube_deployment_metadata_generation changed in the window
      - the current ReplicaSet was created in the window (a rollout)
      - this agent saw metadata.generation change in the window (scaling)"""
    window = timedelta(seconds=settings.planned_change_window_seconds)
    created = ts(ctx.get("current_rs_created"))
    return ((obs.get("prom", {}).get("generation_changes") or 0) > 0
            or bool(created and now - created < window)
            or bool(seen_change_at and now - seen_change_at < window))


def replica_findings(obs: dict, now: datetime, ctx: dict, seen_change_at: datetime | None = None) -> list[dict]:
    out = []
    prom = obs.get("prom", {})
    dip = prom.get("dip_min_60s")                      # min(desired - available) over the last 60 s
    if dip is not None and dip > 0:
        out.append(finding("replica_dip", DEP, {
            "kind": "stuck", "desired": ctx["replicas_spec"], "available": ctx["replicas_available"],
            "note": f"available < desired for the whole last {settings.replica_dip_seconds} s"},
            now - timedelta(seconds=settings.replica_dip_seconds)))
    if not planned_change(obs, now, ctx, seen_change_at):
        young = [p for p in obs.get("pods", [])
                 if p.get("status", {}).get("phase") != "Failed"
                 and any(o.get("name") == ctx["current_rs"] for o in p["metadata"].get("ownerReferences", []))
                 and (now - ts(p["metadata"]["creationTimestamp"])).total_seconds() < settings.new_pod_window_seconds]
        for p in young:
            out.append(finding("replica_dip", p["metadata"]["name"], {
                "kind": "pod_replaced", "created": p["metadata"]["creationTimestamp"],
                "note": "new pod while the deployment spec did not change: a pod disappeared "
                        "(deleted, crashed node or evicted) and was replaced",
                "desired": ctx["replicas_spec"], "available": ctx["replicas_available"]},
                ts(p["metadata"]["creationTimestamp"])))
    return out


def latency_findings(obs: dict, now: datetime) -> list[dict]:
    p95_min = obs.get("prom", {}).get("p95_min_2m")    # lowest p95 of the last 2 minutes
    if p95_min is not None and p95_min > settings.sla_p95_seconds:
        return [finding("high_latency", DEP, {"p95_min_2m_seconds": round(p95_min, 4),
                                               "sla_seconds": settings.sla_p95_seconds,
                                               "note": "p95 above SLA for the whole last 2 minutes"},
                        now - timedelta(minutes=2))]
    return []


def detect(obs: dict, now: datetime, seen_change_at: datetime | None = None) -> tuple[list[dict], dict]:
    ctx = rollout_context(obs, now)
    found = pod_findings(obs, now) + eviction_event_findings(obs, now) + node_findings(obs, now) + \
        replica_findings(obs, now, ctx, seen_change_at) + latency_findings(obs, now)
    return found, ctx


# ---------------- agent with memory (dedup across loop runs) ----------------

class FailureAgent:
    def __init__(self, active: dict[tuple[str, str], dict] | None = None):
        self.active: dict[tuple[str, str], dict] = dict(active or {})
        self.last_generation: int | None = None      # deployment metadata.generation last run
        self.generation_changed_at: datetime | None = None

    # ---- persistence: open failures live in the open_failures table ----

    @classmethod
    def load(cls, session) -> "FailureAgent":
        from core.db import OpenFailure
        rows = session.query(OpenFailure).all()
        return cls({(r.type, r.target): {**r.finding, "first_seen": r.first_seen, "seen_count": r.seen_count}
                    for r in rows})

    def save(self, session) -> None:
        """Make open_failures equal to self.active (insert new, update seen, delete resolved)."""
        from core.db import OpenFailure
        rows = {(r.type, r.target): r for r in session.query(OpenFailure).all()}
        for key, row in rows.items():
            if key not in self.active:
                session.delete(row)
        for key, f in self.active.items():
            row = rows.get(key) or OpenFailure(type=key[0], target=key[1])
            row.first_seen, row.seen_count = f["first_seen"], f["seen_count"]
            row.finding, row.last_seen = f, datetime.now(timezone.utc)
            session.add(row)
        session.commit()

    def run(self, obs: dict, now: datetime | None = None) -> AgentReport:
        now = now or datetime.now(timezone.utc)
        generation = obs["deployment"]["metadata"].get("generation")
        if self.last_generation is not None and generation != self.last_generation:
            self.generation_changed_at = now
        self.last_generation = generation
        found, ctx = detect(obs, now, self.generation_changed_at)
        current = {}
        for f in found:
            key = (f["type"], f["target"])
            if key in current:                       # same thing twice in one run (e.g. 2 containers)
                continue
            old = self.active.get(key)
            if old:
                f["first_seen"] = min(old["first_seen"], f["first_seen"])
                f["seen_count"], f["new"] = old["seen_count"] + 1, False
            else:
                f["seen_count"], f["new"] = 1, True
            f["last_seen"], f["seen_now"] = iso(now), True
            current[key] = f
        resolved = []
        for key, old in self.active.items():
            if key in current:
                continue
            last = ts(old.get("last_seen")) or now
            if (now - last).total_seconds() < RESOLVE_AFTER_SECONDS:
                current[key] = {**old, "new": False, "seen_now": False}     # hold: may come back
            else:
                resolved.append({"type": key[0], "target": key[1], "first_seen": old["first_seen"],
                                 "last_seen": old.get("last_seen"), "resolved_at": iso(now)})
        self.active = current
        failures = list(current.values())
        status = "critical" if any(f["severity"] == "critical" for f in failures) else \
                 "warning" if failures else "normal"
        missing = [k for k in ("dip_min_60s", "generation_changes", "p95_min_2m")
                   if obs.get("prom", {}).get(k) is None]
        return AgentReport(agent="failure", status=status, confidence=1.0 if not missing else 0.7,
                           findings={"failures": failures, "resolved": resolved, "context": ctx,
                                     "missing_signals": missing, "observed_at": iso(now)})


# ---------------- live observation (read-only) ----------------

def collect_observation() -> dict:
    import boto3
    from kubernetes import client
    from core.metrics import core_api, prom_value

    core = core_api()
    apps = client.AppsV1Api()
    plain = client.ApiClient().sanitize_for_serialization       # -> kubectl-style JSON
    group = boto3.client("autoscaling", region_name=settings.aws_region).describe_auto_scaling_groups(
        AutoScalingGroupNames=[settings.asg_name])["AutoScalingGroups"][0]
    launch = {}                                   # the ASG API has no launch time; EC2 has
    if group["Instances"]:
        res = boto3.client("ec2", region_name=settings.aws_region).describe_instances(
            InstanceIds=[i["InstanceId"] for i in group["Instances"]])
        launch = {i["InstanceId"]: iso(i["LaunchTime"]) for r in res["Reservations"] for i in r["Instances"]}
    sel = f'namespace="{NS}",deployment="{DEP}"'
    p95 = (f'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{{namespace="{NS}"}}[1m])) by (le))')
    return {
        "observed_at": iso(datetime.now(timezone.utc)),
        "deployment": plain(apps.read_namespaced_deployment(DEP, NS)),
        "replicasets": plain(apps.list_namespaced_replica_set(NS, label_selector=f"app={DEP}").items),
        "pods": plain(core.list_namespaced_pod(NS, label_selector=f"app={DEP}").items),
        "events": plain(core.list_namespaced_event(NS, field_selector="reason=Evicted").items),
        "nodes": plain(core.list_node().items),
        "asg_instances": [{"InstanceId": i["InstanceId"], "LifecycleState": i["LifecycleState"],
                           "LaunchTime": launch.get(i["InstanceId"])} for i in group["Instances"]],
        "prom": {
            "dip_min_60s": prom_value(f"min_over_time((kube_deployment_spec_replicas{{{sel}}} - "
                                      f"kube_deployment_status_replicas_available{{{sel}}})"
                                      f"[{settings.replica_dip_seconds}s:15s])"),
            "generation_changes": prom_value(f"changes(kube_deployment_metadata_generation{{{sel}}}"
                                             f"[{settings.planned_change_window_seconds}s])"),
            "p95_min_2m": prom_value(f"min_over_time({p95}[2m:15s])"),
        },
    }
