"""Plan (b): targeted data for twin v3 (synthetic load shapes only; never a trace day, never Nov 14-21).

    python -m experiments.planb plan [--test]         print the schedule summary; --json <file> writes Locust's plan
    python -m experiments.planb run                   in-cluster driver (Kubernetes Job, ai-manager image; env below)
    python -m experiments.planb report <dir>          data-quality report from the collected files (laptop)

Campaigns (one deterministic schedule; Locust follows it from TRACE_START, WAIT_MODE=throughput: users = req/s):
  ramp   web fixed at 2 / 3 / 4 pods on the server; 20 req/s -> 1.4 x measured capacity of that pod count in
         slow 600 s / medium 300 s / fast 120 s / spike 15 s; hold 180 s; down 120 s; 120 s settle at 20 req/s
         before each run. 4 speeds x 3 pod counts x 2 repeats, order shuffled per repeat (seeded).
  node   web 4 pods on the server, 60 -> 294 req/s (1.3 x 226) in 600 s, hold 480 s, down 180 s; a web worker is
         requested (core.actions scale_nodes +1, audited) 120 s before / at the moment the ramp crosses the
         server's capacity; when the node is Ready, web 4 -> 8 (as the agent would). Ready times of the node and
         of every pod, per-node traffic and p95 every 15 s. The worker is removed (audited, --teardown) after the
         run, web back to 4. 2 timings x 2 repeats.
  fault  web 4 pods on the server; kill-pod, broken-deploy, memory-leak, fill-disk, brute-force at 60 and 150
         req/s (each fault twice, once per load level; order shuffled per level): 120 s settle, inject, 300 s
         observe, restore (v1.1), 180 s recovery. Exact UTC labels in the events (-> fault_log.csv at finish).
The in-cluster agent loop stays in RECOMMEND mode: it records, it never acts. Workers only through core.actions.
Every phase boundary, setting and action is an event (planb_events.jsonl); samples every 15 s (planb_samples.csv);
both saved every 30 min to S3 (audit bucket, experiments/planb/<run>/) and a ConfigMap summary; also at the end.
Safe state on finish, error, SIGTERM or deadline: Locust 0, cycler 0, web v1.1 x3 on the server, the web worker
(if any) removed through core.actions --teardown. The load-generator worker stays (the finish script removes it).
"""
import csv
import io
import json
import os
import random
import signal
import sys
import threading
import time
from datetime import datetime, timezone

CAP = {2: 105.9, 3: 157.3, 4: 225.8}          # measured req/s within the SLA per pod count (overload1, CLAUDE.md)
STEP = 15
LOW = 20.0
SPEEDS = {"slow": 600, "medium": 300, "fast": 120, "spike": 15}
FAULTS = ["kill-pod", "broken-deploy", "memory-leak", "fill-disk", "brute-force"]
NODE_PEAK = round(1.3 * CAP[4])


def schedule(test: bool = False) -> list[dict]:
    """Segments with offsets (s from TRACE_START). Each: kind, start, end, settings, and the load as
    [(t, rps), ...] breakpoints (linear in between). Deterministic (seeds fixed)."""
    segs, t = [], 0

    def add(kind, pts, **settings):
        nonlocal t
        dur = pts[-1][0]
        segs.append({"kind": kind, "start": t, "end": t + dur, "points": [(t + a, r) for a, r in pts], **settings})
        t += dur

    add("warmup", [(0, LOW), (120, LOW)], web=4)
    up, hold, down = (240, 180, 60) if test else (600, 480, 180)           # node run
    settle, observe, recover = (60, 120, 60) if test else (120, 300, 180)  # fault run
    if test:
        ramps = [(1, 4, "spike")]
        nodes = [(1, "at_capacity")]
        faults = [(1, 60, "kill-pod")]
    else:
        ramps = []
        for rep in (1, 2):
            combos = [(n, s) for n in (2, 3, 4) for s in SPEEDS]
            random.Random(100 + rep).shuffle(combos)
            ramps += [(rep, n, s) for n, s in combos]
        nodes = [(rep, timing) for rep in (1, 2) for timing in ("before_capacity_120s", "at_capacity")]
        faults = []
        for rep, load in ((1, 60), (2, 150)):
            order = FAULTS[:]
            random.Random(200 + rep).shuffle(order)
            faults += [(rep, load, f) for f in order]
    for rep, n, speed in ramps:
        peak = round(1.4 * CAP[n])
        r = SPEEDS[speed]
        add("ramp", [(0, LOW), (120, LOW), (120 + r, peak), (120 + r + 180, peak), (120 + r + 300, LOW)],
            web=n, speed=speed, ramp_s=r, peak_rps=peak, repeat=rep, ramp_start_offset=120)
    for rep, timing in nodes:
        lo, pre = 60.0, (60 if test else 120)
        cross = pre + up * (CAP[4] - lo) / (NODE_PEAK - lo)          # when the ramp crosses the server capacity
        req = cross - (120 if timing == "before_capacity_120s" else 0)
        add("node", [(0, lo), (pre, lo), (pre + up, NODE_PEAK), (pre + up + hold, NODE_PEAK),
                     (pre + up + hold + down, lo), (pre + up + hold + down + (60 if test else 240), lo)],
            web=4, web_after=8, timing=timing, request_offset=round(req), capacity_cross_offset=round(cross),
            peak_rps=NODE_PEAK, repeat=rep, remove_offset=pre + up + hold + down, ramp_s=up, hold_s=hold)
    for rep, load, fault in faults:
        add("fault", [(0, load), (settle + observe + recover, load)], web=4, fault=fault, load_rps=load, repeat=rep,
            inject_offset=settle, restore_offset=settle + observe)
    add("cooldown", [(0, LOW), (120, LOW)], web=3)
    return segs


def plan_json(segs: list[dict]) -> dict:
    end = segs[-1]["end"]
    pts = [p for s in segs for p in s["points"]]
    rps = []
    for k in range(end // STEP + 2):
        x = k * STEP
        a = max((p for p in pts if p[0] <= x), key=lambda p: p[0])
        b = min((p for p in pts if p[0] >= x), key=lambda p: p[0], default=a)
        v = a[1] if b[0] == a[0] else a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0])
        rps.append(round(v, 2))
    return {"source": "synthetic plan b (experiments/planb.py)", "licence": "n/a", "days": [], "day_minutes": 60,
            "step_s": STEP, "flash": None, "flash_rps": [0] * len(rps), "target_rps": rps, "seconds": end}


# =========================== in-cluster driver ===========================

EVENTS: list[dict] = []
SAMPLES: list[dict] = []
LOCK = threading.Lock()
RUN = os.getenv("RUN", "planb")
STOP = threading.Event()


def utc(t=None):
    return datetime.fromtimestamp(t if t is not None else time.time(), timezone.utc).isoformat()


def ev(**kw):
    e = {"time": utc(), **kw}
    with LOCK:
        EVENTS.append(e)
    print(json.dumps(e, default=str), flush=True)


def k8s():
    from kubernetes import client, config
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    return client


def web_patch(replicas=None, image=None):
    c = k8s()
    apps = c.AppsV1Api()
    if image is not None:
        apps.patch_namespaced_deployment("web", "demo", {"spec": {"template": {"spec": {"containers": [
            {"name": "web", "image": image}]}}}})
    if replicas is not None:
        apps.patch_namespaced_deployment_scale("web", "demo", {"spec": {"replicas": replicas}})


def web_ok(image="shrinivas02/web:v1.1"):
    d = k8s().AppsV1Api().read_namespaced_deployment("web", "demo")
    s = d.status
    return (d.spec.template.spec.containers[0].image == image and (s.available_replicas or 0) == d.spec.replicas
            and (s.updated_replicas or 0) == d.spec.replicas and (s.observed_generation or 0) >= d.metadata.generation)


def wait_until(fn, timeout, every=5):
    end = time.time() + timeout
    while time.time() < end and not STOP.is_set():
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(every)
    return False


PROM = os.getenv("PROM_URL", "http://mon-kube-prometheus-stack-prometheus.monitoring:9090")
JOIN = 'on(namespace,pod) group_left(node) kube_pod_info{namespace="demo",pod=~"web-.*"}'
Q = {
    "rps": 'sum(rate(http_requests_total{namespace="demo"}[1m]))',
    "rps_30s": 'sum(rate(http_requests_total{namespace="demo"}[30s]))',
    "requests_total": 'sum(http_requests_total{namespace="demo"})',
    "p95": 'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[1m])) by (le))',
    "p95_30s": 'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[30s])) by (le))',
    "p50": 'histogram_quantile(0.50, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[1m])) by (le))',
    "errors_5xx": 'sum(rate(http_requests_total{namespace="demo",status="5xx"}[1m]))',
    "web_cpu": 'sum(rate(container_cpu_usage_seconds_total{namespace="demo",pod=~"web-.*",container!=""}[1m]))',
    "replicas_available": 'kube_deployment_status_replicas_available{namespace="demo",deployment="web"}',
    "replicas_spec": 'kube_deployment_spec_replicas{namespace="demo",deployment="web"}',
    "restarts": 'sum(kube_pod_container_status_restarts_total{namespace="demo"})',
    "login_failures": 'sum(rate(login_failures_total{namespace="demo"}[1m]))',
}
QBY = {
    "rps_by_node": f'sum by (node) (rate(http_requests_total{{namespace="demo"}}[1m]) * {JOIN})',
    "ready_by_node": f'sum by (node) (kube_pod_status_ready{{namespace="demo",condition="true"}} * {JOIN})',
    "p95_by_node": f'histogram_quantile(0.95, sum by (le, node) (rate(http_request_duration_seconds_bucket{{namespace="demo"}}[1m]) * {JOIN}))',
    "node_cpu_busy": '1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[1m]))',
}


def prom(q):
    import requests
    r = requests.get(f"{PROM}/api/v1/query", params={"query": q}, timeout=8).json()["data"]["result"]
    return r


def sample(seg, offered):
    row = {"time": utc(), "segment": seg["id"], "kind": seg["kind"], "offered_rps_plan": offered}
    for k, q in Q.items():
        try:
            r = prom(q)
            row[k] = round(float(r[0]["value"][1]), 5) if r else None
        except Exception:
            row[k] = None
    for k, q in QBY.items():
        try:
            row[k] = json.dumps({(m["metric"].get("node") or m["metric"].get("instance", "?")): round(float(m["value"][1]), 4)
                                 for m in prom(q)})
        except Exception:
            row[k] = None
    with LOCK:
        SAMPLES.append(row)


def save(final=False):
    import boto3
    from core.config import settings
    with LOCK:
        ev_text = "\n".join(json.dumps(e, default=str) for e in EVENTS) + "\n"
        buf = io.StringIO()
        if SAMPLES:
            keys = list(SAMPLES[0].keys())
            w = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            w.writerows(SAMPLES)
        n_ev, n_s = len(EVENTS), len(SAMPLES)
    s3 = boto3.client("s3", region_name=settings.aws_region)
    base = f"{os.getenv("SAVE_PREFIX", "experiments/planb")}/{RUN}/"
    s3.put_object(Bucket=settings.audit_bucket, Key=base + "planb_events.jsonl", Body=ev_text.encode())
    s3.put_object(Bucket=settings.audit_bucket, Key=base + "planb_samples.csv", Body=buf.getvalue().encode())
    c = k8s()
    body = {"metadata": {"name": "planb-status"}, "data": {
        "summary.json": json.dumps({"run": RUN, "saved": utc(), "final": final, "events": n_ev, "samples": n_s,
                                    "last_events": [e.get("event") for e in EVENTS[-8:]]})}}
    v1 = c.CoreV1Api()
    try:
        v1.replace_namespaced_config_map("planb-status", "ai-manager", body)
    except c.ApiException as e:
        if e.status != 404:
            raise
        v1.create_namespaced_config_map("ai-manager", body)
    print(json.dumps({"event": "saved", "events": n_ev, "samples": n_s, "final": final}), flush=True)


def act(name, params, by="experiment"):
    from core import actions
    r = actions.execute(name, params, requested_by=by, mode="autonomous")
    ev(event="action", action=name, params=params, requested_by=by, status=r.status, action_id=r.action_id,
       message=(r.message or "")[:200])
    return r


def web_worker_ids():
    from core.actions import get_state
    st = get_state()
    return [i for i in st["asg_instances"] if i not in st.get("loadgen_nodes", [])], st


def node_add(seg, t0):
    """At request_offset: worker +1 (audited); then node Ready, web 4 -> 8, each new pod's Ready time."""
    before, _ = web_worker_ids()
    wait_abs(t0 + seg["request_offset"])
    ev(event="node_request", segment=seg["id"], timing=seg["timing"])
    r = act("scale_nodes", {"delta": 1})
    if r.status != "success":
        return None
    c = k8s()
    v1 = c.CoreV1Api()
    iid = None

    def new_instance():
        nonlocal iid
        ids, _ = web_worker_ids()
        new = [i for i in ids if i not in before]
        iid = new[0] if new else None
        return iid is not None
    wait_until(new_instance, 300)
    ev(event="node_instance", segment=seg["id"], instance_id=iid)

    def ready():
        n = v1.read_node(iid)
        return any(cnd.type == "Ready" and cnd.status == "True" for cnd in n.status.conditions or [])
    ok = iid is not None and wait_until(ready, 600, every=3)
    ev(event="node_ready" if ok else "node_not_ready", segment=seg["id"], instance_id=iid)
    if not ok:
        return iid
    web_patch(replicas=seg["web_after"])
    ev(event="web_scaled", segment=seg["id"], replicas=seg["web_after"])
    seen = {}

    def pods_ready():
        for p in v1.list_namespaced_pod("demo", label_selector="app=web").items:
            if p.spec.node_name == iid and p.metadata.name not in seen:
                rc = next((cnd for cnd in p.status.conditions or [] if cnd.type == "Ready" and cnd.status == "True"), None)
                if rc:
                    seen[p.metadata.name] = rc.last_transition_time.isoformat()
                    ev(event="pod_ready", segment=seg["id"], pod=p.metadata.name, node=iid,
                       created=p.metadata.creation_timestamp.isoformat(), ready=seen[p.metadata.name])
        return len(seen) >= seg["web_after"] - seg["web"]
    wait_until(pods_ready, 300, every=3)
    return iid


def web_settled(timeout: float) -> bool:
    """web at its spec: every pod available, none terminating (a drain then never meets a pod deleted mid-eviction)."""
    def ok():
        c = k8s()
        d = c.AppsV1Api().read_namespaced_deployment("web", "demo")
        pods = c.CoreV1Api().list_namespaced_pod("demo", label_selector="app=web").items
        return ((d.status.available_replicas or 0) == d.spec.replicas == len(pods)
                and not any(p.metadata.deletion_timestamp for p in pods))
    t0 = time.time()
    r = wait_until(ok, max(5, timeout), every=3)
    ev(event="web_settled", ok=r, waited_s=round(time.time() - t0, 1))
    return r


def remove_worker(iid, seg_id, tries: int = 3, settle=None, emit=None, pause=None) -> bool:
    """Audited removal (core.actions, teardown) with up to `tries` attempts; web is let settle between attempts (the
    val1 boundary and the final run's safe state both met a drain 404: a web pod deleted mid-eviction). An instance
    no longer in the ASG counts as removed (never a second decrement). `worker_removed` is logged ONLY after a
    successful removal; a failed attempt is `worker_remove_retry`, the last one `worker_remove_failed`.
    settle / emit / pause: the pilot driver passes its own (web_settled, ev, STOP.wait)."""
    settle = settle or web_settled
    emit = emit or ev
    pause = pause or (lambda s: STOP.wait(s))
    if not iid:
        emit(event="worker_remove_skipped", segment=seg_id, reason="no instance id")
        return True
    for k in range(1, tries + 1):
        ids, st = web_worker_ids()
        if iid not in st.get("asg_instances", ids):
            emit(event="worker_removed", segment=seg_id, instance_id=iid, attempt=k, note="not in the ASG any more")
            return True
        r = act("scale_nodes", {"delta": -1, "instance_id": iid}, by="teardown")
        if r.status == "success":
            emit(event="worker_removed", segment=seg_id, instance_id=iid, attempt=k, action_id=r.action_id)
            return True
        emit(event="worker_remove_retry", segment=seg_id, instance_id=iid, attempt=k, status=r.status,
             message=(r.message or "")[:160])
        if k < tries:
            settle(60)
            pause(10)
    emit(event="worker_remove_failed", segment=seg_id, instance_id=iid, tries=tries)
    return False


def fault(seg, t0):
    import requests
    v1 = k8s().CoreV1Api()
    wait_abs(t0 + seg["inject_offset"])
    f = seg["fault"]
    ev(event="fault_start", segment=seg["id"], fault=f, load_rps=seg["load_rps"], repeat=seg["repeat"])
    try:
        if f == "kill-pod":
            pods = [p for p in v1.list_namespaced_pod("demo", label_selector="app=web").items if p.status.phase == "Running"]
            victim = random.Random(seg["id"]).choice(pods).metadata.name
            v1.delete_namespaced_pod(victim, "demo")
            ev(event="fault_detail", segment=seg["id"], pod=victim)
        elif f == "broken-deploy":
            web_patch(image="shrinivas02/web:v2-broken")
        elif f == "memory-leak":
            web_patch(image="shrinivas02/web:v1-leaky")
            wait_until(lambda: web_ok("shrinivas02/web:v1-leaky"), 180)
            ev(event="fault_detail", segment=seg["id"], detail="v1-leaky rolled out, leak calls start")
            codes = []
            for _ in range(60):
                try:
                    codes.append(requests.get("http://web.demo.svc/leak", params={"mb": 20}, timeout=5).status_code)
                except Exception as e:
                    codes.append(type(e).__name__)
                time.sleep(1)
            ev(event="fault_detail", segment=seg["id"], leak_calls=len(codes), ok=sum(1 for c in codes if c == 200))
        elif f == "fill-disk":
            from kubernetes.stream import stream
            pods = [p for p in v1.list_namespaced_pod("demo", label_selector="app=web").items if p.status.phase == "Running"]
            victim = random.Random(seg["id"]).choice(pods).metadata.name
            out = stream(v1.connect_get_namespaced_pod_exec, victim, "demo", container="web",
                         command=["sh", "-c", "dd if=/dev/zero of=/data/fill bs=1M count=250 2>&1 | tail -n 1"],
                         stderr=True, stdin=False, stdout=True, tty=False, _request_timeout=120)
            ev(event="fault_detail", segment=seg["id"], pod=victim, dd=str(out)[-120:])
        elif f == "brute-force":
            from concurrent.futures import ThreadPoolExecutor

            def one(i):
                try:
                    return requests.post("http://web.demo.svc/login", json={"username": "alice", "password": f"guess{i}"},
                                         headers={"X-Forwarded-For": "198.51.100.77"}, timeout=5).status_code
                except Exception as e:
                    return type(e).__name__
            with ThreadPoolExecutor(10) as pool:
                codes = list(pool.map(one, range(300)))
            ev(event="fault_detail", segment=seg["id"], logins=len(codes), status_401=codes.count(401))
    except Exception as e:
        ev(event="fault_error", segment=seg["id"], error=f"{type(e).__name__}: {e}"[:300])
    ev(event="fault_injected", segment=seg["id"], fault=f)
    wait_abs(t0 + seg["restore_offset"])
    ev(event="fault_restore", segment=seg["id"], fault=f)
    web_patch(image="shrinivas02/web:v1.1", replicas=seg["web"])
    for p in v1.list_namespaced_pod("demo", label_selector="app=web").items:      # evicted / completed leftovers
        if p.status.phase in ("Succeeded", "Failed"):
            v1.delete_namespaced_pod(p.metadata.name, "demo")
    ok = wait_until(web_ok, 300)
    ev(event="fault_end", segment=seg["id"], fault=f, healthy=ok)


T_START = float(os.getenv("TRACE_START", "0"))


def wait_abs(t):
    while not STOP.is_set() and time.time() < t:
        time.sleep(min(1.0, t - time.time()))


def safe_state(reason):
    ev(event="safe_state_begin", reason=reason)
    try:                                   # Locust's log (offered-load ground truth) before its pod goes away
        import boto3
        from core.config import settings
        v1 = k8s().CoreV1Api()
        pods = [p for p in v1.list_namespaced_pod("loadgen", label_selector="app=locust").items if p.status.phase == "Running"]
        if pods:
            text = v1.read_namespaced_pod_log(pods[0].metadata.name, "loadgen")
            boto3.client("s3", region_name=settings.aws_region).put_object(
                Bucket=settings.audit_bucket, Key=f"experiments/planb/{RUN}/locust.log", Body=text.encode())
            ev(event="locust_log_saved", lines=text.count("\n"))
    except Exception as e:
        ev(event="safe_state_error", step="locust_log", error=f"{type(e).__name__}: {e}"[:200])
    try:
        c = k8s()
        apps = c.AppsV1Api()
        for dep in ("locust", "replica-cycler"):
            try:
                apps.patch_namespaced_deployment_scale(dep, "loadgen", {"spec": {"replicas": 0}})
            except Exception as e:
                ev(event="safe_state_error", step=dep, error=str(e)[:200])
        web_patch(image="shrinivas02/web:v1.1", replicas=3)
        ids, _ = web_worker_ids()
        if ids:
            web_settled(60)                # final run 15:26:26Z: drain 404 on a pod of the 10 -> 3 scale-down
        for iid in ids:
            remove_worker(iid, "safe_state")
    except Exception as e:
        ev(event="safe_state_error", error=f"{type(e).__name__}: {e}"[:300])
    ev(event="safe_state_end", reason=reason)


def run():
    test = os.getenv("TEST", "0") == "1"
    segs = schedule(test)
    for i, s in enumerate(segs):
        s["id"] = i
    end = T_START + segs[-1]["end"]
    ev(event="driver_start", run=RUN, test=test, trace_start=utc(T_START), planned_end=utc(end),
       segments=len(segs), plan_seconds=segs[-1]["end"], capacities=CAP)
    signal.signal(signal.SIGTERM, lambda *a: (STOP.set(), ev(event="sigterm")))
    plan = plan_json(segs)
    last_save, reason = time.time(), "finished"
    try:
        ids, st = web_worker_ids()          # night3.sh setup starts a web worker: not needed outside node runs
        ev(event="setup_state", asg_desired=st["asg_desired"], loadgen=st.get("loadgen_nodes"), web_workers=ids)
        for iid in ids:
            remove_worker(iid, "setup")
        wait_abs(T_START)
        for seg in segs:
            if STOP.is_set():
                reason = "sigterm"
                break
            t0 = T_START + seg["start"]
            wait_abs(t0)
            ev(event="segment_start", segment=seg["id"], **{k: v for k, v in seg.items() if k not in ("points", "id")})
            if seg.get("web"):
                web_patch(replicas=seg["web"])
            worker = {}
            th = None
            if seg["kind"] == "node":
                th = threading.Thread(target=lambda: worker.update(iid=node_add(seg, t0)), daemon=True)
            elif seg["kind"] == "fault":
                th = threading.Thread(target=fault, args=(seg, t0), daemon=True)
            if th:
                th.start()
            removed = False
            while not STOP.is_set() and time.time() < T_START + seg["end"]:
                k = int((time.time() - T_START) // STEP)
                sample(seg, plan["target_rps"][min(k, len(plan["target_rps"]) - 1)])
                if seg["kind"] == "node" and not removed and time.time() >= t0 + seg["remove_offset"]:
                    if th:
                        th.join(timeout=5)
                    remove_worker(worker.get("iid"), seg["id"])
                    web_patch(replicas=seg["web"])
                    removed = True
                if time.time() - last_save > 1800:
                    save()
                    last_save = time.time()
                nxt = T_START + (k + 1) * STEP
                wait_abs(min(nxt, T_START + seg["end"]))
            if th:
                th.join(timeout=60)
            if seg["kind"] == "node" and not removed:
                remove_worker(worker.get("iid"), seg["id"])
            ev(event="segment_end", segment=seg["id"], kind=seg["kind"])
    except Exception as e:
        reason = f"error: {type(e).__name__}: {e}"[:300]
    finally:
        safe_state(reason)
        try:
            save(final=True)
        except Exception as e:
            print(json.dumps({"event": "final_save_error", "error": str(e)[:300]}), flush=True)
        ev(event="driver_end", reason=reason)
        if os.getenv("TEARDOWN_AT_END", "1") == "1":
            try:
                start_teardown_job()
            except Exception as e:
                ev(event="teardown_job_error", error=f"{type(e).__name__}: {e}"[:300])
        try:
            save(final=True)
        except Exception:
            pass


def start_teardown_job():
    """The driver runs ON the load-generator worker, so it cannot drain that node itself: it starts a small Job
    on the server (same image / ServiceAccount / code) that does the unattended teardown."""
    c = k8s()
    me = c.CoreV1Api().read_namespaced_pod(os.environ["HOSTNAME"], "ai-manager")
    spec = me.spec
    spec.node_selector = {"node-role.kubernetes.io/control-plane": "true"}
    spec.tolerations = None
    spec.node_name = None
    spec.containers[0].command = ["python", "/app/experiments/planb_code/planb.py", "teardown"]
    job = c.V1Job(metadata=c.V1ObjectMeta(name=f"planb-teardown-{RUN}", labels={"project": "capstone", "app": "ai-manager-planb"}),
                  spec=c.V1JobSpec(backoff_limit=1, active_deadline_seconds=1800, ttl_seconds_after_finished=604800,
                                   template=c.V1PodTemplateSpec(
                                       metadata=c.V1ObjectMeta(labels={"app": "ai-manager-planb", "project": "capstone"}),
                                       spec=c.V1PodSpec(restart_policy="Never", service_account_name=spec.service_account_name,
                                                        image_pull_secrets=spec.image_pull_secrets,
                                                        node_selector=spec.node_selector, security_context=spec.security_context,
                                                        containers=spec.containers, volumes=spec.volumes))))
    c.BatchV1Api().create_namespaced_job("ai-manager", job)
    ev(event="teardown_job_started", job=f"planb-teardown-{RUN}")


def teardown():
    """Unattended end of the night (in a Job on the server): undo night3.sh setup (web spread, Locust pin, the
    load generator's taint and label), then remove every ASG worker through core.actions --teardown -> ASG 0.
    Idempotent: safe to re-run. Events -> S3 experiments/planb/<run>/planb_teardown.jsonl."""
    c = k8s()
    v1, apps = c.CoreV1Api(), c.AppsV1Api()
    steps = []

    def note(**kw):
        steps.append({"time": utc(), **kw})
        print(json.dumps(steps[-1], default=str), flush=True)
    for ns, dep, path in (("demo", "web", "/spec/template/spec/topologySpreadConstraints"),
                          ("loadgen", "locust", "/spec/template/spec/nodeSelector"),
                          ("loadgen", "locust", "/spec/template/spec/tolerations")):
        try:
            apps.patch_namespaced_deployment(dep, ns, [{"op": "remove", "path": path}])
            note(step="removed", what=f"{ns}/{dep} {path.rsplit('/', 1)[1]}")
        except c.ApiException as e:
            note(step="skip", what=f"{ns}/{dep} {path.rsplit('/', 1)[1]}", status=e.status)
    for dep in ("locust", "replica-cycler"):
        apps.patch_namespaced_deployment_scale(dep, "loadgen", {"spec": {"replicas": 0}})
    web_patch(image="shrinivas02/web:v1.1", replicas=3)
    for n in v1.list_node(label_selector="capstone/loadgen=true").items:
        taints = [t for t in (n.spec.taints or []) if t.key != "capstone/loadgen"]
        v1.patch_node(n.metadata.name, {"metadata": {"labels": {"capstone/loadgen": None}},
                                        "spec": {"taints": [c.ApiClient().sanitize_for_serialization(t)
                                                            for t in taints] or None}})
        note(step="untainted", node=n.metadata.name)
    from core import actions
    st = actions.get_state()
    for iid in st["asg_instances"]:
        r = actions.execute("scale_nodes", {"delta": -1, "instance_id": iid}, requested_by="teardown")
        note(step="worker_removed", instance_id=iid, status=r.status, action_id=r.action_id, message=(r.message or "")[:160])
    st = actions.get_state()
    note(step="end", asg_desired=st["asg_desired"], asg_instances=st["asg_instances"], web=st["image"],
         replicas=f"{st['replicas_available']}/{st['replicas_spec']}")
    import boto3
    from core.config import settings
    boto3.client("s3", region_name=settings.aws_region).put_object(
        Bucket=settings.audit_bucket, Key=f"experiments/planb/{RUN}/planb_teardown.jsonl",
        Body=("\n".join(json.dumps(s, default=str) for s in steps) + "\n").encode())


# =========================== report (laptop) ===========================

def report(d):
    """Data-quality report: every segment has samples without gaps, node timings complete, every fault labelled."""
    import pandas as pd
    from pathlib import Path
    d = Path(d)
    evs = [json.loads(line) for line in open(d / "planb_events.jsonl")]
    sm = pd.read_csv(d / "planb_samples.csv")
    sm["t"] = pd.to_datetime(sm["time"]).astype("int64") / 1e9
    start = next(e for e in evs if e["event"] == "driver_start")
    segs = [e for e in evs if e["event"] == "segment_start"]
    ends = {e["segment"] for e in evs if e["event"] == "segment_end"}
    out = {"run": start["run"], "test": start["test"], "segments_planned": start["segments"],
           "segments_started": len(segs), "segments_completed": len(ends),
           "driver_end": next((e["reason"] for e in evs if e["event"] == "driver_end"), "MISSING"),
           "samples": len(sm), "by_kind": {}, "problems": []}
    for kind in ("ramp", "node", "fault"):
        ks = [s for s in segs if s["kind"] == kind]
        gaps, missing_p95 = 0, 0
        for s in ks:
            x = sm[sm["segment"] == s["segment"]]
            dt = x["t"].diff().dropna()
            gaps += int((dt > 2.5 * STEP).sum())
            missing_p95 += int(x["p95"].isna().sum())
        out["by_kind"][kind] = {"runs": len(ks), "completed": sum(1 for s in ks if s["segment"] in ends),
                                "sample_gaps_over_37s": gaps, "samples_without_p95": missing_p95}
    nodes = [s["segment"] for s in segs if s["kind"] == "node"]
    for sid in nodes:
        names = {e["event"] for e in evs if e.get("segment") == sid}
        need = {"node_request", "node_instance", "node_ready", "web_scaled", "pod_ready", "worker_removed"}
        if need - names:
            out["problems"].append(f"node segment {sid}: missing {sorted(need - names)}")
    faults = [s["segment"] for s in segs if s["kind"] == "fault"]
    for sid in faults:
        names = {e["event"] for e in evs if e.get("segment") == sid}
        if not {"fault_start", "fault_injected", "fault_end"} <= names:
            out["problems"].append(f"fault segment {sid}: missing labels")
        if any(e["event"] == "fault_error" for e in evs if e.get("segment") == sid):
            out["problems"].append(f"fault segment {sid}: injection error")
        if any(e["event"] == "fault_end" and not e.get("healthy") for e in evs if e.get("segment") == sid):
            out["problems"].append(f"fault segment {sid}: not healthy after restore")
    acts = [e for e in evs if e["event"] == "action"]
    out["actions"] = {"total": len(acts), "not_success": [(a["action"], a["status"], a["message"][:80]) for a in acts
                                                          if a["status"] != "success"]}
    out["ok"] = (out["driver_end"] == "finished" and out["segments_completed"] == out["segments_planned"]
                 and not out["problems"] and not out["actions"]["not_success"]
                 and all(v["sample_gaps_over_37s"] == 0 for v in out["by_kind"].values()))
    (d / "planb_quality.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if cmd == "plan":
        segs = schedule("--test" in sys.argv)
        kinds = {}
        for s in segs:
            kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
        print(json.dumps({"seconds": segs[-1]["end"], "hours": round(segs[-1]["end"] / 3600, 2), "segments": kinds}))
        if "--json" in sys.argv:
            open(sys.argv[sys.argv.index("--json") + 1], "w").write(json.dumps(plan_json(segs)))
    elif cmd == "run":
        sys.path.insert(0, "/app")
        run()
    elif cmd == "teardown":
        sys.path.insert(0, "/app")
        teardown()
    elif cmd == "report":
        report(sys.argv[2])
