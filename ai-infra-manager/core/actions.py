"""THE ONLY CODE THAT CHANGES INFRASTRUCTURE.

Every request goes through execute(), which:
  1. checks the action and its parameters against the guardrails (pods 1-10, nodes 0-2)
  2. checks the mode: agents only act in "autonomous" mode, otherwise the request is
     stored as a recommendation; humans can always request (still guarded)
  3. checks the cooldown for this kind of action (asymmetric: core/cooldown.py)
  4. runs it (or only describes it when DRY_RUN is on)
  5. stores the request and its result in PostgreSQL and in the S3 audit bucket
     (also refused requests, so the audit trail is complete)

Verification after 60 s and rollback-if-worse come with the agent loop (Day 4).

CLI (for tests/demos):
  python -m core.actions scale_pods replicas=4 [--dry-run] [--as agent] [--mode autonomous]
  python -m core.actions scale_nodes delta=-1 [instance_id=i-...] --dry-run
  python -m core.actions scale_nodes delta=-1 instance_id=i-... --teardown   (end of an experiment; no cooldown)
  python -m core.actions replace_node instance_id=i-... --dry-run
  python -m core.actions block_ip ip=198.51.100.77 ttl_minutes=30 --dry-run
  python -m core.actions state
"""

import ipaddress
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import boto3
from kubernetes import client
from sqlalchemy import text

from core import cooldown
from core.config import ALLOWED_ACTIONS, settings
from core.db import Action, get_session
from core.metrics import core_api
from core.schemas import ActionResult

NS, DEP = settings.k8s_namespace, settings.k8s_deployment
SESSION_FACTORY = None          # tests replace this with a SQLite session factory


class Rejected(Exception):
    """A guardrail, the mode or the cooldown refused the request."""


# ===================== pure rules (no cluster needed, unit-tested) =====================

def _int(params: dict, key: str) -> int:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise Rejected(f"'{key}' must be an integer, got {value!r}")
    return value


def check_asg_member(instance_id, state: dict, allow_former: bool = False) -> None:
    """Only instances of the capstone-workers ASG may be removed or replaced (never the server).
    allow_former: also accept an instance the ASG already terminated (EC2 tag
    aws:autoscaling:groupName = capstone-workers), so its stale Node object can be cleaned up."""
    if not isinstance(instance_id, str) or not instance_id.startswith("i-"):
        raise Rejected(f"instance_id must look like 'i-...', got {instance_id!r}")
    if instance_id in state["asg_instances"]:
        return
    if allow_former and instance_id in state.get("asg_former_instances", []):
        return
    raise Rejected(f"{instance_id} is not an instance of ASG {settings.asg_name}")


def check_not_loadgen(instance_id: str, state: dict) -> None:
    """The load-generator worker (label capstone/loadgen=true) runs Locust, not web: removing or
    replacing it would stop the experiment, so agents and humans may not do it via actions."""
    if instance_id in state.get("loadgen_nodes", []):
        raise Rejected(f"{instance_id} is the load-generator node ({settings.loadgen_node_label}=true); "
                       "it is never removed or replaced by actions")


def removable_workers(state: dict) -> list[str]:
    return [i for i in state["asg_instances"] if i not in state.get("loadgen_nodes", [])]


def check_guardrails(action: str, params: dict, state: dict) -> None:
    """Raise Rejected if the request breaks a rule. `state` is the current cluster state."""
    if action not in ALLOWED_ACTIONS:
        raise Rejected(f"unknown action '{action}' (allowed: {', '.join(ALLOWED_ACTIONS)})")
    allowed_params = {"scale_pods": {"replicas"}, "scale_nodes": {"delta", "instance_id"},
                      "replace_node": {"instance_id"}, "restart_pod": {"pod"}, "rollback": {"to_image", "from_image"},
                      "block_ip": {"ip", "ttl_minutes"}, "wait": {"seconds"}}[action]
    extra = set(params) - allowed_params
    if extra:
        raise Rejected(f"unexpected parameters for {action}: {sorted(extra)}")

    if action == "scale_pods":
        replicas = _int(params, "replicas")
        if not settings.min_pods <= replicas <= settings.max_pods:
            raise Rejected(f"replicas={replicas} outside guardrail {settings.min_pods}-{settings.max_pods}")
    elif action == "scale_nodes":
        delta = _int(params, "delta")
        if delta not in (1, -1):
            raise Rejected("scale_nodes changes one node at a time (delta must be +1 or -1)")
        target = state["asg_desired"] + delta
        if not settings.min_nodes <= target <= settings.max_nodes:
            raise Rejected(f"worker nodes would become {target}, outside guardrail "
                           f"{settings.min_nodes}-{settings.max_nodes}")
        if "instance_id" in params:
            if delta != -1:
                raise Rejected("instance_id is only used with delta=-1 (which worker to remove)")
            check_asg_member(params["instance_id"], state)
            check_not_loadgen(params["instance_id"], state)
        elif delta == -1 and not removable_workers(state):
            raise Rejected("no web worker to remove: the only ASG worker(s) are load generators "
                           f"({', '.join(state.get('loadgen_nodes', []))})")
    elif action == "replace_node":
        if "instance_id" not in params:
            raise Rejected("replace_node needs instance_id")
        check_asg_member(params["instance_id"], state, allow_former=True)
        check_not_loadgen(params["instance_id"], state)
    elif action == "restart_pod":
        pod = params.get("pod")
        if pod is not None and not (isinstance(pod, str) and pod.startswith(f"{DEP}-")):
            raise Rejected(f"restart_pod only restarts '{DEP}-*' pods, got {pod!r}")
    elif action == "block_ip":
        check_block_ip(params, state)
    elif action == "rollback":
        rollback_target(params, state)
    elif action == "wait" and "seconds" in params:
        if not 0 <= _int(params, "seconds") <= 300:
            raise Rejected("wait seconds must be 0-300")


def active_blocks(blocklist: dict | None, now: datetime) -> dict[str, str]:
    """Entries of the web-blocklist ConfigMap that have not expired yet (ip -> expiry ISO)."""
    return {ip: exp for ip, exp in (blocklist or {}).items() if datetime.fromisoformat(exp) > now}


def check_block_ip(params: dict, state: dict, now: datetime | None = None) -> None:
    """block_ip guardrails: a valid public IP that is not ours, a TTL of 1-60 min, at most
    20 active entries, not already blocked."""
    now = now or datetime.now(timezone.utc)
    raw = params.get("ip")
    try:
        ip = ipaddress.ip_address(raw if isinstance(raw, str) else "")
    except ValueError:
        raise Rejected(f"ip must be a valid IPv4/IPv6 address, got {raw!r}")
    protected = (list(settings.never_block_cidrs) + list(settings.operator_cidrs)
                 + list(state.get("protected_cidrs", [])))
    hit = next((n for n in protected if ip in ipaddress.ip_network(n, strict=False)), None)
    if hit:
        raise Rejected(f"{ip} is in a protected range ({hit}): private/cluster/VPC or the operator's own IPs")
    ttl = _int(params, "ttl_minutes")
    if not 1 <= ttl <= settings.block_ip_max_ttl_minutes:
        raise Rejected(f"ttl_minutes={ttl} outside 1-{settings.block_ip_max_ttl_minutes}")
    active = active_blocks(state.get("blocklist"), now)
    if str(ip) in active:
        raise Rejected(f"{ip} is already blocked until {active[str(ip)]}")
    if len(active) >= settings.block_ip_max_entries:
        raise Rejected(f"blocklist full: {len(active)} active entries (max {settings.block_ip_max_entries})")


def rollback_target(params: dict, state: dict) -> str:
    """The image a rollback goes TO: always a KNOWN-GOOD image (one that passed verification in the agent
    loop, table known_good), never just "the previous revision" (Day 7: a late `rollout undo` restored
    v2-broken). to_image, if given, must be known-good; otherwise the most recently verified known-good image
    that is not the running one. from_image, if given, must still be the running image (else the decision
    is stale and nothing is done)."""
    current = state.get("image")
    if params.get("from_image") is not None and params["from_image"] != current:
        raise Rejected(f"stale rollback: the deployment now runs {current}, the decision was made for "
                       f"{params['from_image']}; nothing done")
    good = state.get("known_good") or []
    if params.get("to_image") is not None:
        target = params["to_image"]
        if target not in good:
            raise Rejected(f"{target} is not a known-good image (verified: {good or 'none yet'})")
    else:
        target = next((g for g in good if g != current), None)
        if target is None:
            raise Rejected("no known-good image other than the running one has been recorded yet; "
                           "a human must choose the rollback target")
    if target == current:
        raise Rejected(f"the deployment already runs the known-good image {current}")
    return target


def check_teardown(action: str, params: dict) -> None:
    """requested_by="teardown" (only finish_overload.sh uses it, via `--teardown`): removing the
    experiment's workers at the end of a run, one after another. It skips the scale-down cooldown
    (which exists to stop flapping under live load) but nothing else: guardrails, the
    load-generator guard, drain, audit to Postgres and S3. Only scale_nodes -1 of a named worker."""
    if action != "scale_nodes" or params.get("delta") != -1 or "instance_id" not in params:
        raise Rejected("teardown only removes a named worker: scale_nodes delta=-1 instance_id=i-...")


def mode_allows(requested_by: str, mode: str) -> bool:
    """Humans may always ask. Agents only act alone in autonomous mode."""
    return requested_by != "agent" or mode == "autonomous"


# last_success / cooldown_for live in core/cooldown.py (the decision agent checks the same rules
# read-only, without importing this module)
from core.cooldown import cooldown_for, last_success  # noqa: E402,F401


# ===================== cluster state and the real operations =====================

def apps_api() -> client.AppsV1Api:
    core_api()                                         # loads kube config once
    return client.AppsV1Api()


def asg_client():
    return boto3.client("autoscaling", region_name=settings.aws_region)


def read_blocklist() -> dict | None:
    """Entries of the web-blocklist ConfigMap (ip -> expiry ISO), None if it does not exist."""
    try:
        cm = core_api().read_namespaced_config_map(settings.blocklist_configmap, NS)
    except client.ApiException as e:
        if e.status == 404:
            return None
        raise
    return json.loads((cm.data or {}).get("blocked.json", "{}")).get("entries", {})


def protected_cidrs() -> list[str]:
    """The operator's ranges as currently allowed in capstone-sg, plus our instances' public IPs."""
    ec2 = boto3.client("ec2", region_name=settings.aws_region)
    out = []
    for g in ec2.describe_security_groups(Filters=[{"Name": "group-name",
                                                    "Values": [settings.security_group_name]}])["SecurityGroups"]:
        for p in g["IpPermissions"]:
            out += [r["CidrIp"] for r in p.get("IpRanges", [])] + [r["CidrIpv6"] for r in p.get("Ipv6Ranges", [])]
    res = ec2.describe_instances(Filters=[{"Name": "tag:project", "Values": ["capstone"]}])
    out += [f"{i['PublicIpAddress']}/32" for r in res["Reservations"] for i in r["Instances"] if i.get("PublicIpAddress")]
    return sorted(set(out))


def get_state(action: str | None = None) -> dict:
    dep = apps_api().read_namespaced_deployment(DEP, NS)
    group = asg_client().describe_auto_scaling_groups(
        AutoScalingGroupNames=[settings.asg_name])["AutoScalingGroups"][0]
    extra = {"blocklist": read_blocklist(), "protected_cidrs": protected_cidrs()} if action == "block_ip" else {}
    if action == "rollback":
        from core.db import known_good_images
        with get_session(SESSION_FACTORY) as s:
            extra["known_good"] = known_good_images(s)
    return {
        **extra,
        "replicas_spec": dep.spec.replicas,
        "replicas_available": dep.status.available_replicas or 0,
        "image": dep.spec.template.spec.containers[0].image,
        "node_selector": dep.spec.template.spec.node_selector,
        "revision": (dep.metadata.annotations or {}).get("deployment.kubernetes.io/revision"),
        "replicas_updated": dep.status.updated_replicas or 0,
        "asg_desired": group["DesiredCapacity"],
        "asg_instances": [i["InstanceId"] for i in group["Instances"]],
        "asg_former_instances": former_asg_instances([i["InstanceId"] for i in group["Instances"]]),
        "loadgen_nodes": loadgen_nodes(),
    }


def loadgen_nodes() -> list[str]:
    return [n.metadata.name for n in core_api().list_node(
        label_selector=f"{settings.loadgen_node_label}=true").items]


def former_asg_instances(current: list[str]) -> list[str]:
    """Instances the ASG launched and has already stopped/terminated (EC2 keeps terminated
    instances visible for about an hour, with the aws:autoscaling:groupName tag)."""
    res = boto3.client("ec2", region_name=settings.aws_region).describe_instances(Filters=[
        {"Name": "tag:aws:autoscaling:groupName", "Values": [settings.asg_name]},
        {"Name": "instance-state-name", "Values": ["shutting-down", "terminated", "stopping", "stopped"]}])
    return [i["InstanceId"] for r in res["Reservations"] for i in r["Instances"] if i["InstanceId"] not in current]


def do_scale_pods(params, state):
    apps_api().patch_namespaced_deployment_scale(DEP, NS, {"spec": {"replicas": params["replicas"]}})
    return f"scaled {DEP} {state['replicas_spec']} -> {params['replicas']} replicas"


def do_restart_pod(params, state):
    pods = core_api().list_namespaced_pod(NS, label_selector=f"app={DEP}").items
    if params.get("pod"):
        pod = next((p for p in pods if p.metadata.name == params["pod"]), None)
        if pod is None:
            raise Rejected(f"pod {params['pod']} not found in {NS}")
    else:                                              # most restarts, then oldest
        pod = max(pods, key=lambda p: (sum(c.restart_count for c in (p.status.container_statuses or [])),
                                       -p.metadata.creation_timestamp.timestamp()))
    core_api().delete_namespaced_pod(pod.metadata.name, NS)
    return f"deleted pod {pod.metadata.name}; the Deployment creates a replacement"


def do_rollback(params, state):
    """Roll back TO the known-good image (rollback_target): copy the pod template of the newest ReplicaSet
    that runs it. Right before acting the Deployment is read again and must still run the image the checks
    saw (and from_image); the replace carries that read's resourceVersion, so a change in between makes the
    API server refuse it (409) instead of overwriting it."""
    rev = "deployment.kubernetes.io/revision"
    target = rollback_target(params, state)
    dep = apps_api().read_namespaced_deployment(DEP, NS)
    live = dep.spec.template.spec.containers[0].image
    if live != state.get("image"):
        raise Rejected(f"stale rollback: the deployment changed to {live} after the checks "
                       f"(saw {state.get('image')}); nothing done")
    rollback_target(params, {**state, "image": live})          # re-check against the live image
    sets = [rs for rs in apps_api().list_namespaced_replica_set(NS, label_selector=f"app={DEP}").items
            if any(o.kind == "Deployment" and o.name == DEP for o in rs.metadata.owner_references or [])
            and rs.spec.template.spec.containers[0].image == target]
    if not sets:
        raise Rejected(f"no ReplicaSet of {DEP} runs the known-good image {target}")
    good = max(sets, key=lambda rs: int(rs.metadata.annotations.get(rev, 0)))
    template = good.spec.template
    template.metadata.labels.pop("pod-template-hash", None)
    dep.spec.template = template
    apps_api().replace_namespaced_deployment(DEP, NS, dep)      # dep.metadata.resource_version = the read above
    return (f"rolled back to the known-good image {target} (template of revision "
            f"{good.metadata.annotations.get(rev)}), from {live}")


def _pods_on(node: str) -> list:
    """Pods on a node that must move away (DaemonSet pods stay)."""
    return [p for p in core_api().list_pod_for_all_namespaces(field_selector=f"spec.nodeName={node}").items
            if not any(o.kind == "DaemonSet" for o in p.metadata.owner_references or [])]


def _node_ready(node: str) -> bool | None:
    """True/False from the Ready condition; None if the Node object does not exist."""
    try:
        n = core_api().read_node(node)
    except client.ApiException as e:
        if e.status == 404:
            return None
        raise
    return any(c.type == "Ready" and c.status == "True" for c in n.status.conditions or [])


def _remove_worker(node: str, decrement: bool) -> str:
    """Cordon + drain (only if the node is still Ready), terminate that exact instance
    in the ASG, delete the Node object. decrement=False makes the ASG launch a replacement.
    Worker node name == EC2 instance id (set by the launch template user-data)."""
    ready = _node_ready(node)
    steps = []
    if ready:
        core_api().patch_node(node, {"spec": {"unschedulable": True}})            # cordon
        for p in _pods_on(node):                                                   # drain
            core_api().create_namespaced_pod_eviction(p.metadata.name, p.metadata.namespace,
                client.V1Eviction(metadata=client.V1ObjectMeta(name=p.metadata.name,
                                                               namespace=p.metadata.namespace)))
        deadline = time.time() + 180
        while _pods_on(node):
            if time.time() > deadline:
                core_api().patch_node(node, {"spec": {"unschedulable": False}})   # undo cordon
                raise RuntimeError(f"drain of {node} timed out after 180 s; node uncordoned")
            time.sleep(5)
        steps.append("drained")
    else:
        # A NotReady node cannot run evictions; its pods are removed with the Node object.
        steps.append("not drained (node not Ready)" if ready is False else "no Node object")
    asg_client().terminate_instance_in_auto_scaling_group(InstanceId=node,
                                                          ShouldDecrementDesiredCapacity=decrement)
    steps.append("terminated in ASG" + (" (desired -1)" if decrement else " (desired unchanged, replacement launches)"))
    if ready is not None:
        core_api().delete_node(node)
        steps.append("Node object deleted")
    return f"{node}: " + ", ".join(steps)


def do_scale_nodes(params, state):
    if params["delta"] == 1:
        asg_client().set_desired_capacity(AutoScalingGroupName=settings.asg_name,
                                          DesiredCapacity=state["asg_desired"] + 1, HonorCooldown=False)
        return f"ASG desired {state['asg_desired']} -> {state['asg_desired'] + 1}"
    # -1: the given worker, or else the emptiest web worker that is in the ASG (never the load generator).
    node = params.get("instance_id")
    if node is None:
        workers = [n.metadata.name for n in core_api().list_node(label_selector="capstone/role=worker").items
                   if n.metadata.name in removable_workers(state)]
        if not workers:
            raise Rejected("no worker node in the ASG to remove")
        node = min(workers, key=lambda n: len(_pods_on(n)))
    return _remove_worker(node, decrement=True) + f"; ASG desired {state['asg_desired']} -> {state['asg_desired'] - 1}"


def do_replace_node(params, state):
    node = params["instance_id"]
    if node not in state["asg_instances"]:
        # The ASG already terminated it (and replaced it, unless desired was lowered); only the
        # stale Node object is left.
        # Deleting it lets Kubernetes remove the ghost pods so the Deployment recreates them.
        if _node_ready(node) is None:
            return f"{node}: already replaced by the ASG and no Node object left; nothing to do"
        core_api().delete_node(node)
        return f"{node}: already terminated by the ASG; stale Node object deleted"
    return _remove_worker(node, decrement=False)


def do_block_ip(params, state):
    """Write the web-blocklist ConfigMap (target-app v1.1 reads it). Expired entries are
    pruned on every write; the app itself ignores expired entries (auto-expiry)."""
    now = datetime.now(timezone.utc)
    entries = active_blocks(state.get("blocklist"), now)
    pruned = len(state.get("blocklist") or {}) - len(entries)
    until = (now + timedelta(minutes=params["ttl_minutes"])).replace(microsecond=0)
    entries[str(ipaddress.ip_address(params["ip"]))] = until.isoformat()
    body = client.V1ConfigMap(
        metadata=client.V1ObjectMeta(name=settings.blocklist_configmap, namespace=NS,
                                     labels={"app": DEP, "managed-by": "ai-infra-manager"}),
        data={"blocked.json": json.dumps({"entries": entries}, indent=1)})
    if state.get("blocklist") is None:
        core_api().create_namespaced_config_map(NS, body)
    else:
        core_api().replace_namespaced_config_map(settings.blocklist_configmap, NS, body)
    return (f"blocked {params['ip']} until {until.isoformat()} ({len(entries)} active, {pruned} expired pruned); "
            "pods see the change within ~1-2 min (kubelet ConfigMap sync)")


def do_wait(params, state):
    return "no change (wait)"


OPERATIONS = {"scale_pods": do_scale_pods, "restart_pod": do_restart_pod, "rollback": do_rollback,
              "scale_nodes": do_scale_nodes, "replace_node": do_replace_node, "block_ip": do_block_ip,
              "wait": do_wait}


# ===================== audit =====================

def audit_to_s3(row: Action) -> str:
    key = f"actions/{row.ts:%Y/%m/%d}/{row.ts:%H%M%S}-{row.id}-{row.action}.json"
    body = {c.name: getattr(row, c.name) for c in Action.__table__.columns}
    boto3.client("s3", region_name=settings.aws_region).put_object(
        Bucket=settings.audit_bucket, Key=key, ContentType="application/json",
        Body=json.dumps(body, default=str, indent=2).encode())
    return key


# ===================== write-ahead audit =====================

class WriteAheadFailed(Exception):
    pass


def _write_ahead(session, row: Action) -> None:
    """Before a state-changing operation: a 'pending' row in Postgres AND the same object in S3. If the
    process dies mid-action, that trace stays ('pending' = started, outcome unknown). The final result
    later overwrites the same row and the same S3 key. If either write fails, nothing is done."""
    row.status, row.message = "pending", f"started {row.action} {row.params} (outcome not yet known)"
    try:
        session.add(row)
        session.commit()                                        # gets row.id
        row.s3_key = audit_to_s3(row)
        session.commit()
    except Exception as e:
        session.rollback()
        raise WriteAheadFailed(f"write-ahead audit failed, nothing done: {type(e).__name__}") from e


def _finish(session, row: Action) -> None:
    """Final audit: update (or insert) the row, then (over)write its S3 object."""
    try:
        session.add(row)
        session.commit()
    except Exception as e:
        session.rollback()
        row.message += f" | DB audit failed: {type(e).__name__}"
        return
    try:
        row.s3_key = audit_to_s3(row)
    except Exception as e:
        row.message += f" | S3 audit failed: {type(e).__name__}"
    try:
        session.commit()
    except Exception:
        session.rollback()


def stale_pending(session=None, older_than_s: int = 300) -> list[dict]:
    """Actions still 'pending' after `older_than_s`: the process stopped mid-action (crash, kill)."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=older_than_s)
    with get_session(SESSION_FACTORY) as s:
        rows = s.query(Action).filter(Action.status == "pending").order_by(Action.ts).all()
        out = []
        for r in rows:
            ts = r.ts if r.ts.tzinfo else r.ts.replace(tzinfo=timezone.utc)
            if ts <= cutoff:
                out.append({"action_id": r.id, "ts": ts.isoformat(), "action": r.action, "params": r.params,
                            "requested_by": r.requested_by, "s3_key": r.s3_key})
        return out


# ===================== one active agent loop (laptop OR cluster, never both) =====================
#
# ConfigMap demo/ai-manager-control  data.loop_location = laptop | cluster | none   (set by a human:
#   ./scripts/manager.sh switch <where>; missing ConfigMap = "laptop", the pre-deployment default)
# Lease     demo/ai-manager-loop     holderIdentity = "<location>/<host>/<pid>", 90 s, renewed every pass
# A loop runs a pass only when loop_location names its own location AND it holds the lease (free, expired or
# already its own). execute() refuses agent requests from a process whose lease is not fresh, so even a loop
# started by mistake cannot act. Human and teardown requests are not affected.

CONTROL_CM, LEASE_NAME, LEASE_SECONDS = "ai-manager-control", "ai-manager-loop", 90
_LEASE = {"holder": None, "until": 0.0}


def loop_location_allowed(control: dict | None, location: str) -> tuple[bool, str]:
    where = (control or {}).get("loop_location", "laptop")
    if where not in ("laptop", "cluster", "none"):
        return False, f"{CONTROL_CM}.loop_location={where!r} is not laptop|cluster|none: no loop may run"
    if where != location:
        return False, f"{CONTROL_CM}.loop_location={where}: the {location} loop stays idle"
    return True, f"{CONTROL_CM}.loop_location={where}"


def lease_decision(lease: dict | None, holder: str, now: float) -> tuple[bool, str]:
    """Pure: may `holder` take / renew the lease? lease = {"holder", "renew": epoch, "duration"} or None."""
    if not lease or not lease.get("holder"):
        return True, "lease free"
    if lease["holder"] == holder:
        return True, "lease renewed"
    left = lease["renew"] + lease["duration"] - now
    if left <= 0:
        return True, f"lease taken over from {lease['holder']} (expired {-left:.0f} s ago)"
    return False, f"lease held by {lease['holder']} for {left:.0f} s more"


def acquire_loop_lease(location: str, holder: str) -> dict:
    """Called by the agent loop before every pass. Returns {"ok", "why"}; ok=False -> skip the pass."""
    from kubernetes.client import V1Lease, V1LeaseSpec, V1ObjectMeta
    try:
        cm = core_api().read_namespaced_config_map(CONTROL_CM, NS).data or {}
    except client.ApiException as e:
        if e.status != 404:
            return {"ok": False, "why": f"control ConfigMap unreadable: {e.status}"}
        cm = None
    ok, why = loop_location_allowed(cm, location)
    if not ok:
        _LEASE.update(holder=None, until=0.0)
        return {"ok": False, "why": why}
    coord = client.CoordinationV1Api()
    now = datetime.now(timezone.utc)
    try:
        cur = coord.read_namespaced_lease(LEASE_NAME, NS)
        sp = cur.spec
        lease = {"holder": sp.holder_identity, "duration": sp.lease_duration_seconds or LEASE_SECONDS,
                 "renew": (sp.renew_time or sp.acquire_time or now).timestamp()}
    except client.ApiException as e:
        if e.status != 404:
            return {"ok": False, "why": f"lease unreadable: {e.status}"}
        cur, lease = None, None
    ok, lwhy = lease_decision(lease, holder, now.timestamp())
    if not ok:
        _LEASE.update(holder=None, until=0.0)
        return {"ok": False, "why": f"{why}; {lwhy}"}
    spec = V1LeaseSpec(holder_identity=holder, lease_duration_seconds=LEASE_SECONDS, renew_time=now,
                       acquire_time=now if not lease or lease["holder"] != holder else None)
    try:
        if cur is None:
            coord.create_namespaced_lease(NS, V1Lease(metadata=V1ObjectMeta(name=LEASE_NAME), spec=spec))
        else:
            cur.spec.holder_identity, cur.spec.lease_duration_seconds, cur.spec.renew_time = holder, LEASE_SECONDS, now
            if spec.acquire_time:
                cur.spec.acquire_time = now
            coord.replace_namespaced_lease(LEASE_NAME, NS, cur)      # resourceVersion: a racing writer gets 409
    except client.ApiException as e:
        _LEASE.update(holder=None, until=0.0)
        return {"ok": False, "why": f"{why}; lease write refused ({e.status}): another loop got it first"}
    _LEASE.update(holder=holder, until=time.time() + LEASE_SECONDS - 15)
    return {"ok": True, "why": f"{why}; {lwhy}"}


def holds_loop_lease() -> bool:
    return bool(_LEASE["holder"]) and time.time() < _LEASE["until"]


# ===================== the one entry point =====================

def execute(action: str, params: dict | None = None, requested_by: str = "human",
            decision_id: int | None = None, mode: str | None = None, dry_run: bool | None = None,
            skip_cooldown: bool = False, actor: str | None = None, actor_role: str | None = None) -> ActionResult:
    """Run one action through all checks. Never raises for a refused or failed action."""
    params = dict(params or {})
    mode = mode or settings.mode
    dry_run = settings.dry_run if dry_run is None else dry_run
    now = datetime.now(timezone.utc)
    row = Action(ts=now, decision_id=decision_id, action=str(action), params=params,
                 requested_by=requested_by, mode=mode, dry_run=dry_run, status="failed", message="",
                 actor=(str(actor)[:64] if actor else None), actor_role=(str(actor_role)[:20] if actor_role else None))

    with get_session(SESSION_FACTORY) as session:
        # Audit first: if the actions table cannot be written, do NOTHING (night4 finish: with Postgres down a
        # teardown drained + terminated a worker, then the commit failed -> no DB row and no S3 audit).
        try:
            session.execute(text("SELECT 1"))
        except Exception as e:
            session.rollback()
            return ActionResult(action=action if action in ALLOWED_ACTIONS else "wait", params=params,
                                status="failed", ts=now,
                                message=f"audit database unreachable, nothing done: {type(e).__name__}")
        try:
            state = get_state(action)
            row.before = state
            if requested_by == "agent" and settings.require_loop_lease and not holds_loop_lease():
                raise Rejected("this process does not hold the active-loop lease (demo/ai-manager-loop): "
                               "another loop may be active, nothing done")
            check_guardrails(action, params, state)
            teardown = requested_by == "teardown"
            if teardown:
                check_teardown(action, params)
            if not mode_allows(requested_by, mode):
                row.status = "recommended"
                row.message = f"mode '{mode}': stored as a recommendation, not executed"
            else:
                wait_s, kind, total = (0.0, "", 0) if (skip_cooldown or teardown) else \
                    cooldown_for(action, params, state, session, now)
                if wait_s > 0:
                    raise Rejected(f"cooldown ({kind}): {wait_s:.0f} s left of {total} s")
                if dry_run:
                    row.status = "dry_run"
                    row.message = f"DRY RUN: would run {action} {params}"
                else:
                    _write_ahead(session, row)                  # Rejected-like: nothing done if it fails
                    try:
                        row.message = OPERATIONS[action](params, state)
                        row.status = "success"
                    except BaseException as e:
                        if isinstance(e, Exception):
                            raise
                        row.status = "failed"                   # Ctrl-C / SystemExit in the middle
                        row.message = (f"interrupted during {action} ({type(e).__name__}): the change may be "
                                       "partly done, check the cluster")
                        _finish(session, row)
                        raise
                if teardown:
                    row.message = "teardown (cooldown not applied): " + row.message
                    row.after = get_state()
        except Rejected as e:
            row.status, row.message = "rejected", str(e)
        except WriteAheadFailed as e:
            row.status, row.message = "failed", str(e)
        except Exception as e:                                  # API errors etc.
            row.status, row.message = "failed", f"{type(e).__name__}: {e}"

        _finish(session, row)
        return ActionResult(action_id=row.id, action=action if action in ALLOWED_ACTIONS else "wait",
                            params=params, status=row.status, before=row.before, after=row.after,
                            message=row.message, ts=row.ts)


def _parse_cli(argv):
    action, params, kwargs = argv[0], {}, {}
    for i, arg in enumerate(argv[1:], start=1):
        if arg == "--dry-run":
            kwargs["dry_run"] = True
        elif arg == "--teardown":                      # finish_overload.sh only (see check_teardown)
            kwargs["requested_by"] = "teardown"
        elif arg in ("--as", "--mode"):
            continue
        elif argv[i - 1] == "--as":
            kwargs["requested_by"] = arg
        elif argv[i - 1] == "--mode":
            kwargs["mode"] = arg
        elif "=" in arg:
            key, value = arg.split("=", 1)
            params[key] = int(value) if value.lstrip("-").isdigit() else value
    return action, params, kwargs


if __name__ == "__main__":
    if sys.argv[1:] == ["state"]:
        print(json.dumps(get_state(), indent=2))
    elif sys.argv[1:] == ["pending"]:                   # actions interrupted mid-way (crash / kill)
        print(json.dumps(stale_pending(), indent=2))
    elif len(sys.argv) > 1:
        action, params, kwargs = _parse_cli(sys.argv[1:])
        print(execute(action, params, **kwargs).model_dump_json(indent=2))
    else:
        print(__doc__)
