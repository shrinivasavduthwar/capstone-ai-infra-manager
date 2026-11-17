"""Day 4 scenario a: per-node p95, request share and CPU over a window (read-only Prometheus).

    python -m experiments.day4_peak_query 2026-11-17T16:06:30Z 2026-11-17T16:09:00Z
"""
import sys
from datetime import datetime

import requests

from core.config import settings

PROM = settings.prometheus_url
NODE_OF_POD = 'max by (pod, node) (kube_pod_info{namespace="demo",pod=~"web-.*"})'
Q = {
    "req/s by node": f'sum by (node) (sum by (pod) (rate(http_requests_total{{namespace="demo"}}[1m])) * on (pod) group_left(node) {NODE_OF_POD})',
    "p95 by node (s)": f'histogram_quantile(0.95, sum by (node, le) (sum by (pod, le) (rate(http_request_duration_seconds_bucket{{namespace="demo"}}[1m])) * on (pod) group_left(node) {NODE_OF_POD}))',
    "web CPU cores by node": f'sum by (node) (sum by (pod) (rate(container_cpu_usage_seconds_total{{namespace="demo",pod=~"web-.*",container!=""}}[1m])) * on (pod) group_left(node) {NODE_OF_POD})',
    "web pods by node": f'count by (node) ({NODE_OF_POD})',
    "node CPU busy (fraction)": 'avg by (instance) (1 - rate(node_cpu_seconds_total{mode="idle"}[1m]))',
    "CPU throttled share by node": f'sum by (node) (sum by (pod) (rate(container_cpu_cfs_throttled_periods_total{{namespace="demo",pod=~"web-.*",container!=""}}[1m])) * on (pod) group_left(node) {NODE_OF_POD}) / sum by (node) (sum by (pod) (rate(container_cpu_cfs_periods_total{{namespace="demo",pod=~"web-.*",container!=""}}[1m])) * on (pod) group_left(node) {NODE_OF_POD})',
}


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def main(start, end, step="30"):
    for name, q in Q.items():
        r = requests.get(f"{PROM}/api/v1/query_range", params={"query": q, "start": ts(start), "end": ts(end),
                                                                "step": step}, timeout=30).json()
        print(f"\n## {name}")
        for s in r["data"]["result"]:
            label = s["metric"].get("node") or s["metric"].get("instance")
            vals = [float(v) for _, v in s["values"] if v not in ("NaN", "+Inf")]
            if vals:
                print(f"  {label:28s} mean {sum(vals) / len(vals):8.3f}  min {min(vals):8.3f}  max {max(vals):8.3f}  (n={len(vals)})")


if __name__ == "__main__":
    main(*sys.argv[1:4])
