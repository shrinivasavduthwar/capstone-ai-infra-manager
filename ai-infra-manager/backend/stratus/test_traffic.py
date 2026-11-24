"""Is the demo test traffic (scripts/demo_traffic.sh) running? Read-only, for the dashboard's "test traffic" label.

Reads ONE object: Deployment loadgen/demo-traffic (RBAC: get on that name only, deploy/manager/ai-manager.yaml).
Its offered rate is the RATE annotation the script writes (Locust users x 1 request/s each). Cached 15 s. Any error
-> {"running": False, "rps": None, "source": "<why>"}: the label is then simply not shown (never guessed).
"""
from __future__ import annotations

import time

NAMESPACE, NAME = "loadgen", "demo-traffic"
RATE_ANNOTATION = "capstone/demo-traffic-rps"
_cache: dict = {"t": 0.0, "v": None}


def read(apps_api=None) -> dict:
    try:
        if apps_api is None:
            from kubernetes import client, config
            try:
                config.load_incluster_config()
            except config.ConfigException:
                config.load_kube_config()
            apps_api = client.AppsV1Api()
        d = apps_api.read_namespaced_deployment(NAME, NAMESPACE)
    except Exception as e:
        status = getattr(e, "status", None)
        return {"running": False, "rps": None,
                "source": "not deployed" if status == 404 else f"not readable ({type(e).__name__})"}
    ready = (d.status.ready_replicas or 0) if d.status else 0
    want = (d.spec.replicas or 0) if d.spec else 0
    ann = (d.metadata.annotations or {}) if d.metadata else {}
    try:
        rps = float(ann.get(RATE_ANNOTATION)) if ann.get(RATE_ANNOTATION) else None
    except ValueError:
        rps = None
    return {"running": want > 0 and ready > 0, "rps": rps, "source": f"Deployment {NAMESPACE}/{NAME}"}


def state(ttl_s: float = 15.0) -> dict:
    now = time.monotonic()
    if _cache["v"] is None or now - _cache["t"] > ttl_s:
        _cache["v"], _cache["t"] = read(), now
    return _cache["v"]
