"""Read-only Prometheus queries for the dashboard (PROMETHEUS_URL; HTTP API GET only).

Live ticks (at most 1 Hz to the UI; the data itself changes with the 15-30 s scrape), the hero chart's last
30 minutes (range query, 15 s step), per-node CPU / memory, and - for replay exports of old runs - pod / node
state reconstructed from kube-state-metrics.
"""
from __future__ import annotations

import requests

from core.config import settings

NS = settings.k8s_namespace
Q = {
    "rps": f'sum(rate(http_requests_total{{namespace="{NS}"}}[1m]))',
    "p95": f'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{{namespace="{NS}"}}[1m])) by (le))',
    "err": f'sum(rate(http_requests_total{{namespace="{NS}",status=~"5.."}}[1m]))',
    "ready": f'kube_deployment_status_replicas_available{{namespace="{NS}",deployment="{settings.k8s_deployment}"}}',
    "spec": f'kube_deployment_spec_replicas{{namespace="{NS}",deployment="{settings.k8s_deployment}"}}',
    # Ready machines that can run app copies (the tainted load-generator worker excluded), for the capacity line
    # while the loop is idle (backend/stratus/service.py prom_ticks)
    "machines": 'count((kube_node_status_condition{condition="Ready",status="true"} == 1) '
                'unless on(node) kube_node_spec_taint{key="capstone/loadgen"})',
}
NODE_CPU = '1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[1m]))'
NODE_MEM = '1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes'
NODE_INFO = 'kube_node_info'
NODE_LABELS = 'kube_node_labels'
NODE_READY = 'kube_node_status_condition{condition="Ready",status="true"}'
POD_INFO = f'kube_pod_info{{namespace="{NS}",pod=~"{settings.k8s_deployment}-.*"}}'
POD_READY = f'kube_pod_status_ready{{namespace="{NS}",condition="true",pod=~"{settings.k8s_deployment}-.*"}}'
POD_DELETED = f'kube_pod_deletion_timestamp{{namespace="{NS}",pod=~"{settings.k8s_deployment}-.*"}}'
LOGIN_FAIL = f'sum by (source_ip) (rate(login_failures_total{{namespace="{NS}"}}[1m]))'


class PromError(RuntimeError):
    pass


def _get(path: str, params: dict, timeout: float = 8.0) -> list:
    try:
        r = requests.get(settings.prometheus_url.rstrip("/") + path, params=params, timeout=timeout)
        r.raise_for_status()
        j = r.json()
    except (requests.RequestException, ValueError) as e:
        raise PromError(type(e).__name__) from e
    if j.get("status") != "success":
        raise PromError(j.get("error", "query failed"))
    return j["data"]["result"]


def instant(expr: str, t: float | None = None) -> list:
    p = {"query": expr}
    if t is not None:
        p["time"] = t
    return _get("/api/v1/query", p)


def rng(expr: str, start: float, end: float, step: float = 15) -> list:
    return _get("/api/v1/query_range", {"query": expr, "start": start, "end": end, "step": step}, timeout=30)


def scalar(res: list) -> float | None:
    if not res:
        return None
    try:
        v = float(res[0]["value"][1])
    except (KeyError, ValueError, IndexError):
        return None
    return None if v != v else v          # NaN -> None


def tick() -> dict:
    """One live sample: traffic, response time, errors, app copies (None where Prometheus has no data)."""
    out = {}
    for k, expr in Q.items():
        out[k] = scalar(instant(expr))
    rps, err = out["rps"], out["err"]
    return {"source": "prometheus", "rps": None if rps is None else round(rps, 2),
            "p95_ms": None if out["p95"] is None else round(out["p95"] * 1000),
            "error_pct": round(100 * err / rps, 2) if (err is not None and rps) else (0.0 if rps else None),
            "ready": None if out["ready"] is None else int(out["ready"]),
            "spec": None if out["spec"] is None else int(out["spec"]),
            "machines": None if out["machines"] is None else int(out["machines"])}


def series(start: float, end: float, step: float = 15) -> dict:
    """Range series for the hero chart: {"rps": [[t, v], ...], "p95_ms": [...], "ready": [...]}; gaps kept."""
    out = {}
    for k, expr, f in (("rps", Q["rps"], lambda v: round(v, 2)), ("p95_ms", Q["p95"], lambda v: round(v * 1000)),
                       ("ready", Q["ready"], int), ("spec", Q["spec"], int), ("err", Q["err"], lambda v: round(v, 3)),
                       ("machines", Q["machines"], int)):
        res = rng(expr, start, end, step)
        pts = []
        if res:
            for t, v in res[0]["values"]:
                fv = float(v)
                if fv == fv:
                    pts.append([float(t), f(fv)])
        out[k] = pts
    return out


TAINT_LOADGEN = 'kube_node_spec_taint{key="capstone/loadgen"}'
POD_CRASH = (f'kube_pod_container_status_waiting_reason{{namespace="{NS}",pod=~"{settings.k8s_deployment}-.*",'
             f'reason=~"CrashLoopBackOff|ImagePullBackOff|ErrImagePull"}}')
# Instance types: kube_node_labels is empty on this cluster (no label allow-list), so reconstructed nodes take the
# type from the cluster's fixed setup (CLAUDE.md: server m7i-flex.large, workers c7i-flex.large, ASG launch template).
TYPE_BY_ROLE = {"server": "m7i-flex.large", "worker": "c7i-flex.large", "loadgen": "c7i-flex.large"}


def infra_range(start: float, end: float, step: float = 15) -> dict:
    """Node / pod state reconstructed from kube-state-metrics (replay of runs that have no recorded infra events).
    Returns {"initial": {"nodes": [...], "pods": [...]}, "events": [(t, kind, data), ...]} - 15 s resolution."""
    def per(expr, key):
        out = {}
        for r in rng(expr, start, end, step):
            k = r["metric"].get(key)
            out.setdefault(k, {"metric": r["metric"], "vals": {}})
            for t, v in r["values"]:
                out[k]["vals"][float(t)] = float(v)
        return out
    ready_n = per(NODE_READY, "node")
    taint = per(TAINT_LOADGEN, "node")
    pinfo = per(POD_INFO, "pod")
    pready = per(POD_READY, "pod")
    pdel = per(POD_DELETED, "pod")
    pcrash = per(POD_CRASH, "pod")
    times = sorted({t for d in (ready_n, pinfo) for x in d.values() for t in x["vals"]})

    def role(n):
        if n in taint:
            return "loadgen"
        return "worker" if (n or "").startswith("i-") else "server"

    ever_ready: set = set()

    def node_at(n, t):
        if t not in ready_n[n]["vals"]:
            return None
        if ready_n[n]["vals"][t] >= 1:
            ever_ready.add(n)
            return "ready"
        return "notready" if n in ever_ready else "provisioning"     # was Ready before: stopped responding

    def pod_at(p, t):
        if t not in pinfo[p]["vals"]:
            return None
        if p in pdel and pdel[p]["vals"].get(t):
            return "terminating"
        if p in pcrash and pcrash[p]["vals"].get(t):
            return "failed"
        return "ready" if (p in pready and pready[p]["vals"].get(t, 0) >= 1) else "pending"

    events, prev_n, prev_p, initial = [], {}, {}, None
    for t in times:
        cur_n = {n: s for n in ready_n if (s := node_at(n, t))}
        cur_p = {p: s for p in pinfo if (s := pod_at(p, t))}
        if initial is None:
            initial = {"t": t,
                       "nodes": [{"name": n, "role": role(n), "instanceType": TYPE_BY_ROLE[role(n)], "state": s,
                                  "ready": s == "ready"} for n, s in cur_n.items()],
                       "pods": [{"name": p, "node": pinfo[p]["metric"].get("node"), "state": s} for p, s in cur_p.items()]}
        else:
            for n, s in cur_n.items():
                if prev_n.get(n) != s:
                    events.append((t, f"node.{s}", {"name": n, "node": n, "role": role(n),
                                                    "instanceType": TYPE_BY_ROLE[role(n)]}))
            for n in prev_n:
                if n not in cur_n:
                    events.append((t, "node.removed", {"name": n, "node": n, "role": role(n)}))
            for p, s in cur_p.items():
                if prev_p.get(p) != s:
                    events.append((t, f"pod.{s}", {"name": p, "node": pinfo[p]["metric"].get("node")}))
            for p in prev_p:
                if p not in cur_p:
                    if prev_p[p] != "terminating":
                        events.append((t, "pod.terminating", {"name": p, "node": pinfo[p]["metric"].get("node")}))
                    events.append((t, "pod.removed", {"name": p, "node": pinfo[p]["metric"].get("node")}))
        prev_n, prev_p = cur_n, cur_p
    return {"initial": initial or {"t": start, "nodes": [], "pods": []}, "events": events}


def usage_range(start: float, end: float, step: float = 15) -> list[tuple[float, dict]]:
    """[(t, {node: {"cpu": frac, "mem": frac}})] from node-exporter, joined to node names by kube_node_info."""
    ip2node = {}
    for r in rng(NODE_INFO, start, end, step):
        ip2node[r["metric"].get("internal_ip")] = r["metric"].get("node")
    by_t: dict[float, dict] = {}
    for expr, key in ((NODE_CPU, "cpu"), (NODE_MEM, "mem")):
        for r in rng(expr, start, end, step):
            node = ip2node.get(r["metric"].get("instance", "").split(":")[0])
            if not node:
                continue
            for t, v in r["values"]:
                fv = float(v)
                if fv == fv:
                    by_t.setdefault(float(t), {}).setdefault(node, {})[key] = round(fv, 3)
    return sorted(by_t.items())


def node_usage() -> dict:
    """{internal_ip: {"cpu": frac, "mem": frac}} from node-exporter; joined to nodes by kube_node_info."""
    usage = {}
    for expr, key in ((NODE_CPU, "cpu"), (NODE_MEM, "mem")):
        for r in instant(expr):
            ip = r["metric"].get("instance", "").split(":")[0]
            try:
                usage.setdefault(ip, {})[key] = round(float(r["value"][1]), 3)
            except (ValueError, KeyError):
                pass
    by_node = {}
    for r in instant(NODE_INFO):
        m = r["metric"]
        if m.get("internal_ip") in usage:
            by_node[m.get("node")] = usage[m["internal_ip"]]
    return by_node
