"""Read-only access to everything the agents observe.

Sources: Prometheus HTTP API, kubelet stats (via the Kubernetes API), CloudWatch, the
worker ASG. Nothing here changes infrastructure.

    get_current_metrics() -> dict     one snapshot, None for any value that is unavailable
    export_range(start, end, step)    Prometheus query_range -> CSV (training data)

Check:  python -m core.metrics                      current snapshot
        python -m core.metrics export --hours 1     last hour to data/*.csv
Needs Prometheus on settings.prometheus_url (run scripts/prom-forward.sh).
"""

import csv
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import requests
from kubernetes import client, config as k8s_config

from core.config import ROOT, settings

NS, DEP = settings.k8s_namespace, settings.k8s_deployment
WEB = f'namespace="{NS}",pod=~"{DEP}-.*"'
CPU_CORES = f'sum(rate(container_cpu_usage_seconds_total{{{WEB},container!=""}}[1m]))'

# One PromQL query per signal. Used for the snapshot and for export_range.
QUERIES = {
    "cpu_cores": CPU_CORES,
    "cpu_util": f'{CPU_CORES} / sum(kube_pod_container_resource_requests{{{WEB},resource="cpu"}})',
    "memory_bytes": f'sum(container_memory_working_set_bytes{{{WEB},container!=""}})',
    "request_rate": f'sum(rate(http_requests_total{{namespace="{NS}"}}[1m]))',
    "p95_latency": f'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{{namespace="{NS}"}}[1m])) by (le))',
    "net_rx_bytes": f'sum(rate(container_network_receive_bytes_total{{{WEB}}}[1m]))',
    "net_tx_bytes": f'sum(rate(container_network_transmit_bytes_total{{{WEB}}}[1m]))',
    "replicas": f'kube_deployment_status_replicas_available{{namespace="{NS}",deployment="{DEP}"}}',
    "replicas_spec": f'kube_deployment_spec_replicas{{namespace="{NS}",deployment="{DEP}"}}',
    "restarts": f'sum(kube_pod_container_status_restarts_total{{namespace="{NS}"}})',
    "node_disk_used_frac": 'max(1 - node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"}'
                           ' / node_filesystem_size_bytes{mountpoint="/",fstype!="rootfs"})',
    # CPU busy of the k3s SERVER node (runs the app). node-exporter only knows the IP
    # (instance "IP:9100") and the OS hostname (ip-... on every machine), so join on IP with
    # kube_node_info, whose Kubernetes node name is i-... for workers.
    "node_cpu_busy": 'avg(label_replace(1 - rate(node_cpu_seconds_total{mode="idle"}[1m]), '
                     '"ip", "$1", "instance", "([^:]+):.*") * on(ip) group_left '
                     'label_replace(kube_node_info{node!~"i-.*"}, "ip", "$1", "internal_ip", "(.*)"))',
}
LOGIN_FAILURES = f'sum by (source_ip) (rate(login_failures_total{{namespace="{NS}"}}[1m]))'


# ---------------- Prometheus ----------------

def _number(text) -> float | None:
    value = float(text)
    return None if math.isnan(value) or math.isinf(value) else value


def prom_vector(query: str) -> list[tuple[dict, float | None]]:
    resp = requests.get(f"{settings.prometheus_url}/api/v1/query", params={"query": query}, timeout=10)
    resp.raise_for_status()
    return [(r["metric"], _number(r["value"][1])) for r in resp.json()["data"]["result"]]


def prom_value(query: str) -> float | None:
    result = prom_vector(query)
    return result[0][1] if result else None


# ---------------- Kubernetes / AWS ----------------

_core_api = None


def core_api() -> client.CoreV1Api:
    global _core_api
    if _core_api is None:
        try:
            k8s_config.load_incluster_config()       # when running inside the cluster (Day 9)
        except k8s_config.ConfigException:
            k8s_config.load_kube_config()            # laptop: ~/.kube/config
        _core_api = client.CoreV1Api()
    return _core_api


def data_disk_bytes() -> dict[str, int]:
    """Bytes used in each web pod's /data volume (kubelet stats; cAdvisor has no data on k3s)."""
    usage = {}
    nodes = {p.spec.node_name for p in core_api().list_namespaced_pod(NS, label_selector=f"app={DEP}").items
             if p.spec.node_name}
    for node in nodes:
        summary = core_api().connect_get_node_proxy_with_path(node, "stats/summary", _preload_content=False)
        for pod in json.loads(summary.data)["pods"]:
            if pod["podRef"]["namespace"] != NS:
                continue
            for vol in pod.get("volume", []):
                if vol["name"] == "data":
                    usage[pod["podRef"]["name"]] = vol.get("usedBytes", 0)
    return usage


def worker_nodes() -> dict[str, int]:
    asg = boto3.client("autoscaling", region_name=settings.aws_region)
    group = asg.describe_auto_scaling_groups(AutoScalingGroupNames=[settings.asg_name])["AutoScalingGroups"][0]
    nodes = core_api().list_node(label_selector="capstone/role=worker").items
    ready = [n for n in nodes for c in n.status.conditions if c.type == "Ready" and c.status == "True"]
    loadgen = settings.loadgen_node_label
    return {
        "asg_desired": group["DesiredCapacity"],
        "asg_in_service": sum(1 for i in group["Instances"] if i["LifecycleState"] == "InService"),
        "k8s_ready": len(ready),
        # web cannot run on the load-generator worker (NoSchedule taint): not web capacity
        "k8s_ready_web": sum(1 for n in ready if (n.metadata.labels or {}).get(loadgen) != "true"),
    }


def ec2_server_cpu() -> float | None:
    """Latest CloudWatch CPUUtilization (%) of the k3s server (5-minute basic monitoring)."""
    ec2 = boto3.client("ec2", region_name=settings.aws_region)
    res = ec2.describe_instances(Filters=[{"Name": "tag:Name", "Values": [settings.server_name_tag]},
                                          {"Name": "instance-state-name", "Values": ["running"]}])
    instances = [i for r in res["Reservations"] for i in r["Instances"]]
    if not instances:
        return None
    cw = boto3.client("cloudwatch", region_name=settings.aws_region)
    end = datetime.now(timezone.utc)
    data = cw.get_metric_data(StartTime=end - timedelta(minutes=20), EndTime=end, MetricDataQueries=[{
        "Id": "cpu", "MetricStat": {"Stat": "Average", "Period": 300, "Metric": {
            "Namespace": "AWS/EC2", "MetricName": "CPUUtilization",
            "Dimensions": [{"Name": "InstanceId", "Value": instances[0]["InstanceId"]}]}}}])
    values = data["MetricDataResults"][0]["Values"]          # newest first
    return round(values[0], 2) if values else None


# ---------------- snapshot ----------------

def get_current_metrics() -> dict:
    """One snapshot. A failing source gives None values and an entry in 'errors'."""
    snap = {"ts": datetime.now(timezone.utc).isoformat(), "errors": {}}
    jobs = {name: (prom_value, query) for name, query in QUERIES.items()}
    jobs["login_failures_by_ip"] = (lambda q: {m.get("source_ip", "?"): v for m, v in prom_vector(q)},
                                    LOGIN_FAILURES)
    jobs["data_disk_bytes"] = (lambda _: data_disk_bytes(), None)
    jobs["worker_nodes"] = (lambda _: worker_nodes(), None)
    jobs["ec2_server_cpu"] = (lambda _: ec2_server_cpu(), None)
    # All sources in parallel; a failing one gives None and an error, the rest still work.
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {name: pool.submit(func, arg) for name, (func, arg) in jobs.items()}
        for name, future in futures.items():
            try:
                snap[name] = future.result()
            except Exception as e:
                snap[name] = None
                snap["errors"][name] = f"{type(e).__name__}: {e}"
    disk = snap.get("data_disk_bytes") or {}
    snap["data_disk_max_bytes"] = max(disk.values()) if disk else None
    return snap


# ---------------- range export ----------------

MAX_POINTS = 10_000          # Prometheus refuses more than 11,000 points per series


def _query_range(query: str, start: datetime, end: datetime, step: int) -> dict[int, float | None]:
    out, chunk = {}, timedelta(seconds=step * MAX_POINTS)
    t = start
    while t < end:
        t_end = min(t + chunk, end)
        resp = requests.get(f"{settings.prometheus_url}/api/v1/query_range", timeout=60,
                            params={"query": query, "start": t.timestamp(), "end": t_end.timestamp(), "step": step})
        resp.raise_for_status()
        for series in resp.json()["data"]["result"][:1]:      # every query returns one series
            for ts, value in series["values"]:
                out[int(ts)] = _number(value)
        t = t_end
    return out


def export_range(start: datetime, end: datetime, step: int = 15, path: Path | None = None,
                 exclude: list[tuple[datetime, datetime]] | None = None) -> Path:
    """Write one row per `step` seconds with every QUERIES column. Empty cell = no data.
    Rows inside any `exclude` window (start, end inclusive) are left out (e.g. paused periods)."""
    columns = {name: _query_range(q, start, end, step) for name, q in QUERIES.items()}
    windows = [(a.timestamp(), b.timestamp()) for a, b in exclude or []]
    stamps = sorted(ts for ts in set().union(*columns.values())
                    if not any(a <= ts <= b for a, b in windows))
    path = path or ROOT / "data" / f"metrics_{start:%Y%m%dT%H%M}_{end:%Y%m%dT%H%M}_{step}s.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["timestamp", "time_utc", *columns])
        for ts in stamps:
            row = [columns[name].get(ts) for name in columns]
            writer.writerow([ts, datetime.fromtimestamp(ts, timezone.utc).isoformat(),
                             *["" if v is None else round(v, 6) for v in row]])
    return path


if __name__ == "__main__":
    if sys.argv[1:2] == ["export"]:
        # export [--hours H | --start ISO --end ISO] [--exclude ISO/ISO ...] [--out PATH]
        args = sys.argv[2:]
        opt = lambda name: args[args.index(name) + 1] if name in args else None
        when = lambda text: datetime.fromisoformat(text.replace("Z", "+00:00"))
        end = when(opt("--end")) if opt("--end") else datetime.now(timezone.utc).replace(second=0, microsecond=0)
        start = when(opt("--start")) if opt("--start") else end - timedelta(hours=float(opt("--hours") or 1))
        exclude = [tuple(map(when, args[i + 1].split("/"))) for i, a in enumerate(args) if a == "--exclude"]
        out = export_range(start, end, path=Path(opt("--out")) if opt("--out") else None, exclude=exclude)
        print(f"wrote {out}  ({start.isoformat()} -> {end.isoformat()}, excluded {len(exclude)} window(s))")
    else:
        print(json.dumps(get_current_metrics(), indent=2, default=str))
