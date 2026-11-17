# Day 4 live tests: the agent loop in AUTONOMOUS mode (2026-11-17)

All numbers are measured from the loop's JSON lines (`day4_<x>.jsonl`, one pass every 30 s),
`day4_events.csv` (fault/setup times), the ASG activity log, Prometheus and the scenario-f probe.
Tools: `experiments/day4_live.sh`, `day4_summary.py`, `day4_peak_query.py`, `day4_block_probe.sh`,
`day4_block_report.py`.

## Setup

- web **v1.1** (blocklist + async `/health`), readiness timeout **3 s** (was 1 s), liveness 5 s × 6.
- No experiment pins: web may run on the server and on workers.
- One worker `i-09960e6f573b1c3f0` (ASG desired 1) labelled + tainted `capstone/loadgen=true:NoSchedule`,
  Locust pinned to it with a toleration. It is not counted as web capacity and `actions.py` refuses to
  remove/replace it. The agent could add one web worker (guardrail max 2 workers).
- Loop: `agents.loop --mode autonomous --allow-autonomous --interval 30`, run from the laptop. One
  scenario at a time, `faults.sh reset` (web v1.1 × 3) between scenarios. Light background load
  (Locust 30 users) during b–d.

## Results

Detection = first loop pass that reported the problem. Verify = the verifier's check 60 s after the
action (`worse=[]` means not worse). No action was ever reverted by the verifier.

| # | Fault (UTC) | Detection | Decision (action) | Executed | Verify | Recovery |
|---|---|---|---|---|---|---|
| a | Load ramp 40→520 users from 15:52:28 (≈25→272 req/s), then 50 users from 16:09:07 | p95 ≥ warning 15:56:54; > SLA 15:57:54 | scale_pods 3→4 (15:57:24), scale_nodes +1 (15:59:54), pods →6/7/8 (16:01:54, 16:04:23, 16:06:23); down: scale_pods 8→2 (16:19:52), scale_nodes −1 of the web worker (16:30:23) | all successful; 15 proposals refused by the 120 s cooldown | 7 checks, none worse | p95 above the SLA from 15:57:54 until the load dropped (16:09:23): **not met under the ramp** (see findings 1–2). Scale-down 13.5 min after the last scale-up; node removed 10.5 min after its last web pod left |
| b2 | broken-deploy (v2-broken) 16:49:24 | 16:49:33 (9 s), crash_loop | rollback | 16:49:33 pass: "rolled back to revision 24 (v1.1)" | not worse (p95 118→120 ms, 3/3) | old pods kept serving the whole time: 3/3 available, 0 5xx. Deployment back on v1.1 in < 20 s |
| b | broken-deploy, first run 16:40:52 | 16:41:09 (17 s) | rollback | success; **then a 2nd rollback (→ v2-broken) proposed at 16:41:40**, stopped only by the cooldown | not worse | fixed (finding 3) and re-run as b2 |
| c | memory-leak (v1-leaky + /leak) 16:58:02; first OOMKilled 16:58:40 | 16:58:45 (5 s after the first OOM) | rollback ("repeated OOM", image changed < 30 min) | 16:59:15 (3 pods OOMKilled by then) | not worse (p95 121→112 ms, 3/3) | v1.1 3/3 by 16:59:28 (48 s after the first OOM) |
| d | fill-disk (250 MiB into /data, limit 200 Mi) 17:02:59; kubelet evicted 17:04:14 | 17:04:38 (24 s after the eviction), evicted_disk_full | restart_pod of the evicted pod (= delete the stopped pod) | 17:04:38 | not worse (3/3) | the ReplicaSet had already replaced the pod: 3/3 available throughout |
| e | stop-node of the **web** worker `i-0e95…1b11` 17:14:08, under 290 users (≈166 req/s, 5 pods) | 17:14:59 (51 s), node_not_ready | replace_node | 17:15:29 (first proposal at 17:14:59 refused by the cooldown after the 17:13:29 scale-up): not drained (NotReady), terminated in ASG (desired unchanged), Node object deleted | flagged "only 4 of 5 pods available" (Prometheus lag; not auto-reverted) | **5/5 at 17:16:29 = 2 min 21 s** after the stop (Day 3 without the agent: 6 min 13 s). The ASG's own health check had launched the replacement at 17:15:22; only one replacement was launched |
| f | brute-force: 300 failed logins, X-Forwarded-For 198.51.100.77, 17:22:14–17:22:17 | 17:22:38 (first pass after the attack) | block_ip 198.51.100.77, ttl 30 min | ConfigMap `web-blocklist` created 17:22:43, expiry 17:52:42 | not worse | attacker: first 403 17:22:58 (19 s after the pass started); 403 on every request from 17:24:05; allowed again 17:52:43 (1 s after the expiry). Other client: 200 on all 820 probe requests |

### Scenario a in numbers

| time | req/s | p95 | pods (spec) | action |
|---|---|---|---|---|
| 15:57:24 | 122.4 | 282 ms | 3 | scale_pods 3→4 |
| 15:59:54 | 162.0 | 498 ms | 4 | scale_nodes +1 (ASG 1→2; worker `i-0674…` launched 16:00:08) |
| 16:01:54 | 183.9 | 733 ms | 4 | scale_pods 4→6 (both new pods on the new worker) |
| 16:04:23 | 216.7 | 962 ms | 6 | scale_pods 6→7 |
| 16:06:23 | 244.7 | 1123 ms | 7 | scale_pods 7→8 (= plannable maximum: server 4 + worker 4) |
| 16:08:24 | 272.1 | 1227 ms | 8 | wait (planned capacity covers demand) |
| 16:19:52 | 38.6 | 113 ms | 8 | scale_pods 8→2 (10-min peak 64.5 req/s needs 2) |
| 16:30:23 | 37.8 | 150 ms | 2 | scale_nodes −1 `i-0674…` (no web pods for 10 min, CPU < 8 %) |

Per node over the peak (16:06:30–16:08:30, Prometheus):

| node | web pods | req/s | p95 | node CPU busy |
|---|---|---|---|---|
| server | 4 | 215 (82 %) | 1.20 s | 0.98 |
| new worker | 4 | 47 (18 %) | 0.14 s | 0.47 |

### Scenario f: ConfigMap propagation (measured, not assumed)

The probe read `/etc/blocklist/blocked.json` in every pod every ~14 s (ConfigMap created 17:22:43):

| pod | file with the IP first seen | delay after the ConfigMap was created |
|---|---|---|
| web-…-rgz6p | 17:22:58 | ≤ 15 s |
| web-…-qbgpt | 17:23:52 | 56–69 s |
| web-…-vdpvl | 17:24:05 | 69–82 s |

Until every pod had the file, the attacker still got 200 from the others (181 of 820 samples were
200, all before 17:24:05 or after the expiry). Expiry needs no propagation: the app compares the
expiry time itself, so the block ended 1 s after 17:52:42. The agent kept proposing block_ip while
the 10-min login window still held the attack; actions.py refused all 19 with "already blocked".

## Findings

1. **Connection-level load balancing (scenario a).** The Service balances connections, not
   requests, and Locust users keep one keep-alive connection each. Connections opened before the
   worker pods existed stayed on the 4 server pods: at the peak the server took 82 % of the traffic
   (CPU 0.98, p95 1.2 s) while the new worker's 4 pods took 18 % (p95 0.14 s). Scaling out added
   capacity that the existing traffic could not use, so p95 stayed above the SLA until the load
   dropped. After a Locust restart (fresh connections, 50 users) the split was 66 / 34 with per-pod
   rates 2.4–8.4 req/s (few connections). Service settings are default (no session affinity, no
   topology hints). Real browsers behave the same way; this matters for the Day 8 comparison.
2. **The 120 s cooldown slows a fast ramp.** 15 scale proposals in scenario a were refused by the
   cooldown; the steps from 4 to 8 pods took 6.5 min. This is the guardrail working as configured,
   but it limits how fast the system can follow a steep ramp.
3. **Second rollback (fixed).** Run b: 31 s after a successful rollback the recovery agent proposed
   another rollback, because the broken pod's CrashLoop finding was still open and the rollback itself
   counted as "image changed recently". It would have restored v2-broken; only the cooldown stopped
   it. Fix: a pod failure only justifies rollback/restart if the pod belongs to the current
   ReplicaSet (`recovery.of_old_revision`). Re-run b2: one rollback, then wait.
4. **Verifier would have undone scale-ups (fixed before the runs).** It reverted any scale_pods that
   looked worse 60 s later; under a rising ramp that would remove the pods it had just added. Now only
   a scale-down is reverted. In the runs: 0 reverts.
5. **Load-generator node looked idle (fixed during f).** With Locust at 0 between scenarios the cost
   agent proposed removing Locust's worker; actions.py refused it every time (load-generator guard).
   The cost agent now skips that node itself.
6. **Wording (fixed).** The node scale-up reason said "needs 4 pods, more than the 4 the nodes can
   run" while the real target was 5 (+1 because p95 was above the warning level under real load).
7. **Stale findings cause repeated proposals.** d: a second cleanup of the already-deleted evicted
   pod; e: replace_node proposed again after it ran. All were refused (cooldown / pod not found) and
   are harmless, but they add audit rows.
8. **block_ip trusts X-Forwarded-For.** The app takes the source IP from X-Forwarded-For when
   present; with NodePort and `externalTrafficPolicy: Cluster` the TCP peer is a node address, not
   the client. So block_ip stops a client that reports a stable address (like `faults.sh`) but is
   not a defence against one that changes the header. Noted, not changed.
9. **ConfigMap propagation is 15–82 s per pod** (above). A block is complete only when the slowest
   pod has the file.

## Known limitation: block_ip trusts X-Forwarded-For

The app takes the client address from `X-Forwarded-For` when present, else from the TCP peer.
Behind a NodePort with `externalTrafficPolicy: Cluster` the TCP peer is a node address (SNAT),
not the client, and `X-Forwarded-For` is set by the client itself. So block_ip works against a
client that reports a stable address (as `faults.sh brute-force` does) but an attacker can evade
it by changing the header, or get another address blocked by sending it. A real deployment needs
an L7 load balancer / ingress that sets `X-Forwarded-For` itself (and strips client-sent values),
and the app should trust the header only from that proxy. Not changed in this project.

## Re-run a2 (2026-11-18): reconnecting Locust + asymmetric cooldowns

Fixes after the findings above: Locust users open a new connection every 20 requests
(`RECONNECT_EVERY=20`; local check: 10 users, 288 requests over 20 connections vs 10 without);
cooldowns are asymmetric (pods up 45 s, pods down 240 s, node +1 120 s, recovery 120 s, each
counted separately, `core/cooldown.py`); a node is requested first and the server is filled while
it joins; an action executed for a finding is not proposed again within its cooldown window.
Same ramp as run 1 (40 -> 520 users in 16 min, then 50 users), loop autonomous 26 min
(`day4_a2.jsonl`). Ramp phase = the first 35 passes of each run:

| | run 1 (Day 4) | a2 |
|---|---|---|
| first scale-up -> 8 pods | 15:57:24 -> 16:06:23 = **9.0 min** | 20:30:18 -> 20:36:18 = **6.0 min** |
| node +1 requested | 15:59:54 (refused 4x by the shared cooldown first) | 20:30:48 (first proposal) |
| scale actions executed / refused by cooldown | 5 / 13 | 6 / 1 |
| passes with p95 > 300 ms | 24 of 35 | 5 of 35 |
| max p95 (loop) | 1308 ms | 366 ms |
| max demand (loop, 1-min rate) | 272.1 req/s | 349.4 req/s |

Per node at the peak (Prometheus; run 1 16:06:30-16:08:30, a2 20:38:30-20:41:30):

| | server req/s (share) | worker req/s (share) | p95 server / worker | server / worker CPU busy |
|---|---|---|---|---|
| run 1 | 215 (82 %) | 47 (18 %) | 1.20 s / 0.14 s | 0.98 / 0.47 |
| a2 | 168 (51 %) | 163 (49 %) | 0.29 s / 0.24 s | 0.97 / 0.93 |

With connections re-opened every 20 requests the Service spread the load evenly and both nodes'
capacity was used. In a2 the 8 pods ran at their limit at the end of the ramp (p95 > 300 ms in
the last 3 ramp passes at ~330-349 req/s), the plannable maximum (server 4 + one worker 4). Scale
down was not part of the 26-min re-run (run 1 showed it). A production system would use a
per-request (L7) balancer instead of relying on clients reconnecting.

## Cost of the test session (derived)

ASG activity log: Locust worker 15:46:29–18:00:19, scenario-a web worker 16:00:08–16:30:49,
scenario-e worker 17:11:14–17:15:42 and its replacement 17:15:22–17:20:06 ≈ 2.9 worker-hours.
At 0.09229 $/h per worker (Pricing API: c7i-flex.large 0.08479 + public IPv4 0.005 + 20 GB gp3)
that is ≈ $0.27, on top of the server.

## End state (verified 18:01Z)

ASG `capstone-workers` 0/0/2 with 0 instances; only the server instance and its 30 GB volume; one
k3s node, no loadgen taint/label; web v1.1 × 3, no nodeSelector; Locust and cycler at 0 with the
test nodeSelector/toleration removed; no loop or probe running; one Prometheus port-forward.
The `web-blocklist` ConfigMap keeps the expired entry (ignored by the app, pruned on the next write).
