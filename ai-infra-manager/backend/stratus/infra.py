"""Read-only Kubernetes watch for the dashboard (H2).

Watches Nodes (cluster) and Pods of the web Deployment in the app namespace, with get / list / watch ONLY (RBAC
deploy/manager/ai-manager-apps.yaml: ai-manager-backend-watch). Emits node.provisioning / ready / draining /
removed and pod.pending / ready / terminating / failed, records each to the infra_events table (so future runs
replay with the infrastructure animation), and keeps the current state in memory for /api/stratus/machines.

decisionId: attached when the audit links the change to an executed action - the newest executed action of a
matching type (node events: scale_nodes / replace_node within 600 s; pod events: scale_pods / rollback /
restart_pod within 180 s, or a node change within 600 s, since a drain moves pods).

Enabled with INFRA_WATCH=1 (the in-cluster backend). Never writes to the cluster.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from core.config import settings

log = logging.getLogger("stratus.infra")

NODE_ACTIONS = ("scale_nodes", "replace_node")
POD_ACTIONS = ("scale_pods", "rollback", "restart_pod")


def node_role(labels: dict) -> str:
    if labels.get(settings.loadgen_node_label) == "true":
        return "loadgen"
    if "node-role.kubernetes.io/control-plane" in labels or "node-role.kubernetes.io/master" in labels:
        return "server"
    return "worker"


def node_view(n) -> dict:
    md, st, sp = n.metadata, n.status, n.spec
    labels = md.labels or {}
    ready = any(c.type == "Ready" and c.status == "True" for c in (st.conditions or []))
    itype = labels.get("node.kubernetes.io/instance-type") or labels.get("beta.kubernetes.io/instance-type")
    src = "node label"
    if not itype or itype == "k3s":      # k3s without a cloud provider labels every node "k3s"
        from backend.stratus.prom import TYPE_BY_ROLE
        itype, src = TYPE_BY_ROLE.get(node_role(labels)), "cluster setup (k3s node label says only 'k3s')"
    return {"name": md.name, "role": node_role(labels), "instanceType": itype, "instanceTypeSource": src,
            "ready": ready, "cordoned": bool(sp.unschedulable), "created": md.creation_timestamp.isoformat()
            if md.creation_timestamp else None, "deleting": md.deletion_timestamp is not None}


def node_state(v: dict) -> str:
    if v.get("deleting"):
        return "removed"
    if v.get("cordoned"):
        return "draining"
    if v.get("ready"):
        return "ready"
    try:      # NotReady: a new node is joining; an old one (> 5 min) has stopped responding
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(v["created"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        age = 0
    return "notready" if age > 300 else "provisioning"


def pod_view(p) -> dict:
    md, st = p.metadata, p.status
    ready = any(c.type == "Ready" and c.status == "True" for c in (st.conditions or []))
    failed = st.phase == "Failed" or any(
        (cs.state and cs.state.waiting and cs.state.waiting.reason in ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"))
        or (cs.last_state and cs.last_state.terminated and cs.last_state.terminated.reason == "OOMKilled"
            and cs.state and not cs.state.running)
        for cs in (st.container_statuses or []))
    return {"name": md.name, "node": p.spec.node_name, "phase": st.phase, "ready": ready, "failed": failed,
            "deleting": md.deletion_timestamp is not None,
            "created": md.creation_timestamp.isoformat() if md.creation_timestamp else None,
            "image": (p.spec.containers[0].image if p.spec.containers else None)}


def pod_state(v: dict) -> str:
    if v.get("deleting"):
        return "terminating"
    if v.get("failed"):
        return "failed"
    return "ready" if v.get("ready") else "pending"


def link_decision(session, kind: str, ts: datetime) -> int | None:
    from core.db import Action
    is_node = kind.startswith("node.")
    acts = NODE_ACTIONS if is_node else POD_ACTIONS + NODE_ACTIONS
    rows = (session.query(Action).filter(Action.action.in_(acts), Action.status.in_(("success", "pending", "rolled_back")),
                                         Action.ts >= ts - timedelta(seconds=600), Action.ts <= ts)
            .order_by(Action.ts.desc()).limit(5).all())
    for a in rows:
        age = (ts - (a.ts if a.ts.tzinfo else a.ts.replace(tzinfo=timezone.utc))).total_seconds()
        if a.action in NODE_ACTIONS or age <= 180:
            return a.decision_id
    return None


class InfraWatch:
    def __init__(self, session_factory=None):
        self.sf = session_factory
        self.nodes: dict[str, dict] = {}
        self.pods: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.running = False
        self.error: str | None = None
        self.started_at: str | None = None
        self._init = {"node": True, "pod": True}   # the first list is the baseline, not events

    def snapshot(self) -> dict:
        with self.lock:
            return {"available": self.running, "error": self.error, "since": self.started_at,
                    "nodes": [{**v, "state": node_state(v)} for v in self.nodes.values()],
                    "pods": [{**v, "state": pod_state(v)} for v in self.pods.values()]}

    def record(self, kind: str, name: str, node: str | None, data: dict) -> None:
        from core.db import InfraEvent, get_session
        now = datetime.now(timezone.utc)
        try:
            with get_session(self.sf) as s:
                did = link_decision(s, kind, now)
                s.add(InfraEvent(ts=now, kind=kind, name=name, node=node, decision_id=did, data=data))
                s.commit()
        except Exception as e:                  # DB down: the watch keeps the in-memory state
            log.warning("infra event not recorded: %s", type(e).__name__)

    def on_node(self, typ: str, obj) -> None:
        v = node_view(obj)
        with self.lock:
            old = self.nodes.get(v["name"])
            if typ == "DELETED":
                self.nodes.pop(v["name"], None)
                new_state = "removed"
            else:
                self.nodes[v["name"]] = v
                new_state = node_state(v)
        old_state = node_state(old) if old else None
        if new_state != old_state and not (old is None and typ == "ADDED" and self._init["node"]):
            self.record(f"node.{new_state}", v["name"], v["name"], v)

    def on_pod(self, typ: str, obj) -> None:
        v = pod_view(obj)
        with self.lock:
            old = self.pods.get(v["name"])
            if typ == "DELETED":
                self.pods.pop(v["name"], None)
                new_state = "removed"
            else:
                self.pods[v["name"]] = v
                new_state = pod_state(v)
        old_state = pod_state(old) if old else None
        if new_state == "removed":
            if old_state != "terminating":
                self.record("pod.terminating", v["name"], v["node"], v)
            self.record("pod.removed", v["name"], v["node"], v)
        elif new_state != old_state and not (old is None and typ == "ADDED" and self._init["pod"]):
            self.record(f"pod.{new_state}", v["name"], v["node"], v)


    def _loop(self, kind: str):
        from kubernetes import client, watch
        v1 = client.CoreV1Api()
        sel = f"app={settings.k8s_deployment}"
        while True:
            try:
                if kind == "node":
                    lst = v1.list_node()
                    fn, handler = v1.list_node, self.on_node
                    kw = {}
                else:
                    lst = v1.list_namespaced_pod(settings.k8s_namespace, label_selector=sel)
                    fn, handler = v1.list_namespaced_pod, self.on_pod
                    kw = {"namespace": settings.k8s_namespace, "label_selector": sel}
                for o in lst.items:
                    handler("ADDED", o)
                self._init[kind] = False
                rv = lst.metadata.resource_version
                for e in watch.Watch().stream(fn, resource_version=rv, timeout_seconds=300, **kw):
                    handler(e["type"], e["object"])
                self.error = None
            except Exception as e:      # API hiccup / 410 Gone: relist after a pause
                self.error = f"{kind} watch: {type(e).__name__}"
                log.warning(self.error)
                time.sleep(5)

    def start(self) -> bool:
        try:
            from kubernetes import config
            try:
                config.load_incluster_config()
            except config.ConfigException:
                config.load_kube_config()
        except Exception as e:
            self.error = f"no Kubernetes credentials ({type(e).__name__})"
            return False
        self.running = True
        self.started_at = datetime.now(timezone.utc).isoformat()
        for k in ("node", "pod"):
            threading.Thread(target=self._loop, args=(k,), daemon=True, name=f"infra-{k}").start()
        return True


WATCH: InfraWatch | None = None


def start_if_enabled(session_factory=None) -> InfraWatch | None:
    global WATCH
    if WATCH is None and os.environ.get("INFRA_WATCH", "0") == "1":
        WATCH = InfraWatch(session_factory)
        WATCH.start()
    return WATCH
