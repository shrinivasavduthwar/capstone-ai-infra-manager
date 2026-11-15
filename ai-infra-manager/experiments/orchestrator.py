"""In-cluster load orchestrator (runs as a Kubernetes Job; standard library only).

Phase "capacity": for each replica count (REPLICAS, default 1,2,3,4) step Locust users up
until p95 > 300 ms twice in a row, 5xx errors, max users, or CAP_MAX_MINUTES.
Phase "overload": derive PEAK from the measured capacity, run Locust `mixed_overload`
plus the replica cycler (2-6, every 10-20 min) for OVERLOAD_MINUTES, then stop.
Always ends (also on errors or SIGTERM) with Locust and the cycler at 0 and web at 3.

Results: JSON lines on stdout (pod log), ConfigMap loadgen/capacity-results, and S3 via
pre-signed PUT URLs in /etc/upload/urls.json (created by run_incluster.sh; no AWS keys
in the cluster). All numbers are measured.
"""

import csv
import io
import json
import math
import os
import signal
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://kubernetes.default.svc"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
CTX = ssl.create_default_context(cafile=f"{SA}/ca.crt")
PROM = os.getenv("PROM_URL", "http://mon-kube-prometheus-stack-prometheus.monitoring.svc:9090")
PHASES = os.getenv("PHASES", "capacity,overload").split(",")
REPLICAS = [int(r) for r in os.getenv("REPLICAS", "1,2,3,4").split(",")]
CAP_MAX_MINUTES = float(os.getenv("CAP_MAX_MINUTES", "11"))
STEP_SECONDS = int(os.getenv("STEP_SECONDS", "75"))
OVERLOAD_MINUTES = float(os.getenv("OVERLOAD_MINUTES", "150"))
PEAK_FACTOR = float(os.getenv("PEAK_FACTOR", "1.5"))     # overload peak = 1.5 x node capacity
MAX_PEAK_USERS = int(os.getenv("MAX_PEAK_USERS", "600"))
SLA = 0.30
SAMPLE_SECONDS = 15

WEB = 'namespace="demo",pod=~"web-.*"'
Q = {
    "request_rate": 'sum(rate(http_requests_total{namespace="demo"}[1m]))',
    "p95": 'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[1m])) by (le))',
    "web_cpu_cores": f'sum(rate(container_cpu_usage_seconds_total{{{WEB},container!=""}}[1m]))',
    "cpu_util": f'sum(rate(container_cpu_usage_seconds_total{{{WEB},container!=""}}[1m])) / '
                f'sum(kube_pod_container_resource_requests{{{WEB},resource="cpu"}})',
    "server_cpu_busy": 'avg(label_replace(1 - rate(node_cpu_seconds_total{mode="idle"}[1m]), "ip", "$1", '
                       '"instance", "([^:]+):.*") * on(ip) group_left label_replace(kube_node_info{node!~"i-.*"}, '
                       '"ip", "$1", "internal_ip", "(.*)"))',
    "errors_5xx": 'sum(rate(http_requests_total{namespace="demo",status="5xx"}[1m]))',
    "locust_cpu": 'sum(rate(container_cpu_usage_seconds_total{namespace="loadgen",pod=~"locust-.*",container!=""}[1m]))',
    "replicas_available": 'kube_deployment_status_replicas_available{namespace="demo",deployment="web"}',
    "targets_down": 'count(up == 0) or vector(0)',
}
LOG_LINES: list[str] = []


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log(**fields):
    fields = {"time": now(), **fields}
    line = json.dumps(fields)
    LOG_LINES.append(line)
    print(line, flush=True)


# ---------------- Kubernetes / Prometheus / S3 (urllib) ----------------

def k8s(method, path, body=None, ctype="application/merge-patch+json", raw=False):
    token = open(f"{SA}/token").read()
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), ctype
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, context=CTX, timeout=20) as resp:
        text = resp.read().decode()
    return text if raw else json.loads(text)


def scale(ns, dep, n):
    k8s("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{dep}/scale", {"spec": {"replicas": n}})


def set_env(ns, dep, container, env: dict):
    k8s("PATCH", f"/apis/apps/v1/namespaces/{ns}/deployments/{dep}",
        {"spec": {"template": {"spec": {"containers": [
            {"name": container, "env": [{"name": k, "value": str(v)} for k, v in env.items()]}]}}}},
        ctype="application/strategic-merge-patch+json")


def wait_ready(ns, dep, n, timeout=240):
    end = time.time() + timeout
    while time.time() < end:
        d = k8s("GET", f"/apis/apps/v1/namespaces/{ns}/deployments/{dep}")
        s = d.get("status", {})
        if (s.get("observedGeneration", 0) >= d["metadata"]["generation"] and s.get("updatedReplicas", 0) == n
                and s.get("availableReplicas", 0) == n and s.get("replicas", 0) == n):
            return True
        time.sleep(5)
    raise TimeoutError(f"{ns}/{dep} not ready with {n} replicas after {timeout} s")


def prom(query):
    url = f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=10) as resp:
        result = json.loads(resp.read())["data"]["result"]
    if not result:
        return None
    v = float(result[0]["value"][1])
    return None if math.isnan(v) or math.isinf(v) else v


def locust_users():
    pods = k8s("GET", "/api/v1/namespaces/loadgen/pods?labelSelector=app%3Dlocust")["items"]
    running = [p for p in pods if p["status"].get("phase") == "Running" and not p["metadata"].get("deletionTimestamp")]
    if not running:
        return None
    text = k8s("GET", f"/api/v1/namespaces/loadgen/pods/{running[0]['metadata']['name']}/log?tailLines=50", raw=True)
    steps = [json.loads(l) for l in text.splitlines() if '"step"' in l]
    return steps[-1]["users"] if steps else None


def save_results(files: dict):
    """ConfigMap (always) + S3 pre-signed PUT (if URLs were given)."""
    path = "/api/v1/namespaces/loadgen/configmaps/capacity-results"
    try:
        k8s("PATCH", path, {"data": files})
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        k8s("POST", "/api/v1/namespaces/loadgen/configmaps", {
            "metadata": {"name": "capacity-results", "namespace": "loadgen"}, "data": files},
            ctype="application/json")
    try:
        urls = json.load(open("/etc/upload/urls.json"))
    except FileNotFoundError:
        return
    for name, text in files.items():
        if name in urls:
            req = urllib.request.Request(urls[name], data=text.encode(), method="PUT",
                                         headers={"Content-Type": "text/plain"})
            try:
                urllib.request.urlopen(req, timeout=30).read()
            except Exception as e:
                log(event="s3_upload_failed", file=name, error=str(e))


def to_csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    out = io.StringIO()
    w = csv.DictWriter(out, list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


# ---------------- phases ----------------

def capacity_run(r, samples):
    start_users, step_users, max_users = 20 * r, 10 * r, 150 * r
    log(event="capacity_start", replicas=r, start_users=start_users, step_users=step_users, max_users=max_users)
    scale("loadgen", "locust", 0)
    scale("demo", "web", r)
    wait_ready("demo", "web", r)
    set_env("loadgen", "locust", "locust", {"LOAD_SHAPE": "step", "SPAWN_RATE": 10, "STEP_START": start_users,
                                             "STEP_USERS": step_users, "STEP_SECONDS": STEP_SECONDS,
                                             "MAX_USERS": max_users})
    scale("loadgen", "locust", 1)
    wait_ready("loadgen", "locust", 1)
    started, mine, over, reason = time.time(), [], 0, "time cap"
    time.sleep(45)
    while time.time() - started < CAP_MAX_MINUTES * 60:
        try:
            row = {"time": now(), "replicas": r, "users": locust_users()}
            row.update({k: prom(q) for k, q in Q.items()})
        except Exception as e:
            log(event="sample_failed", error=f"{type(e).__name__}: {e}")
            time.sleep(SAMPLE_SECONDS)
            continue
        mine.append(row)
        samples.append(row)
        log(event="sample", **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items() if k != "time"})
        over = over + 1 if (row["p95"] or 0) > SLA else 0
        if over >= 2:
            reason = "p95 > 300 ms twice in a row"
            break
        if (row["errors_5xx"] or 0) > 0.5:
            reason = "5xx errors"
            break
        if row["users"] == max_users and over == 0 and (row["p95"] or 0) < SLA and \
                time.time() - started > STEP_SECONDS * ((max_users - start_users) / step_users + 2):
            reason = "max users reached inside the SLA"
            break
        time.sleep(SAMPLE_SECONDS)
    scale("loadgen", "locust", 0)
    first_bad = next((i for i, s in enumerate(mine) if (s["p95"] or 0) > SLA), len(mine))
    ok = [s for s in mine[:first_bad] if s["p95"] is not None and s["request_rate"]]
    best = max(ok, key=lambda s: s["request_rate"]) if ok else None
    bad = mine[first_bad] if first_bad < len(mine) else None
    rnd = lambda v, n=3: None if v is None else round(v, n)
    result = {
        "replicas": r,
        "max_rps_within_sla": rnd(best and best["request_rate"], 2),
        "rps_per_pod": rnd(best and best["request_rate"] / r, 2),
        "users_at_max": best and best["users"],
        "p95_at_max": rnd(best and best["p95"]),
        "web_cpu_cores_at_max": rnd(best and best["web_cpu_cores"]),
        "cpu_util_vs_request_at_max": rnd(best and best["cpu_util"]),
        "server_cpu_busy_at_max": rnd(best and best["server_cpu_busy"]),
        "first_violation_rps": rnd(bad and bad["request_rate"], 2),
        "first_violation_p95": rnd(bad and bad["p95"]),
        "first_violation_users": bad and bad["users"],
        "server_cpu_busy_max": rnd(max((s["server_cpu_busy"] or 0) for s in mine) if mine else None),
        "node_saturated": bool(mine) and max((s["server_cpu_busy"] or 0) for s in mine) >= 0.90,
        "locust_cpu_max": rnd(max((s["locust_cpu"] or 0) for s in mine) if mine else None),
        "stop_reason": reason,
    }
    log(event="capacity_result", **result)
    time.sleep(60)                                        # cool down
    return result


def overload(results, samples):
    usable = [r for r in results if r["max_rps_within_sla"] and r["users_at_max"]]
    if not usable:
        raise RuntimeError("no capacity result to derive the overload peak from")
    top = max(usable, key=lambda r: r["max_rps_within_sla"])
    users_per_rps = top["users_at_max"] / top["max_rps_within_sla"]
    peak = min(MAX_PEAK_USERS, round(PEAK_FACTOR * top["max_rps_within_sla"] * users_per_rps))
    base = max(5, round(0.15 * peak))
    log(event="overload_plan", node_capacity_rps=top["max_rps_within_sla"], at_replicas=top["replicas"],
        users_per_rps=round(users_per_rps, 3), peak_users=peak, base_users=base, peak_factor=PEAK_FACTOR,
        minutes=OVERLOAD_MINUTES)
    scale("demo", "web", 3)
    wait_ready("demo", "web", 3)
    set_env("loadgen", "locust", "locust", {"LOAD_SHAPE": "mixed_overload", "PEAK_USERS": peak,
                                             "BASE_USERS": base, "SPAWN_RATE": 10, "SEED": 7})
    set_env("loadgen", "replica-cycler", "cycler", {"MIN_WAIT_MINUTES": 10, "MAX_WAIT_MINUTES": 20,
                                                    "INITIAL_DELAY_SECONDS": 60})
    k8s("PATCH", "/api/v1/namespaces/loadgen/configmaps/cycler-control", {"data": {"paused": "false"}})
    scale("loadgen", "locust", 1)
    scale("loadgen", "replica-cycler", 1)
    wait_ready("loadgen", "locust", 1)
    log(event="overload_start", peak_users=peak, base_users=base)
    end = time.time() + OVERLOAD_MINUTES * 60
    while time.time() < end:
        try:
            row = {"time": now(), "phase": "overload"}
            row.update({k: prom(q) for k, q in Q.items() if k not in ("errors_5xx",)})
            log(event="overload_tick", **{k: (round(v, 4) if isinstance(v, float) else v)
                                          for k, v in row.items() if k != "time"})
        except Exception as e:
            log(event="sample_failed", error=f"{type(e).__name__}: {e}")
        time.sleep(60)
    log(event="overload_end")


def pod_logs(label):
    """Full log of the running pod with app=<label> in loadgen ('' if none)."""
    try:
        pods = k8s("GET", f"/api/v1/namespaces/loadgen/pods?labelSelector=app%3D{label}")["items"]
        running = [p for p in pods if p["status"].get("phase") == "Running"]
        if running:
            return k8s("GET", f"/api/v1/namespaces/loadgen/pods/{running[0]['metadata']['name']}/log", raw=True)
    except Exception as e:
        log(event="log_fetch_failed", pod=label, error=str(e))
    return ""


def safe_state(reason):
    for ns, dep, n in (("loadgen", "locust", 0), ("loadgen", "replica-cycler", 0), ("demo", "web", 3)):
        try:
            scale(ns, dep, n)
        except Exception as e:
            log(event="safe_state_error", target=f"{ns}/{dep}", error=str(e))
    log(event="safe_state", reason=reason, locust=0, cycler=0, web=3)


def main():
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("SIGTERM")))
    log(event="orchestrator_start", phases=PHASES, replicas=REPLICAS, cap_max_minutes=CAP_MAX_MINUTES,
        overload_minutes=OVERLOAD_MINUTES)
    results, samples, status = [], [], "finished"
    try:
        if "capacity" in PHASES:
            for r in REPLICAS:
                results.append(capacity_run(r, samples))
                save_results({"capacity.csv": to_csv(results), "capacity_samples.csv": to_csv(samples),
                              "orchestrator_log.jsonl": "\n".join(LOG_LINES) + "\n"})
        if "overload" in PHASES:
            overload(results, samples)
    except BaseException as e:                           # includes SIGTERM / deadline
        status = f"stopped: {type(e).__name__}: {e}"
        log(event="error", error=status)
    finally:
        # Keep Locust's segment lines and the cycler's scale events: scaling them to 0 deletes the pods.
        locust_log, cycler_log = pod_logs("locust"), pod_logs("replica-cycler")
        safe_state(status)
        save_results({"capacity.csv": to_csv(results), "capacity_samples.csv": to_csv(samples),
                      "orchestrator_log.jsonl": "\n".join(LOG_LINES) + "\n",
                      "locust.log": locust_log, "cycler.log": cycler_log})
        log(event="orchestrator_end", status=status)
    sys.exit(0 if status == "finished" else 1)


if __name__ == "__main__":
    main()
