"""Build one observation fixture per failure scenario from REAL objects.

base_*.json were saved read-only from the live cluster on 2026-11-14
(kubectl get -o json, managedFields removed). Each scenario copies them and changes
only the status fields Kubernetes would show for that failure, so the detectors are
tested on realistic objects without breaking the cluster.

    .venv/bin/python tests/fixtures/make_fixtures.py     (rewrites obs_*.json)
"""

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
NOW = datetime(2026, 11, 15, 3, 0, 0, tzinfo=timezone.utc)
POD = json.loads((HERE / "base_pod.json").read_text())
DEP = json.loads((HERE / "base_deployment.json").read_text())
RSS = json.loads((HERE / "base_replicasets.json").read_text())
NODE = json.loads((HERE / "base_node.json").read_text())
REV = "deployment.kubernetes.io/revision"


def t(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def pod(name, created_min_ago=600, rs=None):
    p = copy.deepcopy(POD)
    p["metadata"]["name"] = name
    p["metadata"]["creationTimestamp"] = t(created_min_ago)
    if rs:
        p["metadata"]["ownerReferences"][0]["name"] = rs
    return p


def observation(description, pods, rss=None, image=None, nodes=None, asg=None, prom=None, available=3):
    dep = copy.deepcopy(DEP)
    if image:
        dep["spec"]["template"]["spec"]["containers"][0]["image"] = image
    dep["status"]["availableReplicas"] = available
    return {"_description": description, "observed_at": NOW.isoformat(),
            "deployment": dep, "replicasets": rss or copy.deepcopy(RSS), "pods": pods,
            "nodes": nodes or [copy.deepcopy(NODE)], "asg_instances": asg or [],
            "prom": {"dip_min_60s": 0.0, "generation_changes": 0.0, "p95_min_2m": 0.1, **(prom or {})}}


def with_new_rs(image, minutes_ago):
    """Old ReplicaSets plus a new one (next revision) for `image`, created `minutes_ago`."""
    rss = copy.deepcopy(RSS)
    new = copy.deepcopy(rss[-1])
    new["metadata"]["name"] = "web-7f9c6d5b44"
    new["metadata"]["creationTimestamp"] = t(minutes_ago)
    new["metadata"]["annotations"][REV] = str(int(rss[-1]["metadata"]["annotations"][REV]) + 1)
    new["spec"]["template"]["spec"]["containers"][0]["image"] = image
    return rss + [new], new["metadata"]["name"]


def container(p, state=None, last=None, restarts=0, image=None):
    c = p["status"]["containerStatuses"][0]
    c["restartCount"], c["ready"] = restarts, state is None
    if state:
        c["state"] = state
    if last:
        c["lastState"] = {"terminated": last}
    if image:
        c["image"] = image
    return p


CRASH = {"waiting": {"reason": "CrashLoopBackOff",
                     "message": "back-off 1m20s restarting failed container=web pod=web-7f9c6d5b44-abcde"}}
EXIT1 = {"exitCode": 1, "reason": "Error", "startedAt": t(1.5), "finishedAt": t(1.4)}


def oom(minutes_ago):
    return {"exitCode": 137, "reason": "OOMKilled", "startedAt": t(minutes_ago + 2), "finishedAt": t(minutes_ago)}


def worker_node(name, ready_status="True", reason="KubeletReady"):
    n = copy.deepcopy(NODE)
    n["metadata"]["name"] = name
    n["metadata"]["labels"]["capstone/role"] = "worker"
    for c in n["status"]["conditions"]:
        if c["type"] == "Ready":
            c.update(status=ready_status, reason=reason, lastTransitionTime=t(4))
    return n


def build():
    ok = lambda i: pod(f"web-56d74b86c6-ok{i}")
    rss_broken, rs_b = with_new_rs("shrinivas02/web:v2-broken", 5)
    rss_leaky, rs_l = with_new_rs("shrinivas02/web:v1-leaky", 10)
    rss_typo, rs_t = with_new_rs("shrinivas02/web:v9-typo", 3)
    worker = "i-0123456789abcdef0"
    asg_in = lambda minutes: [{"InstanceId": worker, "LifecycleState": "InService", "LaunchTime": t(minutes)}]
    s = {}
    s["crash_loop_new_image"] = observation(
        "broken-deploy: new image crashes on start",
        [ok(1), ok(2), container(pod("web-7f9c6d5b44-abcde", 5, rs_b), CRASH, EXIT1, 4, "shrinivas02/web:v2-broken")],
        rss_broken, "shrinivas02/web:v2-broken")
    reused = copy.deepcopy(s["crash_loop_new_image"])
    reused["_description"] = ("broken-deploy run 2 (live 2026-11-15): Kubernetes REUSED the v2-broken "
                              "ReplicaSet from an hour earlier; its creationTimestamp is old, its pod is new")
    reused["replicasets"][-1]["metadata"]["creationTimestamp"] = t(60)
    s["crash_loop_reused_replicaset"] = reused
    s["crash_loop_old_image"] = observation(
        "crash loop without any image change",
        [ok(1), ok(2), container(pod("web-56d74b86c6-crash"), CRASH, EXIT1, 6)])
    s["oom_repeated_new_image"] = observation(
        "memory-leak: leaky image OOMKilled repeatedly",
        [container(pod(f"web-7f9c6d5b44-leak{i}", 10, rs_l), None, oom(1 + i), 3, "shrinivas02/web:v1-leaky")
         for i in range(2)] + [ok(1)], rss_leaky, "shrinivas02/web:v1-leaky")
    s["oom_repeated_no_image_change"] = observation(
        "repeated OOM, same image for hours", [container(pod("web-56d74b86c6-leak"), None, oom(2), 3), ok(1), ok(2)])
    s["oom_single"] = observation("one OOM", [container(pod("web-56d74b86c6-once"), None, oom(2), 1), ok(1), ok(2)])
    s["oom_old"] = observation("OOM 2 hours ago only (history)",
                               [container(pod("web-56d74b86c6-past"), None, oom(120), 1), ok(1), ok(2)])
    s["image_pull"] = observation(
        "image tag that does not exist",
        [ok(1), ok(2), container(pod("web-7f9c6d5b44-typo1", 3, rs_t),
                                 {"waiting": {"reason": "ImagePullBackOff",
                                              "message": 'Back-off pulling image "shrinivas02/web:v9-typo"'}},
                                 None, 0, "shrinivas02/web:v9-typo")],
        rss_typo, "shrinivas02/web:v9-typo")
    evicted = pod("web-56d74b86c6-full")
    evicted["status"] = {"phase": "Failed", "reason": "Evicted", "startTime": t(30),
                         "message": 'Usage of EmptyDir volume "data" exceeds the limit "200Mi". '}
    s["evicted_disk_full"] = observation("fill-disk: /data over its 200Mi limit", [evicted, ok(1), ok(2)])
    evicted_mem = copy.deepcopy(evicted)
    evicted_mem["metadata"]["name"] = "web-56d74b86c6-mem"
    evicted_mem["status"]["message"] = "The node was low on resource: memory. "
    s["evicted_other"] = observation("evicted for node memory pressure", [evicted_mem, ok(1), ok(2)])
    s["node_not_ready"] = observation(
        "stop-node: worker stopped, kubelet stopped posting status",
        [ok(1), ok(2), ok(3)], nodes=[copy.deepcopy(NODE), worker_node(worker, "Unknown", "NodeStatusUnknown")],
        asg=asg_in(30))
    s["node_missing"] = observation("worker in the ASG for 10 min but never joined k3s",
                                    [ok(1), ok(2), ok(3)], asg=asg_in(10))
    s["node_joining"] = observation("worker launched 1 min ago, still joining (normal)",
                                    [ok(1), ok(2), ok(3)], asg=asg_in(1))
    s["replica_dip_stuck"] = observation(
        "2 of 6 replicas missing for over 60 s", [ok(i) for i in range(4)],
        prom={"dip_min_60s": 2.0, "generation_changes": 1.0}, available=4)
    s["pod_replaced_kill_pod"] = observation(
        "kill-pod: one pod deleted, replacement created 20 s ago, spec unchanged",
        [ok(1), ok(2), pod("web-56d74b86c6-new01", 20 / 60)], prom={"generation_changes": 0.0})
    s["planned_scale_up"] = observation(
        "cycler scaled 3 -> 5: two new pods, spec changed (planned, not a failure)",
        [ok(1), ok(2), ok(3), pod("web-56d74b86c6-new01", 0.3), pod("web-56d74b86c6-new02", 0.3)],
        prom={"generation_changes": 1.0}, available=5)
    # REAL fill-disk result on k3s 1.37 (2026-11-15): pod 'Succeeded' + an Evicted Event.
    real_pod = json.loads((HERE / "base_pod_evicted_succeeded.json").read_text())
    real_event = json.loads((HERE / "base_event_evicted.json").read_text())
    real = observation("REAL fill-disk eviction: pod left Succeeded, only the Event says Evicted",
                       [real_pod, ok(1), ok(2)])
    real["events"] = [real_event]
    real["observed_at"] = "2026-11-15T09:03:00+00:00"
    s["evicted_disk_full_real_k3s"] = real
    old = copy.deepcopy(real)
    old["_description"] = "same Evicted Event, but 20 minutes later (history, not current)"
    old["observed_at"] = "2026-11-15T09:22:31+00:00"
    s["evicted_event_old"] = old
    cleaned = copy.deepcopy(real)
    cleaned["_description"] = "Evicted Event still recent, but the stopped pod was already deleted (cleaned up)"
    cleaned["pods"] = [ok(1), ok(2), ok(3)]
    s["evicted_pod_cleaned_up"] = cleaned
    rss_roll, rs_r = with_new_rs("shrinivas02/web:v1-leaky", 20 / 60)
    s["rollout_prometheus_lag"] = observation(
        "rollout started 20 s ago; kube-state-metrics has not scraped the new generation yet "
        "(seen live on 2026-11-15 during memory-leak and reset)",
        [ok(1), ok(2), pod("web-7f9c6d5b44-roll1", 20 / 60, rs_r)], rss_roll, "shrinivas02/web:v1-leaky",
        prom={"generation_changes": 0.0})
    s["high_latency"] = observation("p95 above 300 ms for 2 minutes", [ok(1), ok(2), ok(3)],
                                    prom={"p95_min_2m": 0.42})
    s["latency_short_spike"] = observation("p95 spiked but its 2-minute minimum is 120 ms (not sustained)",
                                           [ok(1), ok(2), ok(3)], prom={"p95_min_2m": 0.12})
    s["healthy"] = observation("everything normal", [ok(1), ok(2), ok(3)])
    for name, obs in s.items():
        (HERE / f"obs_{name}.json").write_text(json.dumps(obs, indent=1))
    return sorted(s)


if __name__ == "__main__":
    print("wrote", ", ".join(build()))
