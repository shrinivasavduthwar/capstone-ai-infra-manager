"""Recovery agent: turns failures into PROPOSED actions with reasons.

It never changes anything and must never import core.actions (a test checks this).
The decision agent (Day 4) decides; core.actions executes.

Rules
  rollback         always TO the last known-good image (passed verification), with from_image = the
                   image seen now; no known-good image other than the running one -> wait + human
  crash_loop       image changed recently -> rollback; otherwise restart_pod (low confidence)
  image_pull       image changed recently -> rollback; otherwise wait for a human
  oom_killed       repeated (>= 2 restarts or >= 2 pods): new image -> rollback, else restart_pod;
                   a single OOM -> wait (the kubelet already restarted the container)
  evicted*         restart_pod on the evicted pod (removes the stopped pod, which k3s
                   leaves as Succeeded; the ReplicaSet has already started a replacement)
  node_not_ready / node_missing (worker in the ASG)
                   replace_node(instance_id): the ASG launches a replacement and the stale
                   Node object is removed; not in the ASG (server) -> wait + human
  high_latency     scale_pods replicas + 1 (scale_nodes +1 if pods are at the maximum)
  replica_dip      pod_replaced and back to desired -> wait (self-healed);
                   stuck -> wait + ask a human (cause unknown)
"""

from core.config import settings
from core.schemas import AgentReport

PRIORITY = {"rollback": 0, "replace_node": 1, "scale_nodes": 2, "restart_pod": 3, "scale_pods": 4, "wait": 9}


def proposal(action, params, reasons, failures, confidence, followup=None):
    return {"action": action, "params": params, "reasons": reasons, "confidence": confidence,
            "for_failures": [f"{f['type']}:{f['target']}" for f in failures],
            "followup": followup}


def rollback_or_wait(what, extra, failures, confidence, ctx):
    """A rollback goes TO the last KNOWN-GOOD image (passed verification in the loop), never just to the
    previous revision, and names the image it saw (from_image) so core.actions refuses it if the deployment
    changed before it runs (Day 7: a 5-min-late rollback restored v2-broken). No known-good image other than
    the running one -> wait for a human."""
    current = ctx.get("current_image")
    target = next((g for g in ctx.get("known_good") or [] if g != current), None)
    if target is None:
        return proposal("wait", {}, what + extra + [
            "no known-good image (one that passed verification) other than the running one is recorded, "
            "so there is no safe rollback target"], failures, 0.5,
            followup="a human should choose the image to roll back to")
    return proposal("rollback", {"to_image": target, "from_image": current},
                    what + extra + [f"roll back to the last known-good image {target} (passed verification)"],
                    failures, confidence)


def image_change_reason(ctx):
    return (f"image changed from {ctx['previous_image']} to {ctx['current_image']} "
            f"(revision {ctx['current_revision']}, created {ctx['current_rs_created']}, "
            f"< {settings.recent_image_change_minutes} min ago)")


POD_FAILURES = ("crash_loop", "image_pull", "oom_killed")


def of_old_revision(f: dict, ctx: dict) -> bool:
    """A pod failure from a ReplicaSet that is no longer the current one (pod name =
    <replicaset>-<suffix>). Seen live 2026-11-17: right after a rollback the broken pod's
    CrashLoop finding was still open, and with "image changed recently" (the rollback itself)
    the agent proposed a second rollback, which would have restored the broken image."""
    rs = ctx.get("current_rs")
    return bool(rs) and f["type"] in POD_FAILURES and not f["target"].startswith(rs + "-")


def propose(failures: list[dict], ctx: dict) -> list[dict]:
    by_type: dict[str, list[dict]] = {}
    old = [f for f in failures if of_old_revision(f, ctx)]
    for f in failures:
        if f not in old:
            by_type.setdefault(f["type"], []).append(f)
    out = []
    if old:
        out.append(proposal("wait", {}, [f"{f['type']} in {f['target']}, a pod of an older revision "
                                         f"(current ReplicaSet {ctx['current_rs']})" for f in old]
                            + ["that revision is already being replaced: no rollback or restart for it"],
                            old, 0.6))
    recent_image = ctx.get("image_changed_recently", False)

    crash = by_type.get("crash_loop", [])
    if crash:
        what = [f"{f['target']} in CrashLoopBackOff (restarts {f['evidence']['restarts']}, "
                f"last exit code {f['evidence']['last_exit_code']})" for f in crash]
        if recent_image:
            out.append(rollback_or_wait(what, [image_change_reason(ctx),
                                "the crash started with the new image, so the old image is the safe state"],
                                crash, 0.9, ctx))
        else:
            out.append(proposal("restart_pod", {"pod": crash[0]["target"]}, what + [
                "no recent image change, so a rollback would not help; a restart may clear a bad state"],
                crash, 0.3, followup="check the container logs if it keeps crashing"))

    pull = by_type.get("image_pull", [])
    if pull:
        what = [f"{f['target']}: {f['evidence']['reason']} for {f['evidence']['image']}" for f in pull]
        if recent_image and ctx.get("previous_image"):
            out.append(rollback_or_wait(what, [image_change_reason(ctx),
                                "the new image cannot be pulled"], pull, 0.9, ctx))
        else:
            out.append(proposal("wait", {}, what + ["no recent image change to roll back"], pull, 0.5,
                                followup="a human should check the image name and registry"))

    oom = by_type.get("oom_killed", [])
    if oom:
        restarts = max(f["evidence"]["restarts"] for f in oom)
        what = [f"{f['target']} OOMKilled at {f['evidence']['oom_finished_at']} "
                f"(limit {f['evidence']['memory_limit'] // 2**20} MiB, restarts {f['evidence']['restarts']})"
                for f in oom]
        repeated = restarts >= 2 or len(oom) >= 2
        if repeated and recent_image:
            out.append(rollback_or_wait(what, ["repeated OOM", image_change_reason(ctx),
                                "a memory leak that arrived with the new image"], oom, 0.8, ctx))
        elif repeated:
            worst = max(oom, key=lambda f: f["evidence"]["restarts"])
            out.append(proposal("restart_pod", {"pod": worst["target"]}, what + [
                "repeated OOM without an image change: restart frees the leaked memory"], oom, 0.5,
                followup="memory keeps growing: look for a leak or raise the limit"))
        else:
            out.append(proposal("wait", {}, what + ["single OOM: the kubelet already restarted the container"],
                                oom, 0.6))

    for kind in ("evicted_disk_full", "evicted"):
        for f in by_type.get(kind, []):
            reasons = [f"{f['target']} was evicted: {f['evidence']['message']}"]
            if kind == "evicted_disk_full":
                reasons.append(f"/data is limited to {settings.data_disk_limit_bytes // 2**20} MiB; "
                               "the replacement pod starts with an empty /data")
            out.append(proposal("restart_pod", {"pod": f["target"]},
                                reasons + ["deleting the stopped pod (Failed or Succeeded) cleans it up; "
                                           "the ReplicaSet has already replaced it"], [f], 0.7))

    dead = by_type.get("node_not_ready", []) + by_type.get("node_missing", [])
    for f in dead:
        detail = f["evidence"].get("reason") or f["evidence"].get("note")
        in_asg = f["type"] == "node_missing" or f["evidence"].get("in_asg")
        is_worker = f["evidence"].get("role") == "worker"
        if not in_asg and is_worker:
            out.append(proposal("replace_node", {"instance_id": f["target"]}, [
                f"{f['target']}: {f['type']} since {f['first_seen']} ({detail})",
                f"the worker is no longer in {settings.asg_name} (the ASG already replaced it), but its "
                "Node object is still there and its pods still count as replicas",
                "replace_node only deletes the stale Node object here; actions.py checks the instance "
                f"was launched by {settings.asg_name} (EC2 tag)"], [f], 0.8))
        elif in_asg:
            out.append(proposal("replace_node", {"instance_id": f["target"]}, [
                f"{f['target']}: {f['type']} since {f['first_seen']} ({detail})",
                "terminate exactly this instance without lowering the ASG desired count, so the ASG "
                "launches a fresh worker; the stale Node object is deleted and its pods are recreated"],
                [f], 0.8))
        else:
            out.append(proposal("wait", {}, [
                f"{f['target']}: {f['type']} ({detail})",
                f"not an instance of {settings.asg_name} (the k3s server or an already-removed worker), "
                "so replace_node is not allowed"], [f], 0.4,
                followup=f"a human should check {f['target']}"))

    slow = by_type.get("high_latency", [])
    if slow:
        p95 = slow[0]["evidence"]["p95_min_2m_seconds"]
        replicas = ctx.get("replicas_spec") or 0
        reason = f"p95 latency stayed above {settings.sla_p95_seconds}s for 2 minutes (lowest {p95}s)"
        if replicas < settings.max_pods:
            out.append(proposal("scale_pods", {"replicas": replicas + 1},
                                [reason, f"add one pod: {replicas} -> {replicas + 1}"], slow, 0.7))
        else:
            out.append(proposal("scale_nodes", {"delta": 1},
                                [reason, f"pods already at the maximum ({settings.max_pods}); add a node"], slow, 0.5))

    dips = by_type.get("replica_dip", [])
    if dips:
        stuck = [f for f in dips if f["evidence"]["kind"] == "stuck"]
        replaced = [f for f in dips if f["evidence"]["kind"] == "pod_replaced"]
        if stuck:
            f = stuck[0]["evidence"]
            out.append(proposal("wait", {}, [f"{f['available']} of {f['desired']} replicas available "
                                             f"for over {settings.replica_dip_seconds} s",
                                             "cause not identified by another detector"], stuck, 0.4,
                                followup="a human should check pending pods and events"))
        if replaced:
            healed = all(f["evidence"]["available"] >= f["evidence"]["desired"] for f in replaced)
            out.append(proposal("wait", {}, [
                f"pod replaced without a planned change: {', '.join(f['target'] for f in replaced)}",
                "already back to the desired replica count, the Deployment healed itself" if healed
                else "replacement still starting"], replaced, 0.8 if healed else 0.6))
    return out


def run(failure_report: AgentReport, known_good: list[str] | None = None) -> AgentReport:
    """known_good: known-good images, most recently verified first (the loop reads them from the DB)."""
    failures = failure_report.findings.get("failures", [])
    ctx = {**failure_report.findings.get("context", {}), "known_good": known_good or []}
    proposals = sorted(propose(failures, ctx), key=lambda p: (PRIORITY[p["action"]], -p["confidence"]))
    top = proposals[0] if proposals else None
    return AgentReport(
        agent="recovery",
        status=failure_report.status,
        findings={"proposals": proposals, "failures_considered": len(failures)},
        proposed_action={"action": top["action"], "params": top["params"]} if top else None,
        confidence=top["confidence"] if top else 1.0)
