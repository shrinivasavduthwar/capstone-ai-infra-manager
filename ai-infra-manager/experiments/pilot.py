"""Pilot: three full autoscaling stacks, one at a time, on the same trace (docs/pilot_protocol.md).

    python pilot.py run          in-cluster driver (Job, ai-manager image; code from ConfigMap pilot-code)

For each method in METHODS (order a, b, c): Locust replays experiments/traces/pilot_trace.json from a new
TRACE_START. Day 0 (W, warm-up): web fixed at 8 pods + one web worker, no autoscaler, the agent loop idle
(loop_location none). Boundary: web -> 3 pods, the web worker removed (audited), then the method is switched on
for day 1 (D, measured, with the same injected spike), then switched off again.
  a  threshold pods: every 30 s, web CPU / requested CPU > 0.80 -> +1 pod (max 10); < 0.40 for 5 min -> -1 (min 3);
     60 s after any change before the next. Nodes: AWS ASG target tracking on the server's CPUUtilization
     (AWS/EC2, 1-min detailed monitoring), target 70 %, the load-generator worker protected from scale-in.
  b  Kubernetes HPA (autoscaling/v2, CPU 80 % of requests, min 3, max 10, default behaviour) + the same target tracking.
  c  our system: the in-cluster loop, hybrid_p1, seasonal-naive forecaster (live default), AUTONOMOUS
     (loop_location cluster during D only; forecast origin = this method's TRACE_START, one day of history).
Samples every 15 s (planb queries + ASG desired, workers Ready); every switch is an event; saves every 30 min.
End: safe state, then the teardown Job (planb.teardown) -> ASG 0.

Final runs (docs/final_run_checklist.md): METHODS entries "<method>@<repeat>" (final_methods(choice) gives the fixed
order), each repeat replays its own block of final_trace.json; FAULTS=1 then runs the fault comparison
(experiments/faultcmp.py) until FAULT_END before the safe state and teardown.
"""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/app")
import planb  # noqa: E402
from planb import ev, k8s, prom, wait_abs, web_patch  # noqa: E402

DAY = 3600
TEST = os.getenv("TEST", "0") == "1"
W_S, D_S = (240, 480) if TEST else (DAY, DAY)
METHODS = [m for m in os.getenv("METHODS", "a,b,c").split(",") if m]      # empty: fault phase only (FAULTS=1)
GAP_S = 300                                    # between methods: Locust restart, settle
# Final protocol (2026-11-25), all opt-in so the pilot schedule is unchanged without them:
#  TAIL_S  measured tail after D (the next day's first 20 min, in the trace file): phase "tail", method still on
#  SKIP_W  methods that start straight at D (no warm-up day; they use no history): web 3 pods, no web worker
#  c0 / c1 / c1b  our system with the candidate's loop settings ("c" = c0, the pilot's name)
TAIL_S = min(int(os.getenv("TAIL_S", "0")), 120) if TEST else int(os.getenv("TAIL_S", "0"))
SKIP_W = {m for m in os.getenv("SKIP_W", "").split(",") if m}
CANDIDATES = {"c": {}, "c0": {}, "c1": {"NODE_FORECAST_HORIZON_S": "180"},
              "c1b": {"NODE_FORECAST_HORIZON_S": "180", "PODS_WITH_WORKER": "10"}}
CAND_VARS = ("NODE_FORECAST_HORIZON_S", "PODS_WITH_WORKER")


# Final runs (2026-11-27): one entry per run, "<method>@<repeat>" (e.g. "c1@r2"); the repeat picks its block of the
# trace file (final_trace.json "repeats": {"r1": {"offset_s": ...}}), so ONE Job plays all 9 runs on their own days.
FINAL_ORDER = [("a", "r1"), ("b", "r1"), ("c", "r1"), ("c", "r2"), ("b", "r2"), ("a", "r2"),
               ("b", "r3"), ("c", "r3"), ("a", "r3")]           # docs/final_protocol.md section 4, fixed
FAULTS = os.getenv("FAULTS", "0") == "1"                          # fault comparison after the last run (section 9)
FAULT_END = float(os.getenv("FAULT_END", "0"))                    # absolute deadline of the fault phase (epoch)


def final_methods(choice: str) -> str:
    """METHODS for the final runs with the frozen candidate as c."""
    if choice not in CANDIDATES:
        raise SystemExit(f"unknown candidate {choice}")
    return ",".join(f"{choice if m == 'c' else m}@{r}" for m, r in FINAL_ORDER)


def method(e: str) -> str:
    """The method / candidate part of a run entry ("c1@r2" -> "c1")."""
    return e.split("@", 1)[0]


def repeat(e: str) -> str | None:
    return e.split("@", 1)[1] if "@" in e else None


def trace_offset(e: str, plan: dict) -> int:
    """Seconds into the trace file where this entry's W day starts (0 without repeats)."""
    r = repeat(e)
    if r is None:
        return 0
    reps = plan.get("repeats") or {}
    if r not in reps:
        raise SystemExit(f"repeat {r} not in the trace file (has {sorted(reps)})")
    return int(reps[r]["offset_s"])


def kind(m: str) -> str:
    """a / b / c (our system, any candidate)."""
    m = method(m)
    return "c" if m in CANDIDATES else m


def cand_env(m: str | None) -> list[dict]:
    """The candidate's settings; every other candidate variable is deleted (strategic merge on env by name)."""
    s = CANDIDATES.get(method(m or ""), {})
    return [{"name": k, "value": v} for k, v in s.items()] + [{"name": k, "$patch": "delete"} for k in CAND_VARS if k not in s]
TT_POLICY = "pilot-target-tracking-server-cpu"
STOP = planb.STOP


def asg():
    import boto3
    return boto3.client("autoscaling", region_name="ap-south-1")


def server_instance():
    import boto3
    r = boto3.client("ec2", region_name="ap-south-1").describe_instances(Filters=[
        {"Name": "tag:project", "Values": ["capstone"]}, {"Name": "instance-type", "Values": ["m7i-flex.large"]},
        {"Name": "instance-state-name", "Values": ["running"]}])
    return r["Reservations"][0]["Instances"][0]["InstanceId"]


def tt_on():
    from core.actions import get_state
    st = get_state()
    for iid in st.get("loadgen_nodes", []):
        asg().set_instance_protection(AutoScalingGroupName="capstone-workers", InstanceIds=[iid], ProtectedFromScaleIn=True)
    asg().put_scaling_policy(
        AutoScalingGroupName="capstone-workers", PolicyName=TT_POLICY, PolicyType="TargetTrackingScaling",
        TargetTrackingConfiguration={"TargetValue": 70.0, "CustomizedMetricSpecification": {
            "MetricName": "CPUUtilization", "Namespace": "AWS/EC2", "Statistic": "Average",
            "Dimensions": [{"Name": "InstanceId", "Value": server_instance()}]}})
    ev(event="tt_on", policy=TT_POLICY, target=70.0, protected=st.get("loadgen_nodes"))


def tt_off():
    try:
        asg().delete_policy(AutoScalingGroupName="capstone-workers", PolicyName=TT_POLICY)
        ev(event="tt_off", policy=TT_POLICY)
    except Exception as e:
        ev(event="tt_off", note=f"{type(e).__name__}: {str(e)[:120]}")


def hpa(on: bool):
    c = k8s()
    api = c.AutoscalingV2Api()
    if on:
        body = {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler", "metadata": {"name": "web"},
                "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "web"},
                         "minReplicas": 3, "maxReplicas": 10,
                         "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 80}}}]}}
        api.create_namespaced_horizontal_pod_autoscaler("demo", body)
    else:
        try:
            api.delete_namespaced_horizontal_pod_autoscaler("web", "demo")
        except c.ApiException as e:
            if e.status != 404:
                raise
    ev(event="hpa_on" if on else "hpa_off")


def loop_location(where: str):
    c = k8s()
    body = {"metadata": {"name": "ai-manager-control"}, "data": {"loop_location": where}}
    try:
        c.CoreV1Api().replace_namespaced_config_map("ai-manager-control", "demo", body)
    except c.ApiException as e:
        if e.status != 404:
            raise
        c.CoreV1Api().create_namespaced_config_map("demo", body)
    ev(event="loop_location", value=where)


def loop_configure(trace_start: int, m: str = "c"):
    """Loop AUTONOMOUS with this method's forecast origin and candidate settings; IDLE until loop_location = cluster."""
    c = k8s()
    patch = {"spec": {"template": {"spec": {"containers": [{"name": "loop",
             "args": ["python", "-m", "agents.loop", "--mode", "autonomous", "--allow-autonomous", "--policy", "hybrid_p1", "--interval", "30"],
             "env": [{"name": "FORECAST_DAY_ORIGIN_EPOCH", "value": str(trace_start)},
                     {"name": "FORECAST_DAY_SECONDS", "value": str(DAY)}] + cand_env(m)}]}}}}
    c.AppsV1Api().patch_namespaced_deployment("ai-manager-loop", "ai-manager", patch)
    ev(event="loop_configured", mode="autonomous", forecast_origin=trace_start, method=m,
       settings=CANDIDATES.get(method(m), {}))


def loop_recommend(m: str | None = None):
    """Recommend mode; with m the candidate's settings (fault-phase warm-up), else c0's (every variable removed)."""
    c = k8s()
    patch = {"spec": {"template": {"spec": {"containers": [{"name": "loop",
             "args": ["python", "-m", "agents.loop", "--mode", "recommend", "--policy", "hybrid_p1", "--interval", "30"],
             "env": cand_env(m)}]}}}}
    c.AppsV1Api().patch_namespaced_deployment("ai-manager-loop", "ai-manager", patch)
    ev(event="loop_configured", mode="recommend", method=m)


def threshold(stop: threading.Event):
    """Baseline (a): CPU > 80 % -> +1 pod; < 40 % for 5 min -> -1; min 3, max 10; 60 s after a change."""
    q = planb.Q.get("cpu_util") or ('sum(rate(container_cpu_usage_seconds_total{namespace="demo",pod=~"web-.*",container!=""}[1m])) / '
                                    'sum(kube_pod_container_resource_requests{namespace="demo",pod=~"web-.*",resource="cpu"})')
    last_change, low_since = 0.0, None
    apps = k8s().AppsV1Api()
    while not stop.is_set():
        try:
            r = prom(q)
            util = float(r[0]["value"][1]) if r else None
            n = apps.read_namespaced_deployment_scale("web", "demo").spec.replicas
            now = time.time()
            if util is not None and now - last_change >= 60:
                if util > 0.80 and n < 10:
                    web_patch(replicas=n + 1); last_change, low_since = now, None
                    ev(event="threshold_scale", frm=n, to=n + 1, cpu_util=round(util, 3))
                elif util < 0.40 and n > 3:
                    low_since = low_since or now
                    if now - low_since >= 300:
                        web_patch(replicas=n - 1); last_change, low_since = now, None
                        ev(event="threshold_scale", frm=n, to=n - 1, cpu_util=round(util, 3))
                else:
                    low_since = None
        except Exception as e:
            ev(event="threshold_error", error=f"{type(e).__name__}: {str(e)[:150]}")
        stop.wait(30)


def save_locust_log(tag: str):
    """Locust's log (offered-load ground truth) -> S3 before its pod is replaced."""
    try:
        import boto3
        from core.config import settings
        v1 = k8s().CoreV1Api()
        pods = [p for p in v1.list_namespaced_pod("loadgen", label_selector="app=locust").items if p.status.phase == "Running"]
        if pods:
            text = v1.read_namespaced_pod_log(pods[0].metadata.name, "loadgen")
            boto3.client("s3", region_name=settings.aws_region).put_object(
                Bucket=settings.audit_bucket, Key=f"experiments/pilot/{planb.RUN}/locust_{tag}.log", Body=text.encode())
            ev(event="locust_log_saved", tag=tag, lines=text.count("\n"))
    except Exception as e:
        ev(event="locust_log_error", tag=tag, error=f"{type(e).__name__}: {str(e)[:150]}")


def set_locust(trace_start: int, stop_at: int):
    c = k8s()
    apps = c.AppsV1Api()
    env = {"LOAD_SHAPE": "trace", "WAIT_MODE": "throughput", "TRACE_FILE": "/mnt/locust/trace.json",
           "TRACE_START": str(trace_start), "SPAWN_RATE": "50", "RECONNECT_EVERY": "20", "STOP_AT": str(stop_at)}
    apps.patch_namespaced_deployment("locust", "loadgen", {"spec": {"replicas": 1, "template": {
        "metadata": {"annotations": {"pilot/trace-start": str(trace_start)}},
        "spec": {"containers": [{"name": "locust", "env": [{"name": k, "value": v} for k, v in env.items()]}]}}}})
    ev(event="locust", trace_start=planb.utc(trace_start), stop_at=planb.utc(stop_at))


def ensure_one_web_worker():
    ids, st = planb.web_worker_ids()
    if ids:
        return ids[0]
    planb.act("scale_nodes", {"delta": 1})
    v1 = k8s().CoreV1Api()
    iid = None

    def ready():
        nonlocal iid
        ids2, _ = planb.web_worker_ids()
        if not ids2:
            return False
        iid = ids2[0]
        n = v1.read_node(iid)
        return any(x.type == "Ready" and x.status == "True" for x in n.status.conditions or [])
    planb.wait_until(ready, 600, every=5)
    ev(event="web_worker_ready", instance_id=iid)
    return iid


def extra_sample(row_kind):
    try:
        g = asg().describe_auto_scaling_groups(AutoScalingGroupNames=["capstone-workers"])["AutoScalingGroups"][0]
        return {"asg_desired": g["DesiredCapacity"], "asg_instances": len(g["Instances"])}
    except Exception:
        return {}


PRE_S = 30 if TEST else 90          # web -> 3 this long before the end of W (boundary step 1)


def web_settled(timeout: float) -> bool:
    """web at its spec: every pod available, none terminating. Event with the result."""
    def ok():
        c = k8s()
        d = c.AppsV1Api().read_namespaced_deployment("web", "demo")
        pods = c.CoreV1Api().list_namespaced_pod("demo", label_selector="app=web").items
        return ((d.status.available_replicas or 0) == d.spec.replicas == len(pods)
                and not any(p.metadata.deletion_timestamp for p in pods))
    t0 = time.time()
    r = planb.wait_until(ok, max(5, timeout), every=3)
    ev(event="web_settled", ok=r, waited_s=round(time.time() - t0, 1))
    return r


def remove_worker_retry(iid: str, seg_id: str, tries: int = 3) -> bool:
    """Audited removal (core.actions, teardown) with up to `tries` attempts; between attempts web is let settle. An
    instance no longer in the ASG counts as removed (never a second decrement)."""
    for k in range(1, tries + 1):
        ids, st = planb.web_worker_ids()
        if iid not in st.get("asg_instances", ids):
            ev(event="worker_removed", segment=seg_id, instance_id=iid, attempt=k, note="not in the ASG any more")
            return True
        r = planb.act("scale_nodes", {"delta": -1, "instance_id": iid}, by="teardown")
        if r.status == "success":
            ev(event="worker_removed", segment=seg_id, instance_id=iid, attempt=k)
            return True
        ev(event="worker_remove_retry", segment=seg_id, instance_id=iid, attempt=k, status=r.status,
           message=(r.message or "")[:160])
        if k < tries:
            web_settled(60)
            STOP.wait(10)
    ev(event="worker_remove_failed", segment=seg_id, instance_id=iid, tries=tries)
    return False


def check_entries(entries):
    """Refuse a bad METHODS list before anything changes: unknown methods, a repeated entry (its samples would be
    merged in the report), or a mix of plain and @repeat entries."""
    unknown = [m for m in entries if kind(m) not in ("a", "b", "c")]
    if unknown:
        raise SystemExit(f"unknown methods {unknown}")
    if len(set(entries)) != len(entries):
        raise SystemExit(f"repeated run entry in {entries}")
    if entries and len({repeat(m) is None for m in entries}) > 1:
        raise SystemExit("mix of entries with and without @repeat")


def start_state(m: str) -> bool:
    """Protocol section 2: web 3 pods, no web worker requested, no HPA. One repair attempt (web -> 3, remove a web
    worker still requested); the result is an event (ok false = the run is reported as failed, it still runs: the
    schedule is absolute and the next run must not move)."""
    def read():
        apps = k8s().AppsV1Api()
        spec = apps.read_namespaced_deployment_scale("web", "demo").spec.replicas
        g = extra_sample("D")                     # ASG desired / listed (a terminating W worker stays listed ~1 min)
        try:
            k8s().AutoscalingV2Api().read_namespaced_horizontal_pod_autoscaler("web", "demo")
            hpa_left = True
        except Exception:
            hpa_left = False
        return {"web_replicas": spec, "asg_desired": g.get("asg_desired"), "asg_instances": g.get("asg_instances"),
                "web_workers_listed": len(planb.web_worker_ids()[0]), "hpa": hpa_left}

    def ok(s):
        return s["web_replicas"] == 3 and s["asg_desired"] in (1, None) and not s["hpa"]
    try:
        s = read()
        repaired = []
        if not ok(s):
            if s["web_replicas"] != 3:
                web_patch(replicas=3); repaired.append("web->3")
            if s["hpa"]:
                hpa(False); repaired.append("hpa deleted")
            if (s["asg_desired"] or 1) > 1:
                for iid in planb.web_worker_ids()[0]:
                    ok_ = remove_worker_retry(iid, f"{m}-start-repair")
                    repaired.append(f"{'removed' if ok_ else 'could not remove'} {iid}")
            s = read()
        ev(event="start_state", method=m, ok=ok(s), repaired=repaired, **s)
        return ok(s)
    except Exception as e:
        ev(event="start_state", method=m, ok=False, error=f"{type(e).__name__}: {str(e)[:200]}")
        return False


def fault_phase(candidate: str) -> str:
    """Section 9 after the last run, with 15-s samples (phase "fault") and 30-min saves in a background thread."""
    import faultcmp
    tt_off(); hpa(False)
    done = threading.Event()

    def sampler():
        last = time.time()
        while not done.is_set() and not STOP.is_set():
            planb.sample({"id": "faults", "kind": "fault"}, None)
            planb.SAMPLES[-1].update({"method": "faults", "phase": "fault", **extra_sample("fault")})
            if time.time() - last > 1800:
                planb.save(); last = time.time()
            done.wait(15)
    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    faultcmp.configure(TEST, os.getenv("FAULT_SLOTS") or None, os.getenv("FAULT_OBSERVE_S") or None)
    end_by = FAULT_END or time.time() + faultcmp.typical_s() + 1200

    def sleep(s):
        if STOP.wait(s):
            raise faultcmp.Stopped()
    try:
        faultcmp.run_phase(faultcmp.K8sCluster(planb, sys.modules[__name__]), ev, end_by, candidate, sleep=sleep)
    except faultcmp.Stopped:
        pass
    finally:
        done.set(); th.join(timeout=30)
        save_locust_log("faults")
    return "sigterm" if STOP.is_set() else "finished"


def schedule(t_first: int, methods=None) -> tuple[dict, dict, int]:
    """Per method: trace start (the start of W in trace time) and D start. A SKIP_W method starts at D, so its trace
    start is W_S before its D start (Locust then plays D directly). Returns (starts, d_starts, end + GAP_S)."""
    starts, d_starts, t = {}, {}, t_first
    for m in METHODS if methods is None else methods:
        d_starts[m] = t if method(m) in SKIP_W else t + W_S
        starts[m] = d_starts[m] - W_S
        t = d_starts[m] + D_S + TAIL_S + GAP_S
    return starts, d_starts, t


def run():
    planb.RUN = os.getenv("RUN", "pilot")
    os.environ.setdefault("SAVE_PREFIX", "experiments/pilot")
    t_first = int(os.getenv("TRACE_START", str(int(time.time()) + 600)))
    plan = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pilot_trace.json")))
    import signal
    signal.signal(signal.SIGTERM, lambda *a: (STOP.set(), ev(event="sigterm")))
    reason = "finished"
    starts, d_starts, t = schedule(t_first)
    check_entries(METHODS)
    offsets = {m: trace_offset(m, plan) for m in METHODS}
    fault_c = os.getenv("FAULT_C") or next((method(m) for m in METHODS if kind(m) == "c"), "c0")
    ev(event="pilot_start", run=planb.RUN, test=TEST, methods=METHODS,
       trace_starts={m: planb.utc(s) for m, s in starts.items()}, d_starts={m: planb.utc(s) for m, s in d_starts.items()},
       trace_offsets=offsets, w_s=W_S, d_s=D_S, tail_s=TAIL_S, skip_w=sorted(SKIP_W),
       settings={m: CANDIDATES.get(method(m)) for m in METHODS},
       planned_end=planb.utc(t - GAP_S), trace_days=plan["days"], spike=plan["spike"],
       faults=FAULTS, fault_candidate=fault_c if FAULTS else None, fault_end=planb.utc(FAULT_END) if FAULTS else None)
    last_save = time.time()
    try:
        loop_location("none")
        loop_recommend()
        tt_off(); hpa(False)
        for m in METHODS:
            ts, td = starts[m], d_starts[m]
            k_ = kind(m)
            skip_w = method(m) in SKIP_W
            ev(event="method_prepare", method=m, kind=k_, skip_w=skip_w, settings=CANDIDATES.get(method(m)),
               trace_offset=offsets[m])
            if skip_w:
                # ---- no warm-up: the same start state as after a W boundary (3 pods, no web worker) ----
                web_patch(image="shrinivas02/web:v1.1", replicas=3)
                web_settled(120)
                for iid in planb.web_worker_ids()[0]:
                    remove_worker_retry(iid, f"{m}-prepare")
                set_locust(ts - offsets[m], td + D_S + TAIL_S + 600)
                wait_abs(td)
            else:
                # ---- warm-up W: fixed 8 pods + one web worker, nothing scales ----
                web_patch(image="shrinivas02/web:v1.1", replicas=8)
                ensure_one_web_worker()
                if k_ == "c":
                    loop_configure(ts, m)        # restarts the loop pod now, during W (idle: loop_location none)
                set_locust(ts - offsets[m], td + D_S + TAIL_S + 600)
                wait_abs(ts)
                ev(event="phase", method=m, phase="W", start=planb.utc(ts))
                seg = {"id": f"{m}-W", "kind": "W"}
                pre_done = False
                while not STOP.is_set() and time.time() < ts + W_S:
                    if not pre_done and time.time() >= ts + W_S - PRE_S:
                        # boundary step 1, PRE_S before D: web -> 3 and settled, so the drain at D never meets a pod
                        # that the scale-down deletes mid-eviction (val1: c0 / c1 drain 404, worker kept into D)
                        web_patch(replicas=3); web_settled(PRE_S - 15); pre_done = True
                    planb.sample(seg, None)
                    planb.SAMPLES[-1].update({"method": m, "phase": "W", **extra_sample("W")})
                    if time.time() - last_save > 1800:
                        planb.save(); last_save = time.time()
                    wait_abs(min(ts + (int((time.time() - ts) // 15) + 1) * 15, ts + W_S))
                if STOP.is_set():
                    reason = "sigterm"; break
                # ---- boundary step 2: 3 pods (again, if step 1 was skipped), no web worker ----
                web_patch(replicas=3)
                web_settled(30)
                for iid in planb.web_worker_ids()[0]:
                    remove_worker_retry(iid, f"{m}-boundary")
            # ---- the start state at D (protocol section 2: identical for every method), checked + recorded ----
            start_state(m)
            # ---- switch the method on ----
            stop_thr = threading.Event()
            if k_ == "a":
                tt_on(); threading.Thread(target=threshold, args=(stop_thr,), daemon=True).start()
                ev(event="threshold_on")
            elif k_ == "b":
                tt_on(); hpa(True)
            elif k_ == "c":
                loop_location("cluster")
            ev(event="phase", method=m, phase="D", start=planb.utc(td))
            for phase, t0, t1 in (("D", td, td + D_S), ("tail", td + D_S, td + D_S + TAIL_S)):
                if t1 <= t0:
                    continue
                if phase == "tail":
                    ev(event="phase", method=m, phase="tail", start=planb.utc(t0))
                seg = {"id": f"{m}-{phase}", "kind": phase}
                while not STOP.is_set() and time.time() < t1:
                    planb.sample(seg, None)
                    planb.SAMPLES[-1].update({"method": m, "phase": phase, **extra_sample(phase)})
                    if time.time() - last_save > 1800:
                        planb.save(); last_save = time.time()
                    wait_abs(min(t0 + (int((time.time() - t0) // 15) + 1) * 15, t1))
            # ---- switch everything off ----
            stop_thr.set(); ev(event="threshold_off") if k_ == "a" else None
            tt_off(); hpa(False); loop_location("none")
            if k_ == "c":
                loop_recommend()
            save_locust_log(m)
            ev(event="phase_end", method=m)
            planb.save(); last_save = time.time()
            if STOP.is_set():
                reason = "sigterm"; break
        if FAULTS and not STOP.is_set():
            reason = fault_phase(fault_c)
    except Exception as e:
        reason = f"error: {type(e).__name__}: {e}"[:300]
    finally:
        for f in (tt_off, lambda: hpa(False), lambda: loop_location("none"), loop_recommend):
            try:
                f()
            except Exception as e:
                ev(event="cleanup_error", error=str(e)[:200])
        planb.safe_state(reason)
        planb.save(final=True)
        ev(event="driver_end", reason=reason)
        if os.getenv("TEARDOWN_AT_END", "1") == "1":
            try:
                planb.start_teardown_job()
            except Exception as e:
                ev(event="teardown_job_error", error=str(e)[:200])
        planb.save(final=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["final-methods"]:        # laptop: METHODS for the final runs, e.g. final-methods c1
        print(final_methods(sys.argv[2]))
    else:
        run()
