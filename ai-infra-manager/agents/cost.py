"""Cost agent: what the project costs per hour right now, and what could be removed.

Read-only. Prices come from the AWS Pricing API (cached in .cache/prices.json for
price_cache_hours); nothing is hardcoded.

    evaluate(obs, now) -> AgentReport    pure, used by tests
    collect() -> obs                     reads AWS (EC2, EBS, EIP, S3, Pricing), Kubernetes, Prometheus
    run() -> AgentReport

Rules (proposals only; core.actions decides nothing here, the decision agent chooses):
  over-provisioned  peak demand over the last idle_window_minutes needs >= 2 fewer pods than the
                    spec and p95 stayed below the warning level -> scale_pods down to the needed
                    count (never below cost_min_pods / the guardrail minimum)
  idle worker       a worker in the ASG, older than the window, with no web pods and CPU below
                    idle_node_cpu for the whole window, and no experiment pods (loadgen) on it
                    -> scale_nodes delta=-1 targeting that instance
  also reported     current $/hr (instances, public IPv4, EBS), workers in another AZ than the
                    server (regional transfer is charged per GB), unattached EBS volumes,
                    unassociated Elastic IPs, S3 audit bucket size
"""

import json
import math
from datetime import datetime, timezone

from core.config import ROOT, settings
from core.schemas import AgentReport

HOURS_PER_MONTH = 730
CACHE = ROOT / ".cache" / "prices.json"
PRICING_REGION_NAME = {"ap-south-1": "Asia Pacific (Mumbai)"}


def needed_pods(demand_rps: float | None) -> int | None:
    """Pods needed for this demand at target_utilisation of the measured per-pod capacity."""
    if demand_rps is None:
        return None
    per_pod = settings.per_pod_rps * settings.target_utilisation
    return max(settings.min_pods, math.ceil(demand_rps / per_pod))


# ===================== pure evaluation =====================

def hourly_cost(obs: dict) -> dict:
    p = obs["prices"]
    lines, total = [], 0.0
    for inst in obs["instances"]:
        if inst["state"] not in ("running", "pending"):
            continue
        price = p["ec2_hourly"].get(inst["type"])
        lines.append({"item": f"{inst['role']} {inst['id']} ({inst['type']})", "usd_per_hour": price})
        total += price or 0.0
    ipv4 = sum(1 for i in obs["instances"] if i["state"] in ("running", "pending") and i.get("public_ip"))
    ipv4 += sum(1 for a in obs["addresses"] if not a.get("associated"))     # idle EIPs are charged too
    if ipv4:
        lines.append({"item": f"{ipv4} public IPv4 address(es)", "usd_per_hour": ipv4 * p["public_ipv4_hourly"]})
        total += ipv4 * p["public_ipv4_hourly"]
    gb = sum(v["size_gb"] for v in obs["volumes"] if v["type"] == "gp3")
    if gb:
        ebs = gb * p["gp3_gb_month"] / HOURS_PER_MONTH
        lines.append({"item": f"{gb} GB gp3 EBS", "usd_per_hour": ebs})
        total += ebs
    return {"lines": [{**l, "usd_per_hour": None if l["usd_per_hour"] is None else round(l["usd_per_hour"], 5)}
                      for l in lines],
            "total_usd_per_hour": round(total, 5),
            "total_usd_per_month_if_constant": round(total * HOURS_PER_MONTH, 2),
            "missing_prices": sorted({i["type"] for i in obs["instances"]
                                      if i["state"] in ("running", "pending") and i["type"] not in p["ec2_hourly"]})}


def over_provisioned(obs: dict) -> dict | None:
    d = obs["demand"]
    spec, demand, p95 = d.get("replicas_spec"), d.get("request_rate_max_window"), d.get("p95_max_window")
    need = needed_pods(demand)
    if spec is None or need is None or p95 is None or not d.get("window_complete"):
        return None
    target = max(need, settings.cost_min_pods, settings.min_pods)
    if spec - target < 2 or p95 >= settings.th_p95_latency[0]:     # hysteresis: at least 2 pods spare
        return None
    per_pod = settings.per_pod_rps * settings.target_utilisation
    return {"action": "scale_pods", "params": {"replicas": target}, "confidence": 0.7,
            "reasons": [f"peak demand in the last {settings.idle_window_minutes} min was {demand:.1f} req/s; "
                        f"at {per_pod:.1f} req/s per pod ({settings.target_utilisation:.0%} of the measured "
                        f"{settings.per_pod_rps:g}) that needs {need} pod(s)",
                        f"{spec} pods are running; p95 stayed at or below {p95 * 1000:.0f} ms "
                        f"(warning {settings.th_p95_latency[0] * 1000:.0f} ms)",
                        f"scale down to {target} (never below {max(settings.cost_min_pods, settings.min_pods)})",
                        "pods share the existing nodes, so this saves no money by itself; it frees "
                        "capacity so an idle worker can be removed"],
            "kind": "over_provisioned"}


def idle_workers(obs: dict, now: datetime) -> list[dict]:
    out = []
    asg = obs["asg"]
    for node in obs["workers"]:
        why_not = []
        if node["name"] not in asg["instances"]:
            why_not.append("not an instance of the ASG")
        if node["age_seconds"] is None or node["age_seconds"] < settings.idle_window_minutes * 60:
            why_not.append("joined less than the window ago")
        exp = sorted(ns for ns in node["pod_namespaces"] if ns in settings.experiment_namespaces)
        if exp:
            why_not.append(f"runs experiment infrastructure ({', '.join(exp)})")
        if node.get("loadgen"):     # live 2026-11-17: with Locust at 0 it looked idle; actions.py refused it
            why_not.append(f"load-generator node ({settings.loadgen_node_label}=true), kept for the experiment")
        if node["web_pods_max_window"] is None or node["web_pods_max_window"] > 0:
            why_not.append("ran web pods in the window")
        if node["cpu_max_window"] is None or node["cpu_max_window"] >= settings.idle_node_cpu:
            why_not.append("CPU not idle (or no data)")
        if asg["desired"] - 1 < settings.min_nodes:
            why_not.append(f"guardrail min_nodes={settings.min_nodes}")
        entry = {"node": node["name"], "idle": not why_not, "not_idle_because": why_not}
        if not why_not:
            entry["proposal"] = {
                "action": "scale_nodes", "params": {"delta": -1, "instance_id": node["name"]},
                "confidence": 0.8, "kind": "idle_worker",
                "reasons": [f"worker {node['name']} ran no web pods for {settings.idle_window_minutes} min",
                            f"its CPU stayed below {node['cpu_max_window']:.0%} "
                            f"(idle threshold {settings.idle_node_cpu:.0%})",
                            "no experiment pods on it",
                            f"saves {node['usd_per_hour']} $/h (Pricing API)" if node.get("usd_per_hour")
                            else "price not available"]}
        out.append(entry)
    return out


def evaluate(obs: dict, now: datetime | None = None) -> AgentReport:
    now = now or datetime.now(timezone.utc)
    p = obs["prices"]
    cost = hourly_cost(obs)
    server_az = next((i["az"] for i in obs["instances"] if i["role"] == "server"), None)
    cross_zone = [{"instance": i["id"], "az": i["az"], "server_az": server_az,
                   "usd_per_gb_each_way": p.get("regional_transfer_gb"),
                   "note": "traffic between this worker and the server is charged per GB in both directions"}
                  for i in obs["instances"] if i["role"] == "worker" and i["state"] == "running"
                  and server_az and i["az"] != server_az]
    unattached = [v for v in obs["volumes"] if v["state"] == "available"]
    idle_eips = [a for a in obs["addresses"] if not a.get("associated")]

    proposals = []
    over = over_provisioned(obs)
    if over:
        proposals.append(over)
    workers = idle_workers(obs, now)
    proposals += [w["proposal"] for w in workers if w.get("proposal")]
    proposals.sort(key=lambda x: -x["confidence"])

    status = "warning" if (proposals or cross_zone or unattached or idle_eips) else "normal"
    findings = {
        "cost_now": cost,
        "prices": {k: v for k, v in p.items()},
        "demand": obs["demand"],
        "needed_pods": needed_pods(obs["demand"].get("request_rate_max_window")),
        "idle_workers": workers,
        "cross_zone_risk": cross_zone,
        "unattached_volumes": unattached,
        "unassociated_eips": idle_eips,
        "s3": obs.get("s3"),
        "proposals": proposals,
        "errors": obs.get("errors", {}),
    }
    top = proposals[0] if proposals else None
    return AgentReport(agent="cost", status=status, findings=findings,
                       proposed_action={"action": top["action"], "params": top["params"]} if top else None,
                       confidence=top["confidence"] if top else (0.5 if obs.get("errors") else 1.0))


# ===================== collection (read-only) =====================

def _price(items: list[str], usage_hint: str | None = None) -> float | None:
    prices = []
    for raw in items:
        item = json.loads(raw)
        if usage_hint and usage_hint not in item["product"]["attributes"].get("usagetype", ""):
            continue
        for term in item["terms"].get("OnDemand", {}).values():
            for dim in term["priceDimensions"].values():
                usd = float(dim["pricePerUnit"].get("USD", 0))
                if usd > 0:
                    prices.append(usd)
    return max(prices) if prices else None


def fetch_prices(instance_types: list[str]) -> dict:
    import boto3
    pricing = boto3.client("pricing", region_name="ap-south-1")
    region = settings.aws_region
    f = lambda field, value: {"Type": "TERM_MATCH", "Field": field, "Value": value}
    get = lambda service, *filters: pricing.get_products(ServiceCode=service, Filters=list(filters),
                                                         MaxResults=100)["PriceList"]
    ec2 = {}
    for t in sorted(set(instance_types)):
        ec2[t] = _price(get("AmazonEC2", f("regionCode", region), f("instanceType", t), f("operatingSystem", "Linux"),
                            f("tenancy", "Shared"), f("preInstalledSw", "NA"), f("capacitystatus", "Used")),
                        usage_hint="BoxUsage")
    location = PRICING_REGION_NAME.get(region, region)
    return {
        "ec2_hourly": ec2,
        "gp3_gb_month": _price(get("AmazonEC2", f("regionCode", region), f("volumeApiName", "gp3"),
                                   f("productFamily", "Storage"))),
        "public_ipv4_hourly": _price(get("AmazonVPC", f("regionCode", region), f("group", "VPCPublicIPv4Address"))),
        "regional_transfer_gb": _price(get("AWSDataTransfer", f("fromLocation", location), f("toLocation", location),
                                           f("transferType", "IntraRegion"))),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "source": "AWS Pricing API (on-demand, Linux, shared tenancy)",
    }


def get_prices(instance_types: list[str]) -> dict:
    """Cached prices; refetched when older than price_cache_hours or a type is missing."""
    try:
        cached = json.loads(CACHE.read_text())
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(cached["fetched_at"])).total_seconds() / 3600
        if age_h < settings.price_cache_hours and all(t in cached["ec2_hourly"] for t in instance_types):
            return cached
    except (OSError, ValueError, KeyError):
        pass
    prices = fetch_prices(list(instance_types) + ["m7i-flex.large", "c7i-flex.large"])
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps(prices, indent=2))
    return prices


WINDOW = f"[{settings.idle_window_minutes}m:30s]"
NODE_CPU = ('avg by (node) (label_replace(1 - rate(node_cpu_seconds_total{mode="idle"}[1m]), "ip", "$1", '
            '"instance", "([^:]+):.*") * on(ip) group_left(node) '
            'label_replace(kube_node_info, "ip", "$1", "internal_ip", "(.*)"))')


def collect() -> dict:
    import boto3
    from core.metrics import QUERIES, core_api, prom_value, prom_vector

    obs, errors = {}, {}
    ec2 = boto3.client("ec2", region_name=settings.aws_region)

    def tag(i, key):
        return next((t["Value"] for t in i.get("Tags", []) if t["Key"] == key), None)

    try:
        res = ec2.describe_instances(Filters=[{"Name": "tag:project", "Values": ["capstone"]},
                                              {"Name": "instance-state-name",
                                               "Values": ["pending", "running", "stopping", "stopped"]}])
        obs["instances"] = [{"id": i["InstanceId"], "type": i["InstanceType"], "state": i["State"]["Name"],
                             "az": i["Placement"]["AvailabilityZone"], "public_ip": i.get("PublicIpAddress"),
                             "role": "worker" if tag(i, "aws:autoscaling:groupName") == settings.asg_name else "server"}
                            for r in res["Reservations"] for i in r["Instances"]]
        vols = ec2.describe_volumes()["Volumes"]                       # all volumes: unattached ones cost too
        obs["volumes"] = [{"id": v["VolumeId"], "size_gb": v["Size"], "type": v["VolumeType"], "state": v["State"],
                           "attached_to": [a["InstanceId"] for a in v.get("Attachments", [])]} for v in vols]
        obs["addresses"] = [{"ip": a["PublicIp"], "associated": bool(a.get("AssociationId"))}
                            for a in ec2.describe_addresses()["Addresses"]]
    except Exception as e:
        errors["ec2"] = f"{type(e).__name__}: {e}"
        obs.setdefault("instances", []), obs.setdefault("volumes", []), obs.setdefault("addresses", [])

    try:
        obs["prices"] = get_prices([i["type"] for i in obs["instances"]])
    except Exception as e:
        errors["pricing"] = f"{type(e).__name__}: {e}"
        obs["prices"] = {"ec2_hourly": {}, "gp3_gb_month": 0.0, "public_ipv4_hourly": 0.0, "regional_transfer_gb": None}

    try:
        s3 = boto3.client("s3", region_name=settings.aws_region)
        size = count = 0
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.audit_bucket):
            for o in page.get("Contents", []):
                size, count = size + o["Size"], count + 1
        obs["s3"] = {"bucket": settings.audit_bucket, "objects": count, "bytes": size,
                     "mb": round(size / 1e6, 3)}
    except Exception as e:
        errors["s3"] = f"{type(e).__name__}: {e}"
        obs["s3"] = None

    try:
        group = boto3.client("autoscaling", region_name=settings.aws_region).describe_auto_scaling_groups(
            AutoScalingGroupNames=[settings.asg_name])["AutoScalingGroups"][0]
        obs["asg"] = {"desired": group["DesiredCapacity"], "instances": [i["InstanceId"] for i in group["Instances"]]}
    except Exception as e:
        errors["asg"] = f"{type(e).__name__}: {e}"
        obs["asg"] = {"desired": 0, "instances": []}

    rate = QUERIES["request_rate"]
    p95 = QUERIES["p95_latency"]
    try:
        n_points = prom_value(f"count_over_time(({rate}){WINDOW})")
        obs["demand"] = {
            "request_rate_now": prom_value(rate),
            "request_rate_max_window": prom_value(f"max_over_time(({rate}){WINDOW})"),
            "p95_max_window": prom_value(f"max_over_time(({p95}){WINDOW})"),
            "replicas_spec": prom_value(QUERIES["replicas_spec"]),
            "window_minutes": settings.idle_window_minutes,
            "window_complete": bool(n_points and n_points >= settings.idle_window_minutes * 2 - 1),
        }
        if obs["demand"]["replicas_spec"] is not None:
            obs["demand"]["replicas_spec"] = int(obs["demand"]["replicas_spec"])
        web_pods = {m["node"]: v for m, v in prom_vector(
            f'max_over_time(count by (node) (kube_pod_info{{namespace="{settings.k8s_namespace}",'
            f'pod=~"{settings.k8s_deployment}-.*"}}){WINDOW})')}
        cpu = {m["node"]: v for m, v in prom_vector(f"max_over_time(({NODE_CPU}){WINDOW})")}
        created = {m["node"]: v for m, v in prom_vector("kube_node_created")}
    except Exception as e:
        errors["prometheus"] = f"{type(e).__name__}: {e}"
        obs["demand"], web_pods, cpu, created = {}, {}, {}, {}

    obs["workers"] = []
    try:
        price = obs["prices"]["ec2_hourly"]
        types = {i["id"]: i["type"] for i in obs["instances"]}
        now = datetime.now(timezone.utc).timestamp()
        for n in core_api().list_node(label_selector="capstone/role=worker").items:
            name = n.metadata.name
            pods = core_api().list_pod_for_all_namespaces(field_selector=f"spec.nodeName={name}").items
            obs["workers"].append({
                "name": name,
                "age_seconds": now - created[name] if name in created else None,
                "pod_namespaces": sorted({p.metadata.namespace for p in pods
                                          if p.status.phase in ("Pending", "Running")}),
                "web_pods_max_window": web_pods.get(name, 0.0) if web_pods is not None else None,
                "cpu_max_window": cpu.get(name),
                "usd_per_hour": price.get(types.get(name)),
                "loadgen": (n.metadata.labels or {}).get(settings.loadgen_node_label) == "true",
            })
    except Exception as e:
        errors["kubernetes"] = f"{type(e).__name__}: {e}"
    obs["errors"] = errors
    return obs


def run(obs: dict | None = None) -> AgentReport:
    return evaluate(obs if obs is not None else collect())


if __name__ == "__main__":
    report = run()
    f = report.findings
    print(f"cost  {report.status}  proposed={report.proposed_action}")
    for line in f["cost_now"]["lines"]:
        print(f"    {line['usd_per_hour']!s:>9} $/h  {line['item']}")
    print(f"    total {f['cost_now']['total_usd_per_hour']} $/h "
          f"(~{f['cost_now']['total_usd_per_month_if_constant']} $/month if constant)")
    print(f"    demand {f['demand']}  needed_pods={f['needed_pods']}")
    for w in f["idle_workers"]:
        print(f"    worker {w['node']} idle={w['idle']} {w['not_idle_because']}")
    print(f"    cross_zone={f['cross_zone_risk']} unattached={f['unattached_volumes']} "
          f"idle_eips={f['unassociated_eips']} s3={f['s3']}")
    for p in f["proposals"]:
        print(f"    PROPOSE {p['action']} {p['params']}: {'; '.join(p['reasons'])}")
    if f["errors"]:
        print("    errors:", f["errors"])
