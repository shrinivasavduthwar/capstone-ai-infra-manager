"""Fault comparison: Ours (frozen loop, autonomous) vs plain Kubernetes (docs/final_protocol.md section 9).

Runs inside the pilot driver Job after the last final run (env FAULTS=1), or alone (METHODS empty). In-cluster,
unattended, so it does not depend on the laptop. Every step is an event (planb.ev), the 15-s samples continue.

Setup: steady Locust 60 req/s, web v1.1 at 4 pods spread over the server and ONE web worker (ASG: load generator +
web worker), no HPA, no target tracking. Warm-up WARMUP_S with the loop in recommend mode (records v1.1 as known-good;
changes nothing), then the loop is set AUTONOMOUS with the frozen candidate's settings and stays idle
(loop_location none) except during an "ours" slot.

Slots, fixed order (decided 2026-11-26, before any final run):
  brute-force plain, brute-force ours      plain FIRST: Ours' block (30 min TTL) would otherwise already stop the
                                           plain attack; it then expires on its own (auto-expiry, checked at the end)
  broken-deploy ours, broken-deploy plain
  memory-leak plain, memory-leak ours
  stop-node ours, stop-node plain          last: needs ec2:StopInstances (scripts/pilot_aws.sh apply-faults) and a worker
                                           replacement; the first pair skipped when time runs short
Per slot: loop on (ours) / off (plain), BASELINE_S, inject = START, observe OBSERVE_S from START (always the full
window: the SLA impact is measured over START .. START + 600 s), reset (loop off first), CHECK_S healthy.
A slot is skipped (event, reason) when its typical length no longer fits before the phase deadline.

Time to recover (from START):
  broken-deploy  all spec pods available and updated on a good image (v1.1 tag or its digest)
  memory-leak    the same, and no OOMKilled for CONFIRM_S (time = the start of that clean stretch)
  stop-node      after the first replica dip, all spec pods available again
  brute-force    the first 403 to the attacker IP (probe GET / with X-Forwarded-For every PROBE_S)
Not recovered within OBSERVE_S -> "not recovered" (> 600 s).

Fault injection is the driver's own, equal for both conditions (as faults.sh): v2-broken image; v1-leaky image +
/leak?mb=20 every LEAK_EVERY_S for the whole observation window while the Deployment runs v1-leaky, so the leak repeats
after every OOM restart as a real leaking release would (correction 2026-11-27, before any final result: the earlier
"until the first OOM" gave one OOM, which the frozen recovery rule answers with "wait"; Day 7's re-test saw repeated
OOMs and a rollback). The calls stop as soon as the Deployment's image is no longer v1-leaky (Ours rolled back:
/leak exists in v1.1 too, so calling on would leak into the restored release); reset restores v1.1.
EC2 StopInstances of the web worker that hosts web pods; 300 failed logins.

Standalone (its own Job): ./experiments/pilot.sh faults <run> [--test]; FAULT_SLOTS (fault/cond,...) and
FAULT_OBSERVE_S override the slot list and the observation window.
"""
from __future__ import annotations

import threading
import time

ATTACKER = "198.51.100.77"
V11 = "shrinivas02/web:v1.1"
V11_DIGEST = "sha256:eee53af7"           # prefix of the pushed v1.1 digest (CLAUDE.md); a rollback may use the digest
FAULT_IMAGE = {"broken-deploy": "shrinivas02/web:v2-broken", "memory-leak": "shrinivas02/web:v1-leaky"}
SLOTS = [("brute-force", "plain"), ("brute-force", "ours"), ("broken-deploy", "ours"), ("broken-deploy", "plain"),
         ("memory-leak", "plain"), ("memory-leak", "ours"), ("stop-node", "ours"), ("stop-node", "plain")]
WEB_PODS, LOAD_RPS = 4, 60
SETUP_S, WARMUP_S = 300, 300
BASELINE_S, OBSERVE_S, CONFIRM_S, RESET_S, CHECK_S = 120, 600, 180, 300, 180
NODE_WAIT_S = 600                       # a replacement worker Ready (stop-node slots, before and after)
PROBE_S, POLL_S = 5, 5
LEAK_EVERY_S = 1                        # one /leak?mb=20 call per second (faults.sh), the whole window
FAULTS_KNOWN = ("brute-force", "broken-deploy", "memory-leak", "stop-node")
LOGIN_CLEAR_S = 660                     # security agent's login window (600 s) + 60 s, between two brute-force attacks
LAST: dict = {}                         # fault -> last injection time (this phase)


class Stopped(BaseException):
    """SIGTERM / Job deletion: ends the phase at once (not caught by the per-slot error handling)."""


def parse_slots(text: str) -> list:
    """'brute-force/plain,memory-leak/ours' -> [(fault, cond), ...]; unknown names raise."""
    out = []
    for item in [x.strip() for x in text.split(",") if x.strip()]:
        fault, _, cond = item.partition("/")
        if fault not in FAULTS_KNOWN or cond not in ("plain", "ours"):
            raise ValueError(f"bad fault slot {item!r}")
        out.append((fault, cond))
    if not out:
        raise ValueError("no fault slots")
    return out


def configure(test: bool, slots: str | None = None, observe: str | int | None = None):
    """TEST=1 (the short in-cluster check): every fault type live once with Ours (the paths that act: rollback,
    block, replace_node), brute force also plain FIRST so the login-window wait is exercised; short waits but a
    300-s observation (FAULT_OBSERVE_S overrides it) -> pilot.sh budget = typical_s + 20 min."""
    global SLOTS, SETUP_S, WARMUP_S, BASELINE_S, OBSERVE_S, CONFIRM_S, CHECK_S
    if test:
        SLOTS = [("brute-force", "plain"), ("broken-deploy", "ours"), ("memory-leak", "ours"), ("brute-force", "ours"),
                 ("stop-node", "ours")]
        SETUP_S, WARMUP_S, BASELINE_S, OBSERVE_S, CONFIRM_S, CHECK_S = 120, 60, 30, 300, 60, 30
    if slots:
        SLOTS = parse_slots(slots)
    if observe:
        OBSERVE_S = int(observe)
        if not 120 <= OBSERVE_S <= 900:
            raise ValueError("FAULT_OBSERVE_S must be 120..900")


def slot_budget(fault: str) -> int:
    """Worst-case seconds of one slot (the skip rule uses it)."""
    b = BASELINE_S + OBSERVE_S + CONFIRM_S + RESET_S + CHECK_S
    return b + (2 * NODE_WAIT_S if fault == "stop-node" else 0)


def slot_typical(fault: str) -> int:
    """Expected seconds of one slot; a slot starts only if this still fits before the phase deadline (the worst case
    can overrun the deadline by slot_budget - slot_typical <= ~17 min, inside the Job's 45-min margin)."""
    return BASELINE_S + OBSERVE_S + 90 + CHECK_S + (600 if fault == "stop-node" else 0)


def typical_s() -> int:
    """Expected phase length (protocol section 9: ~2 h 30 with the worker replacement)."""
    per = BASELINE_S + OBSERVE_S + 90 + CHECK_S
    return SETUP_S + WARMUP_S + len(SLOTS) * per + 300 * sum(f == "stop-node" for f, _ in SLOTS)


def good_image(img: str | None) -> bool:
    return bool(img) and (img == V11 or img.startswith(V11 + "@") or V11_DIGEST in img)


def deploy_ok(st: dict) -> bool:
    return (good_image(st.get("image")) and st.get("spec") is not None and st.get("available") == st["spec"]
            and st.get("updated") == st["spec"] and not st.get("stale"))


class Observer:
    """Time-to-recover for one slot from polled states (pure: tests feed it states and times)."""

    def __init__(self, fault: str, start: float):
        self.fault, self.start = fault, start
        self.ttr = None
        self.seen = False           # the fault became visible (bad image rolled in / replica dip)
        self.streak = None          # memory-leak: start of the current clean stretch
        self.streak_oom = 0

    def feed(self, t: float, st: dict) -> float | None:
        if self.ttr is not None:
            return self.ttr
        f = self.fault
        if f in ("broken-deploy", "memory-leak"):
            if st.get("image") and not good_image(st["image"]):
                self.seen = True
            if not self.seen:
                return None
            if f == "broken-deploy":
                if deploy_ok(st):
                    self.ttr = t - self.start
                return self.ttr
            if deploy_ok(st):
                if self.streak is None or st.get("oom", 0) > self.streak_oom:     # a new OOMKilled restarts it
                    self.streak, self.streak_oom = t, st.get("oom", 0)
                if t - self.streak >= CONFIRM_S:
                    self.ttr = self.streak - self.start
            else:
                self.streak = None
        elif f == "stop-node":
            if st.get("spec") is not None and (st.get("available") or 0) < st["spec"]:
                self.seen = True
            elif self.seen and deploy_ok(st):
                self.ttr = t - self.start
        elif f == "brute-force":
            if st.get("probe") == 403:
                self.ttr = t - self.start
        return self.ttr

    def pending_confirm(self, t: float) -> bool:
        """memory-leak: a clean stretch began inside the window but is not CONFIRM_S long yet."""
        return self.fault == "memory-leak" and self.ttr is None and self.streak is not None \
            and self.streak - self.start <= OBSERVE_S


def run_phase(cl, ev, end_by: float, candidate: str, clock=time.time, sleep=time.sleep) -> dict:
    """The whole fault phase. cl = cluster operations (K8sCluster or a fake); ev = event sink.
    Returns {slot id: result}. Never raises for one slot's failure: the slot is recorded as failed, the next runs."""
    out = {}
    LAST.clear()
    ev(event="fault_phase_start", candidate=candidate, end_by=end_by, slots=[f"{f}/{c}" for f, c in SLOTS],
       typical_s=typical_s())
    cl.loop("none")
    cl.locust_steady(LOAD_RPS, stop_at=end_by + 600)
    cl.web(V11, WEB_PODS)
    cl.ensure_worker(NODE_WAIT_S)
    cl.spread()
    cl.wait_web(RESET_S)
    can_stop = cl.can_stop_node()
    ev(event="fault_setup", web_pods=WEB_PODS, load_rps=LOAD_RPS, stop_node_allowed=can_stop)
    cl.loop_mode("recommend", candidate)
    cl.loop("cluster")
    sleep(max(0, WARMUP_S))                                  # known-good recorded; recommend changes nothing
    cl.loop("none")
    cl.loop_mode("autonomous", candidate)
    for fault, cond in SLOTS:
        sid = f"{fault}/{cond}"
        if clock() + slot_typical(fault) > end_by:
            out[sid] = {"skipped": "time"}
            ev(event="fault_slot_skipped", slot=sid, reason="time", left_s=round(end_by - clock()))
            continue
        if fault == "stop-node" and not can_stop:
            out[sid] = {"skipped": "no ec2:StopInstances permission (scripts/pilot_aws.sh apply)"}
            ev(event="fault_slot_skipped", slot=sid, reason=out[sid]["skipped"])
            continue
        try:
            out[sid] = slot(cl, ev, fault, cond, clock, sleep)
        except Exception as e:                               # noqa: BLE001 - one slot must not end the phase
            out[sid] = {"error": f"{type(e).__name__}: {e}"[:300]}
            ev(event="fault_slot_error", slot=sid, error=out[sid]["error"])
            try:
                cl.loop("none")
                cl.reset(fault, WEB_PODS, RESET_S)
            except Exception as e2:                          # noqa: BLE001
                ev(event="fault_reset_error", slot=sid, error=str(e2)[:200])
    cl.loop("none")
    blocks = cl.active_blocks()
    ev(event="fault_phase_end", results=out, active_blocks=blocks)
    return out


def slot(cl, ev, fault: str, cond: str, clock, sleep) -> dict:
    sid = f"{fault}/{cond}"
    if fault == "stop-node":
        cl.ensure_worker(NODE_WAIT_S)
        cl.spread()
        cl.wait_web(RESET_S)
    if cond == "ours" and LAST.get("brute-force/plain") is not None:
        # the security agent counts failed logins over a sliding 10-min window of the app's logs: while the plain
        # slot's attack is in it, Ours must not run AT ALL (finaltest: Ours' brute-force slot saw it; finaltest2: the
        # loop came on for broken-deploy/ours 6 min after it, blocked the attacker for 30 min, and Ours' own
        # brute-force slot then met an attacker that was already blocked)
        ready_at = LAST["brute-force/plain"] + LOGIN_CLEAR_S
        if clock() < ready_at:
            ev(event="fault_wait", slot=sid, reason="plain attack still in the login window", wait_s=round(ready_at - clock()))
        while clock() < ready_at:
            sleep(POLL_S)
    if fault == "brute-force":
        blocks = cl.active_blocks()
        if isinstance(blocks, dict) and ATTACKER in blocks:
            raise RuntimeError(f"contaminated: {ATTACKER} already blocked before the attack (until {blocks[ATTACKER]})")
    ev(event="fault_slot_start", slot=sid, fault=fault, condition=cond)
    cl.loop("cluster" if cond == "ours" else "none")
    t_base = clock()
    while clock() < t_base + BASELINE_S:
        sleep(POLL_S)
    start = clock()
    LAST[fault] = start
    LAST[sid] = start
    ev(event="fault_start", slot=sid, fault=fault, condition=cond, state=cl.state(probe=False))
    box: dict = {}

    def injector():                      # in a thread: the leak calls take minutes, Ours may act meanwhile
        try:
            box["detail"] = cl.inject(fault, start)
        except Exception as e:           # noqa: BLE001
            box["error"] = f"{type(e).__name__}: {e}"[:300]
        ev(event="fault_injected", slot=sid, fault=fault, detail=box.get("detail"), error=box.get("error"))
    th = threading.Thread(target=injector, daemon=True)
    th.start()
    obs = Observer(fault, start)
    while clock() < start + OBSERVE_S or (obs.pending_confirm(clock()) and clock() < start + OBSERVE_S + CONFIRM_S):
        if "error" in box:
            break
        sleep(PROBE_S if fault == "brute-force" else POLL_S)
        obs.feed(clock(), cl.state(probe=fault == "brute-force" and obs.ttr is None and not th.is_alive()))
    th.join(timeout=RESET_S)
    if "error" in box:
        raise RuntimeError(f"injection failed: {box['error']}")
    detail = box.get("detail")
    ttr = obs.ttr if obs.ttr is not None and obs.ttr <= OBSERVE_S else None
    res = {"condition": cond, "fault": fault, "start": start, "ttr_s": None if ttr is None else round(ttr, 1),
           "recovered": ttr is not None, "detail": detail}
    if fault == "brute-force" and isinstance(detail, dict) and detail.get("logins"):
        # the attack must reach the app: most of its logins are 401s (a block takes >= 15 s to reach the pods)
        if detail.get("status_401", 0) < detail["logins"] / 2:
            res["contaminated"] = True
            ev(event="fault_contaminated", slot=sid, detail=detail)
    ev(event="fault_recovered" if ttr is not None else "fault_not_recovered", slot=sid, ttr_s=res["ttr_s"])
    cl.loop("none")
    cl.reset(fault, WEB_PODS, RESET_S)
    t_chk = clock()
    while clock() < t_chk + CHECK_S:
        sleep(POLL_S)
    healthy = deploy_ok(cl.state(probe=False))
    res["healthy_after"] = healthy
    ev(event="fault_slot_end", slot=sid, healthy=healthy)
    return res


class K8sCluster:
    """The real operations (in the driver Job: in-cluster ServiceAccount + the server's instance role)."""

    def __init__(self, planb, pilot):
        self.pb, self.pl = planb, pilot
        self.victim = None

    # ---- loop / load / web ----
    def loop(self, where):
        self.pl.loop_location(where)

    def loop_mode(self, mode, candidate):
        if mode == "autonomous":
            self.pl.loop_configure(int(time.time()), candidate)
        else:
            self.pl.loop_recommend(candidate)
        self.pb.wait_until(lambda: self._loop_ready(), 300)

    def _loop_ready(self):
        d = self.pb.k8s().AppsV1Api().read_namespaced_deployment("ai-manager-loop", "ai-manager")
        s = d.status
        return (s.observed_generation or 0) >= d.metadata.generation and (s.available_replicas or 0) >= 1 \
            and (s.updated_replicas or 0) >= 1

    def locust_steady(self, rps, stop_at):
        env = {"LOAD_SHAPE": "steady", "WAIT_MODE": "throughput", "BASE_USERS": str(rps), "PEAK_USERS": str(rps),
               "SHAPE_MINUTES": "600", "SPAWN_RATE": "50", "RECONNECT_EVERY": "20", "STOP_AT": str(int(stop_at))}
        self.pb.k8s().AppsV1Api().patch_namespaced_deployment("locust", "loadgen", {"spec": {"replicas": 1, "template": {
            "metadata": {"annotations": {"pilot/faults": str(int(time.time()))}},
            "spec": {"containers": [{"name": "locust", "env": [{"name": k, "value": v} for k, v in env.items()]}]}}}})
        self.pb.ev(event="locust", shape="steady", rps=rps, stop_at=self.pb.utc(stop_at))

    def web(self, image, pods):
        self.pb.web_patch(image=image, replicas=pods)

    def spread(self):
        """Restart web so the spread constraint places pods on the worker again (stop-node needs pods there)."""
        self.pb.k8s().AppsV1Api().patch_namespaced_deployment("web", "demo", {"spec": {"template": {"metadata": {
            "annotations": {"pilot/spread": str(int(time.time()))}}}}})

    def wait_web(self, timeout):
        return self.pb.wait_until(lambda: deploy_ok(self.state(probe=False)), timeout)

    def ensure_worker(self, timeout):
        """A Ready web worker. None requested -> request one at once (finaltest 2026-11-26: waiting first cost 10 min);
        one listed but joining (e.g. the ASG's replacement after stop-node) -> wait for it."""
        ids, _ = self.pb.web_worker_ids()
        if not ids:
            self.pl.ensure_one_web_worker()
            return
        self.pb.wait_until(lambda: self._worker_ready(), timeout)

    def _worker_ready(self):
        ids, _ = self.pb.web_worker_ids()
        v1 = self.pb.k8s().CoreV1Api()
        for iid in ids:
            try:
                n = v1.read_node(iid)
            except Exception:                                # noqa: BLE001 - not joined yet
                continue
            if any(x.type == "Ready" and x.status == "True" for x in n.status.conditions or []):
                return True
        return False

    # ---- state ----
    def state(self, probe=False) -> dict:
        c = self.pb.k8s()
        d = c.AppsV1Api().read_namespaced_deployment("web", "demo")
        s = d.status
        pods = c.CoreV1Api().list_namespaced_pod("demo", label_selector="app=web").items
        oom = sum(1 for p in pods for cs in (p.status.container_statuses or [])
                  if cs.last_state and cs.last_state.terminated and cs.last_state.terminated.reason == "OOMKilled")
        st = {"image": d.spec.template.spec.containers[0].image, "spec": d.spec.replicas,
              "available": s.available_replicas or 0, "updated": s.updated_replicas or 0,
              "stale": (s.observed_generation or 0) < d.metadata.generation, "oom": oom,
              "restarts": sum(cs.restart_count or 0 for p in pods for cs in (p.status.container_statuses or []))}
        if probe:
            import requests
            try:
                st["probe"] = requests.get("http://web.demo.svc/", headers={"X-Forwarded-For": ATTACKER}, timeout=3).status_code
            except Exception as e:                           # noqa: BLE001
                st["probe"] = type(e).__name__
        return st

    def active_blocks(self):
        try:
            from datetime import datetime, timezone

            from core.actions import active_blocks, read_blocklist
            return active_blocks(read_blocklist(), datetime.now(timezone.utc))
        except Exception as e:                               # noqa: BLE001
            return {"error": f"{type(e).__name__}: {str(e)[:120]}"}

    # ---- faults ----
    def can_stop_node(self) -> bool:
        ids, _ = self.pb.web_worker_ids()
        if not ids:
            return False
        import boto3
        from botocore.exceptions import ClientError
        try:
            boto3.client("ec2", region_name="ap-south-1").stop_instances(InstanceIds=ids[:1], DryRun=True)
        except ClientError as e:
            return e.response.get("Error", {}).get("Code") == "DryRunOperation"
        return False

    def inject(self, fault, start) -> dict:
        import requests
        if fault in ("broken-deploy", "memory-leak"):
            self.pb.web_patch(image=FAULT_IMAGE[fault])
            if fault == "broken-deploy":
                return {"image": FAULT_IMAGE[fault]}
            def rolled():
                st = self.state()
                return st["image"] == FAULT_IMAGE[fault] and deploy_ok({**st, "image": V11})
            self.pb.wait_until(rolled, 180)
            leaky, apps = FAULT_IMAGE[fault], self.pb.k8s().AppsV1Api()
            st0 = self.state()
            calls = ok = 0
            oom_pods_max, why = st0["oom"], "observation window ended"
            until = start + OBSERVE_S - 15                   # the leak lasts the window; reset restores v1.1
            while time.time() < until:
                img = apps.read_namespaced_deployment("web", "demo").spec.template.spec.containers[0].image
                if img != leaky:                             # rolled back (Ours) or changed: stop leaking at once
                    why = f"image changed to {img}"
                    break
                try:
                    ok += requests.get("http://web.demo.svc/leak", params={"mb": 20}, timeout=5).status_code == 200
                except Exception:                            # noqa: BLE001 - pod restarting
                    pass
                calls += 1
                if calls % 10 == 0:
                    oom_pods_max = max(oom_pods_max, self.state()["oom"])
                time.sleep(LEAK_EVERY_S)
            st1 = self.state()
            return {"image": leaky, "leak_calls": calls, "ok": ok, "stopped": why,
                    "oom_pods_max": max(oom_pods_max, st1["oom"]), "restarts": st1["restarts"] - st0["restarts"],
                    "oom_reached": max(oom_pods_max, st1["oom"]) > st0["oom"] or st1["restarts"] > st0["restarts"]}
        if fault == "brute-force":
            from concurrent.futures import ThreadPoolExecutor

            def one(i):
                try:
                    return requests.post("http://web.demo.svc/login", json={"username": "alice", "password": f"guess{i}"},
                                         headers={"X-Forwarded-For": ATTACKER}, timeout=5).status_code
                except Exception as e:                       # noqa: BLE001
                    return type(e).__name__
            with ThreadPoolExecutor(10) as pool:
                codes = list(pool.map(one, range(300)))
            return {"logins": len(codes), "status_401": codes.count(401)}
        if fault == "stop-node":
            import boto3
            v1 = self.pb.k8s().CoreV1Api()
            ids, _ = self.pb.web_worker_ids()
            on = {p.spec.node_name for p in v1.list_namespaced_pod("demo", label_selector="app=web").items}
            victim = next((i for i in ids if i in on), ids[0] if ids else None)
            if not victim:
                raise RuntimeError("no web worker to stop")
            boto3.client("ec2", region_name="ap-south-1").stop_instances(InstanceIds=[victim])
            self.victim = victim
            return {"instance_id": victim, "web_pods_on_it": sum(1 for p in v1.list_namespaced_pod(
                "demo", label_selector="app=web").items if p.spec.node_name == victim)}
        raise ValueError(fault)

    def reset(self, fault, pods, timeout):
        """faults.sh reset: v1.1 at `pods`, leftovers deleted; stop-node: stale Node objects removed (audited
        replace_node: on an instance the ASG already terminated it only deletes the Node object)."""
        self.pb.web_patch(image=V11, replicas=pods)
        v1 = self.pb.k8s().CoreV1Api()
        for p in v1.list_namespaced_pod("demo", label_selector="app=web").items:
            if p.status.phase in ("Succeeded", "Failed"):
                v1.delete_namespaced_pod(p.metadata.name, "demo")
        if fault == "stop-node":
            self.ensure_worker(NODE_WAIT_S)
            _, st = self.pb.web_worker_ids()
            for n in v1.list_node(label_selector="capstone/role=worker").items:
                ready = any(x.type == "Ready" and x.status == "True" for x in n.status.conditions or [])
                if not ready and n.metadata.name not in st["asg_instances"]:
                    self.pb.act("replace_node", {"instance_id": n.metadata.name})
            self.spread()
        self.wait_web(timeout)


if __name__ == "__main__":                                  # pilot.sh faults: the expected phase length
    import argparse
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["typical"])
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    configure(a.test, os.getenv("FAULT_SLOTS") or None, os.getenv("FAULT_OBSERVE_S") or None)
    print(typical_s())
