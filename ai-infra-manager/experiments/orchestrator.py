"""In-cluster load orchestrator (runs as a Kubernetes Job; standard library only).

Phase "capacity": for each replica count (REPLICAS, default 1,2,3,4) step Locust users up
until p95 > 300 ms twice in a row, 5xx errors, max users, or CAP_MAX_MINUTES.
Phase "overload": derive PEAK from the measured capacity, run Locust `mixed_overload`
plus the replica cycler (2-6, every 10-20 min) for OVERLOAD_MINUTES, then stop.
Phase "night": Locust `mixed_night2` (peaks from NODE_CAPACITY_RPS / USERS_PER_RPS, i.e. the
measured capacity) + cycler every 20-40 min for NIGHT_MINUTES; demo Events logged every
minute; partial results saved every SAVE_EVERY_MINUTES; Locust and cycler get STOP_AT.
Phase "trace" (Night 3): replay a real traffic trace (Locust LOAD_SHAPE=trace) for TRACE_MINUTES
against WEB_REPLICAS fixed web pods, cycler off; same ticks, Events, partial saves and STOP_AT.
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
NIGHT_MINUTES = float(os.getenv("NIGHT_MINUTES", "660"))
NIGHT_SEED = int(os.getenv("NIGHT_SEED", "11"))
STOP_GRACE_MINUTES = float(os.getenv("STOP_GRACE_MINUTES", "10"))   # Locust/cycler STOP_AT after the end
SAVE_EVERY_MINUTES = float(os.getenv("SAVE_EVERY_MINUTES", "30"))
TRACE_MINUTES = float(os.getenv("TRACE_MINUTES", "720"))          # Night 3: 12 compressed days x 60 min
TRACE_OFFSET_SECONDS = int(os.getenv("TRACE_OFFSET_SECONDS", "0"))  # start this far into the schedule (test runs)
WEB_REPLICAS = int(os.getenv("WEB_REPLICAS", "8"))                 # fixed for the trace run (no autoscaling)
CM_MAX_CHARS = 180_000          # per file in the ConfigMap (1 MiB total limit); S3 gets full files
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
    cm = {k: v if len(v) <= CM_MAX_CHARS else "[truncated: full file in S3]\n" + v[-CM_MAX_CHARS:]
          for k, v in files.items()}
    try:
        k8s("PATCH", path, {"data": cm})
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        k8s("POST", "/api/v1/namespaces/loadgen/configmaps", {
            "metadata": {"name": "capacity-results", "namespace": "loadgen"}, "data": cm},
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
    tick_loop("overload", OVERLOAD_MINUTES)
    log(event="overload_end")


EVENT_REASONS = {"Unhealthy", "Killing", "BackOff", "OOMKilling", "Evicted", "Failed"}
SEEN_EVENTS: dict[str, int] = {}


def log_new_events():
    """demo Events (probe failures, kills, back-offs, OOM, evictions) as they happen:
    k3s keeps Events only 1 h, so overload1's evidence was gone by the morning."""
    items = k8s("GET", "/api/v1/namespaces/demo/events?limit=500")["items"]
    for e in items:
        if e.get("reason") not in EVENT_REASONS:
            continue
        uid, count = e["metadata"]["uid"], e.get("count") or 1
        if SEEN_EVENTS.get(uid, 0) >= count:
            continue
        SEEN_EVENTS[uid] = count
        log(event="k8s_event", reason=e["reason"], object=e["involvedObject"].get("name"), count=count,
            last=e.get("lastTimestamp") or e.get("eventTime"), message=(e.get("message") or "")[:200])


def tick_loop(phase, minutes, save_every_minutes=None, extra=None, by_node=None):
    """Every 60 s: one Prometheus snapshot + new demo Events. Optionally save partial results."""
    end, next_save = time.time() + minutes * 60, time.time() + (save_every_minutes or 0) * 60
    while time.time() < end:
        try:
            row = {"time": now(), "phase": phase}
            row.update({k: prom(q) for k, q in Q.items() if k not in ("errors_5xx",)})
            for name, q in (by_node or {}).items():
                row[name] = prom_by(q, "node")
            log(event=f"{phase}_tick", **{k: (round(v, 4) if isinstance(v, float) else v)
                                          for k, v in row.items() if k != "time"})
        except Exception as e:
            log(event="sample_failed", error=f"{type(e).__name__}: {e}")
        try:
            log_new_events()
        except Exception as e:
            log(event="events_failed", error=f"{type(e).__name__}: {e}")
        if save_every_minutes and time.time() >= next_save:
            next_save += save_every_minutes * 60
            try:                                          # partial results survive a crash / lost node
                save_results({**(extra or {}), "orchestrator_log.jsonl": "\n".join(LOG_LINES) + "\n",
                              "locust.log": pod_logs("locust"), "cycler.log": pod_logs("replica-cycler")})
                log(event="partial_save")
            except Exception as e:
                log(event="partial_save_failed", error=f"{type(e).__name__}: {e}")
        time.sleep(max(0, min(60, end - time.time())))


def night():
    """Night run: Locust mixed_night2 (60% normal / 40% overload, peaks from the measured
    capacity) + cycler 2-6 replicas every 20-40 min, for NIGHT_MINUTES. Locust and the cycler
    get STOP_AT so they go idle by themselves even if this Job is lost."""
    cap, upr = float(os.environ["NODE_CAPACITY_RPS"]), float(os.environ["USERS_PER_RPS"])
    peak = min(MAX_PEAK_USERS, round(PEAK_FACTOR * cap * upr))
    base = max(5, round(0.15 * peak))
    normal_base, normal_peak = int(os.getenv("NORMAL_BASE_USERS", "15")), int(os.getenv("NORMAL_PEAK_USERS", "150"))
    stop_at = int(time.time() + NIGHT_MINUTES * 60 + STOP_GRACE_MINUTES * 60 + 300)   # +5 min for start-up
    log(event="night_plan", node_capacity_rps=cap, users_per_rps=upr, peak_users=peak, base_users=base,
        normal_base_users=normal_base, normal_peak_users=normal_peak, minutes=NIGHT_MINUTES,
        stop_at=stop_at, stop_at_utc=datetime.fromtimestamp(stop_at, timezone.utc).isoformat(), seed=NIGHT_SEED)
    scale("demo", "web", 3)
    wait_ready("demo", "web", 3)
    set_env("loadgen", "locust", "locust", {"LOAD_SHAPE": "mixed_night2", "PEAK_USERS": peak, "BASE_USERS": base,
                                             "NORMAL_BASE_USERS": normal_base, "NORMAL_PEAK_USERS": normal_peak,
                                             "NIGHT_MINUTES": NIGHT_MINUTES, "SPAWN_RATE": 10, "SEED": NIGHT_SEED,
                                             "STOP_AT": stop_at})
    set_env("loadgen", "replica-cycler", "cycler", {"MIN_WAIT_MINUTES": 20, "MAX_WAIT_MINUTES": 40,
                                                    "INITIAL_DELAY_SECONDS": 60, "STOP_AT": stop_at})
    k8s("PATCH", "/api/v1/namespaces/loadgen/configmaps/cycler-control", {"data": {"paused": "false"}})
    scale("loadgen", "locust", 1)
    scale("loadgen", "replica-cycler", 1)
    wait_ready("loadgen", "locust", 1)
    log(event="night_start", peak_users=peak, base_users=base)
    tick_loop("night", NIGHT_MINUTES, save_every_minutes=SAVE_EVERY_MINUTES)
    log(event="night_end")


def prom_by(query, label):
    """{label value: number} for a vector query (e.g. web pods per node)."""
    url = f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=10) as resp:
        return {r["metric"].get(label, "?"): float(r["value"][1]) for r in json.loads(resp.read())["data"]["result"]}


def trace():
    """Night 3: replay a real traffic trace (Locust LOAD_SHAPE=trace, users paced at 1 req/s, so
    users = offered req/s) against a FIXED number of web pods spread over the server and one web
    worker; no cycler, no autoscaling. Locust gets TRACE_START (absolute, survives a pod restart)
    and STOP_AT. The offered load is in Locust's "target" lines and in the trace file; the agents
    never see it."""
    start_delay = 90                                              # time for Locust to start
    trace_start = int(time.time() + start_delay - TRACE_OFFSET_SECONDS)
    stop_at = int(time.time() + start_delay + TRACE_MINUTES * 60 + STOP_GRACE_MINUTES * 60)
    log(event="trace_plan", minutes=TRACE_MINUTES, web_replicas=WEB_REPLICAS, offset_s=TRACE_OFFSET_SECONDS,
        trace_start=trace_start, trace_start_utc=datetime.fromtimestamp(trace_start, timezone.utc).isoformat(),
        stop_at=stop_at, stop_at_utc=datetime.fromtimestamp(stop_at, timezone.utc).isoformat())
    scale("loadgen", "replica-cycler", 0)                         # cycler off for this run
    scale("demo", "web", WEB_REPLICAS)
    wait_ready("demo", "web", WEB_REPLICAS, timeout=300)
    log(event="web_pods_by_node", **prom_by('count by (node) (kube_pod_info{namespace="demo",pod=~"web-.*"})', "node"))
    set_env("loadgen", "locust", "locust", {"LOAD_SHAPE": "trace", "WAIT_MODE": "throughput",
                                             "TRACE_FILE": "/mnt/locust/trace.json", "TRACE_START": trace_start,
                                             "SPAWN_RATE": 20, "RECONNECT_EVERY": 20, "STOP_AT": stop_at})
    scale("loadgen", "locust", 1)
    wait_ready("loadgen", "locust", 1)
    while time.time() < trace_start + TRACE_OFFSET_SECONDS:
        time.sleep(5)
    log(event="trace_start")
    tick_loop("trace", TRACE_MINUTES, save_every_minutes=SAVE_EVERY_MINUTES,
              by_node={"web_pods": 'count by (node) (kube_pod_info{namespace="demo",pod=~"web-.*"})'})
    log(event="trace_end")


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
    # Clear the fail-safe stop time, or the next collection would start with 0 users.
    for dep, container in (("locust", "locust"), ("replica-cycler", "cycler")):
        try:
            set_env("loadgen", dep, container, {"STOP_AT": 0})
        except Exception as e:
            log(event="safe_state_error", target=f"loadgen/{dep} STOP_AT", error=str(e))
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
        if "night" in PHASES:
            night()
        if "trace" in PHASES:
            trace()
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
