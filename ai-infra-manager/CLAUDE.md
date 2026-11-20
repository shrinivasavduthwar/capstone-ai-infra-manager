# ai-infra-manager — Autonomous Multi-Agent Cloud Infrastructure Manager

The main capstone system. It manages the `target-app` running on AWS EC2 + k3s.
Core loop: **Observe → Understand → Predict → Decide → Act → Verify → Explain**.
Shared names are in `../CLAUDE.md`.

## Structure

```
core/       config.py, db.py, metrics.py, actions.py
agents/     monitoring, failure, recovery, cost, security, decision, loop (LangGraph)
ml/         forecast (LSTM + baselines), anomaly (Isolation Forest), twin, rl (PPO), models/
backend/    main.py (FastAPI), auth.py (JWT), llm.py (text → JSON tasks)
frontend/   React + Vite: Login, Overview, Decisions, Security, Experiments
experiments/ locustfile, baselines (threshold, HPA, AWS Auto Scaling), run, analyze, results/
```

## Stack

Python 3.11+, FastAPI, SQLAlchemy + PostgreSQL, kubernetes client, boto3, requests
(Prometheus HTTP API), LangGraph, PyTorch, scikit-learn, Gymnasium, Stable-Baselines3,
React + Vite + Recharts, Locust.

## Hard rules

1. **Only `core/actions.py` changes infrastructure.** Agents, ML, backend and LLM never
   call the Kubernetes or AWS write APIs directly.
2. Allowed actions only (7): `scale_pods`, `restart_pod`, `rollback`, `scale_nodes`,
   `replace_node`, `block_ip`, `wait`. `replace_node` was added on Day 3 because "replace
   unhealthy nodes" is in the original project scope; `block_ip` on Day 4 as the response
   to a confirmed brute-force (security agent).
3. Guardrails (from config): pods 1–10, worker nodes 0–2, 120 s cooldown, mode
   `manual | recommend | autonomous`, security veto. Scale-down of a node = drain first,
   then terminate that instance in the ASG with desired capacity decremented
   (`scale_nodes delta=-1`, optional `instance_id` so the right worker is removed).
   `replace_node(instance_id)` = drain if still Ready, terminate that exact instance in
   the ASG **without** decrementing desired (the ASG launches a replacement), delete the
   stale Node object. Only instances of `capstone-workers` are accepted (never the server),
   and never the **load-generator worker** (label + NoSchedule taint `capstone/loadgen=true`,
   runs only Locust during tests): scale_nodes -1 / replace_node on it are rejected and it is
   not counted as web capacity (`workers_ready` = web-usable workers). While an ASG worker is
   requested but not Ready (`workers_joining`), the decision agent waits instead of adding another.
   `block_ip(ip, ttl_minutes)` = write the ConfigMap `demo/web-blocklist`
   (`{"entries": {ip: expiry}}`), read by target-app **v1.1** (403 for that source IP;
   `/health` and `/metrics` never blocked). Guardrails: valid IP; never private, loopback,
   link-local, CGNAT, cluster/VPC ranges, the operator's ranges (config + live `capstone-sg`
   ingress) or our instances' public IPs; TTL 1–60 min; max 20 active entries; not already
   blocked; own 30 s cooldown (does not count toward, or wait for, the 120 s capacity
   cooldown). Auto-expiry: the app ignores expired entries; every write prunes them.
   Documentation ranges (198.51.100.0/24, used by `faults.sh brute-force`) are blockable,
   so `ipaddress.is_private` is NOT used.
4. Every action is logged to PostgreSQL and to the S3 audit bucket.
5. Every action is verified: wait 60 s, re-read metrics, roll back if worse.
6. The LLM only returns JSON matching a Pydantic schema. It never executes anything.
7. Explanations are built from real data only. Never invent numbers.
8. Every module gets a small runnable check (`python -m ...` or pytest).

## Data contracts (Pydantic, in core/)

```python
AgentReport:  agent, status ("normal"|"warning"|"critical"), findings: dict,
              proposed_action: dict | None, confidence: float, ts
Decision:     action, params: dict, reasons: list[str], simulated: dict | None,
              policy ("rules"|"rl"|"hybrid"), mode, ts
ActionResult: action_id, action, params, status, verified: bool,
              before: dict, after: dict, ts
```

## Database tables

`users`, `metrics`, `agent_reports`, `decisions`, `actions`, `experiments`

## Agents

| Agent | Responsibility |
|---|---|
| monitoring | CPU, memory, disk, network, request rate, p95 latency, replicas, restarts, login failures + forecast + anomaly score |
| failure | CrashLoopBackOff, OOMKilled, node NotReady, disk full / eviction, high latency |
| recovery | Proposes restart, rollback, replace node, add replicas |
| cost | Over-provisioned replicas, idle worker nodes, unattached EBS volumes, S3 storage, real EC2 hourly prices |
| security | Open SG rules (0.0.0.0/0), IAM policies with "*", public S3, root pods, missing limits, brute-force logins (proposes block_ip), Trivy image scan, vetoes |
| decision | Builds candidate actions, scores them (rules / RL / hybrid), checks twin, applies security veto, writes reasons |

`agents/loop.py`: LangGraph graph run every 30 s:
collect → monitoring → failure / cost / security → recovery → decision → execute → verify → log.

## Key PromQL (namespace demo, deployment web)

- CPU utilisation: `sum(rate(container_cpu_usage_seconds_total{namespace="demo",pod=~"web-.*",container!=""}[1m])) / sum(kube_pod_container_resource_requests{namespace="demo",pod=~"web-.*",resource="cpu"})`
- Memory: `sum(container_memory_working_set_bytes{namespace="demo",pod=~"web-.*",container!=""})`
- Request rate: `sum(rate(http_requests_total{namespace="demo"}[1m]))`
- p95 latency: `histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[1m])) by (le))`
- Network: `sum(rate(container_network_transmit_bytes_total{namespace="demo",pod=~"web-.*"}[1m]))` (+ receive)
- Disk: `container_fs_usage_bytes` returns **no data on k3s/containerd** (checked 2026-11-14).
  Use instead:
  - per-pod `/data` usage (emptyDir, limit 200Mi): kubelet stats via the API server,
    `GET /api/v1/nodes/<node>/proxy/stats/summary` → `pods[].volume[name=="data"].usedBytes`
    (also `pods[]."ephemeral-storage".usedBytes`)
  - node disk: `1 - node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"} / node_filesystem_size_bytes{mountpoint="/",fstype!="rootfs"}`
- Replicas: `kube_deployment_status_replicas_available{namespace="demo",deployment="web"}`
- Restarts: `sum(kube_pod_container_status_restarts_total{namespace="demo"})`
- Login failures: `sum by (source_ip) (rate(login_failures_total{namespace="demo"}[1m]))`

All queries above except the disk one were checked against the live cluster on 2026-11-14.

Measured with `faults.sh` on 2026-11-14 (use these when building the failure/security agents):
- **kill-pod does not increase restarts**: a deleted pod is replaced by a *new* pod.
  Detect it via `min_over_time(kube_deployment_status_replicas_available[...])` dropping
  below `spec.replicas`, or `kube_pod_created` (new pod in the last N minutes).
  Restarts only rise for crashes/OOMKilled inside an existing pod.
- **Login counters reset when pods are replaced** (they live in each pod).
  `increase()` / `rate()` miss whatever happened before a new pod's first scrape: after a
  reset, 600 sent failures showed as `increase(...[10m]) ≈ 159`. Treat brute-force numbers
  as a lower bound; the app's JSON login log lines are the exact record.
- Brute-force (300 failures in ~9 s) gave `rate(login_failures_total[1m]) ≈ 0.16/s` per
  source_ip 30 s later (smoothed over the 1-minute window).
A new ServiceMonitor takes ~1-2 minutes before Prometheus scrapes it.

## Forecasting target (decided Day 2)

Forecast **demand**, not per-pod utilisation: total CPU cores used by `web`
(`sum(rate(container_cpu_usage_seconds_total{namespace="demo",pod=~"web-.*",container!=""}[1m]))`)
and request rate. Replicas change during collection (cycler) and during operation,
so per-pod utilisation jumps whenever the pod count changes even if demand does not.
Utilisation = forecast cores / (replicas × 0.2 cores request) is derived afterwards.

## Training data collection (Day 2)

- In-cluster, runs without the laptop: `experiments/collection.sh start|pause|resume|stop|status`.
- Locust (`experiments/locustfile.py`, shape `mixed_night`, seed 42, 5–60 users) hits
  `web.demo.svc.cluster.local`. Segment changes are JSON lines in the Locust pod log.
- Replica cycler (`experiments/cycler.py`) sets `demo/web` to 2–6 replicas every 30–60 min.
  Its ServiceAccount can only get/patch `deployments/scale` of `demo/web` and read
  `loadgen/cycler-control`. **Pause it before any manual or manager scaling test.**
- `experiments/results/collection_log.csv` has every start/pause/resume/stop (UTC).
  Exclude paused windows from training data. Run 1 started 2026-11-14T18:59:00Z.
- Single node (2 vCPU): 6 web replicas + Locust + monitoring request 1850m of 2000m CPU.

## Load runs that do not need the laptop (Day 3)

- `experiments/run_incluster.sh start|status|collect` runs `experiments/orchestrator.py` as a
  Job on the worker (capacity test, then `mixed_overload` + cycler). Results: pod log,
  ConfigMap `loadgen/capacity-results`, and `s3://<audit bucket>/experiments/<run>/` via
  write-only pre-signed URLs (6 h). The Job always ends with Locust/cycler at 0 and web at 3,
  also when deleted (SIGTERM). `experiments/finish_overload.sh` collects, exports, reports
  and restores the cluster.
- Night mode: `RUN=night2 ./experiments/run_incluster.sh start night [--test]` runs Locust
  `mixed_night2`: a fixed seeded schedule, strictly alternating normal (15–150 users, below
  2-pod capacity) and overload segments (peaks 1.0–1.5× server capacity), ~60/40 by time,
  every spike complete (`python experiments/check_night2.py` in the Locust image checks it).
  The orchestrator logs demo Events (`k8s_event`) every minute and saves partial results
  every 30 min; Locust logs `traffic` (requests/failures per minute). **Fail-safe without
  the Job:** Locust and the cycler get `STOP_AT` (end + 10 min): Locust then runs 0 users,
  the cycler sets web to 3 and idles. Hard stop: Job `activeDeadlineSeconds` 12 h.
  safe_state and `finish_overload.sh` clear `STOP_AT` afterwards.
- During these runs web is pinned to the server and Locust to a worker
  (`experiments/overload.sh isolate|unisolate`), so the load generator never steals app CPU.
- The laptop IP changes often (Wi-Fi / hotspot): `./setup.sh network --range24 --add` keeps
  home and hotspot ranges.

## Measured capacity (run overload1, 2026-11-15)

In-cluster step test (`experiments/results/capacity.csv`): web pinned to the server
(m7i-flex.large, 2 vCPU), Locust on a worker. Users +1 step every 75 s, stopped after
p95 > 300 ms twice in a row (every step ended on that SLA rule).

| web pods | max req/s within SLA | req/s per pod | web CPU cores | server CPU busy |
|---|---|---|---|---|
| 1 | 44.8 | 44.8 | 0.48 | 0.32 |
| 2 | 105.9 | 52.9 | 0.82 | 0.58 |
| 3 | 157.3 | 52.4 | 1.46 | 0.82 |
| 4 | 225.8 | 56.5 | 1.51 | 0.99 (saturated) |

- **≈52 req/s per pod within the 300 ms SLA** (1 pod: 45, held back by its 500m CPU limit).
- **The server saturates at 4 pods ≈ 226 req/s**: web CPU stops growing (1.46 → 1.51 cores)
  because the rest of the 2 vCPU goes to k3s + monitoring. More pods on the server do not
  add capacity beyond that; **only node scaling (workers) helps**.
- Locust needs ≈ 1.59 users per req/s (`overload_plan` event); it used at most 0.25 cores.
- A pod at the SLA limit uses ≈ 2× its 200m CPU request, so `cpu_util` (vs request) of
  ~2.0 means "at capacity", not 1.0.
- Recommended Day 8 peaks (derived from the table, not yet run):
  Group A (pod scaling) ≈ 200 req/s (~320 users): above 3-pod capacity, below server
  saturation, so adding pods can meet it. Group B / bonus ≈ 300 req/s (~480 users):
  ≈ 1.3× server capacity, so only a worker node can meet it.
- **overload1 data (`ml/data/collection_overload1.csv`) was collected with the OLD probe
  settings** (liveness and readiness timeoutSeconds = default 1 s, liveness 3 × 10 s). Under
  overload the liveness probe killed busy pods: 58 restarts, CrashLoopBackOff, 0 ready pods for
  255 s. Restart windows are a probe artefact. Evidence and the change are in
  `experiments/results/overload1_restarts.md`.
- p95 values are capped at 5 s (largest finite latency bucket); a 5.000 means "≥ 5 s".
- Web sends ≈ 29 KB per request (37 GB in overload1). A worker in another AZ than the server
  (ap-south-1a) pays regional transfer ($0.010/GB each way, Pricing API); overload1's worker
  was in ap-south-1c. **Since 2026-11-15 the ASG is pinned to the server's subnet (1a) for
  the rest of the project** (`setup.sh workers`); the 3 subnets come back only at teardown.
- Probes changed after overload1 (liveness 5 s × 6, readiness 1 s × 3); night2 onwards uses
  the new settings.

## Night 2 (2026-11-15 17:24Z – 2026-11-16 04:24Z, 11 h)

`experiments/results/night2_summary.md`, data `ml/data/collection_night2.csv` (2641 rows, 0 gaps).
mixed_night2 60/40 normal/overload, web pinned to the server. 3.68 M requests, 165 failures;
p95 > 300 ms 16.9% of the time (111.5 min); **0 restarts** (overload1: 58 restarts and 255 s
with 0 ready pods, old liveness) - the liveness fix worked. Readiness (1 s timeout, same in
overload1 and night2) still dropped ALL pods from the Service during spikes: 960 s in total
with 0 ready pods, longest 165 s.

## Day 4: cost, security, decision agents and the loop

- **Run:** `python -m agents.loop --mode recommend [--minutes N] [--out file.jsonl]` (one pass ~20 s
  live, every 30 s). `python -m agents.cost` / `agents.security` print one report each.
  Autonomous without `--dry-run` needs `--allow-autonomous`, and only after the user confirms.
- **cost.py:** Pricing API prices cached in `.cache/prices.json` (24 h). Reports the current
  $/h (instances + public IPv4 + gp3), cross-AZ workers, unattached volumes, idle EIPs and the
  S3 audit bucket size. Over-provisioned = 10 min peak demand needs >= 2 fewer pods than the
  spec, with p95 below the warning level -> scale_pods down to that count (floor 2). Idle
  worker = in the ASG, > 10 min old, no web pods and CPU < 20 % for 10 min, and **no loadgen
  pods** (Locust's worker is never idle) -> scale_nodes -1 for that instance.
- **security.py:** IAM checks cover the EC2 role and every IAM user (live: `shrinivas-admin`
  has AdministratorAccess = the only critical finding). Account-level S3 Block Public Access
  is not configured (warning). Brute-force = >= 30 failures in 10 min in the app's login logs
  AND a failure ratio >= 50% (Locust's typos from its pod IP are ~5%, measured 111 / 2279).
  Prometheus counts are a lower bound. Trivy runs as `aquasec/trivy:0.76.2` in Docker,
  cached by digest in `.cache/trivy/`. **web:v1 = verdict warn** (0 CRITICAL, Debian 13.7 not
  EOSL, 2 fixable HIGH out of 215). Vetoes: an image with verdict "block" (EOSL or fixable
  CRITICAL) may not be scaled up (rollback instead), and nothing may roll back to one.
- **decision.py (rules):** priority block_ip > rollback/replace_node/restart_pod > scale up >
  cost scale-down > wait. needed_pods = ceil(demand / 36.4). Beyond the server's 4 pods it
  proposes scale_nodes +1, or waits if web is pinned to the server (experiments). It never
  scales on CPU alone. Scale-up needs 2 passes unless p95 > SLA. No scale-down within 10 min
  of a scale-up or while demand rises. The veto is applied last. Reasons give demand, p95,
  needed vs plannable pods, $/h delta and disruption; forecast/twin are reported as "not
  available" (Days 5–6); rl/hybrid fall back to rules (Day 7).
- **loop.py** is the only agent file that imports `core.actions`, and only `execute` /
  `get_state` (tested). Verify after 60 s: a scale_pods **down** that clearly worsened things
  is reverted by the verifier (status `rolled_back`). A scale-up that looks worse (load still
  rising, pods starting) is never reverted (removing capacity cannot help; fixed 2026-11-17
  before the live tests). Other actions are flagged for a human.
- `pods_per_worker = 4` is an ASSUMPTION until measured on Day 8.
- target-app **v1.1** built and tested locally (blocklist + async `/health`), pushed
  2026-11-15 (`shrinivas02/web:v1.1` = `sha256:eee53af7…dee7f1a5`), **not deployed**; v1 on the
  Hub is unchanged (`sha256:3c7cb83f…82df9`, what the cluster runs). Rollout: `target-app/web-v1.1-patch.yaml`.
  Async alone does not keep `/health` fast under CPU overload (GIL), measured.
- Crash-loop detection time varies 12–40 s.
- **Shadow run (2026-11-15 18:01–19:01Z, recommend, against night2):** 121 passes, 0 collector
  errors, 90 wait + 31 scale_pods recommendations, nothing executed, no idle-worker proposal
  for Locust's worker. Under overload spikes `replicas_available` often fell to 0 (readiness
  1 s timeout on the pinned, saturated server). Report: `experiments/results/shadow_night2_report.md`.
- The loop prints `loop start pid=... until=...` and `loop stop ... reason=...`; it never
  starts a pass after the `--minutes` limit. To wait for a run, use `kill -0 <pid>`, not
  `pgrep -f 'agents.loop ...'` (that pattern also matches the waiting shell itself).

## Fixes after Day 4 (2026-11-18)

- **Connection balancing:** a Kubernetes Service balances CONNECTIONS (kube-proxy picks a pod per
  connection), not requests. Locust users now reconnect every `RECONNECT_EVERY` requests
  (default 20) so new pods get traffic. Re-run a2: per-node split 51/49 (run 1: 82/18), p95 above
  the SLA in 5 of 35 ramp passes (run 1: 24). **Production would use a per-request (L7) load
  balancer / ingress** (it also sets X-Forwarded-For, which block_ip needs; see day4_live.md).
- **Cooldowns are asymmetric** (`core/cooldown.py`): pods up 45 s (since the last scale_pods),
  pods down and node -1 240 s (since any capacity change), node +1 120 s (since the last
  scale_nodes), recovery actions 120 s among themselves, block_ip 30 s. Scaling and recovery no
  longer wait for each other. Scale-ups go straight to the target; beyond the nodes' capacity the
  worker is requested first and the server filled while it joins.
- **No repeats:** the decision agent skips a proposal already EXECUTED for the same finding
  (action + params + finding) within its cooldown window (block_ip: its TTL).

## Day 5: forecasting and anomaly detection (2026-11-18)

Results: `experiments/results/day5_ml.md`. Models are git-ignored (`ml/models/*`); rebuild with
`python -m ml.forecast train` and `python -m ml.anomaly export && python -m ml.anomaly train`.
- `ml/dataset.py`: the three collection runs labelled normal / overload_spike (Locust segments),
  saturated (served load, not offered); splits train (night1, overload1, night2 < 20:00),
  val (night2 20:00-22:00), test (night2 22:00-04:24).
- `ml/forecast.py` (ARCHIVED, Night 2): LSTM v2 predicts the change from the current value (v1
  predicted absolute values and lost to last-value). On Night 2's random spikes early warning is
  weak (see day5_ml.md case 2). No longer used live; see "Live forecaster" under Night 3.
- `ml/anomaly.py`: Isolation Forest v2 + a range check learned from clean data; the range check
  does the detecting. Anomaly score is evidence in reasons only; it never triggers an action.
- torch is the CPU-only wheel 2.15.0+cpu (reinstalled 2026-11-18: venv 5.7 GB -> 1.4 GB; Day 5 results
  unchanged). Install: `uv pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0`.

## Day 6: digital twin (2026-11-18)

Results: `experiments/results/day6.md`. `ml/twin.py`: `measure` (read-only: audit DB + Prometheus ->
`day6_delays.json`, `day6_day4_pods.csv`), `fit` (queueing vs HistGradientBoosting, train/val/test
fixed in the docstring; queueing chosen on val, test once -> `ml/models/twin.json`, git-ignored),
`replay` (Day 4 actions, predicted vs measured), `demo`. Delays: pod Ready 4.3 s server / 7.4 s worker,
node Ready 45 s after scale_nodes +1 (medians). Steady-state accurate (Night 3 test 3 ms MAE, Night 2
SLA F1 0.86) but **optimistic during fast ramps** (a2: 0 of 5 SLA passes predicted). The decision agent
adds a what-if reason line and `Decision.simulated`; the twin never changes the choice.
`ml/rl.py`: Gymnasium env on the twin (30 s steps, one compressed day per episode, same delays /
guardrails / cooldowns), PPO (SB3, CPU, `python -m ml.rl train|select|eval val|test|night4`; models
git-ignored). Train = Night 3 days 1-7 + Night 2 < 20:00, val = days 8-9 + Night 2 20-22, test once =
days 10-11 + Night 2 22-04:24; Night 4 eval: part of `ml/night4_eval.py` (below). Result: PPO
cheapest (test worker $ -46 % vs rules) but more SLA violation on random spikes (10 vs 3 min; 27 at
capacity x0.8); not better than the rules overall. Do not run pure PPO live.
`backend/llm.py` (read-only LLM features): provider by `LLM_PROVIDER` (provider[:model]; since Day 6 v2 default
`groq:qwen/qwen3.8-27b`, fallback `LLM_FALLBACK_PROVIDER=gemini` (`gemini-3.5-flash-lite`), anthropic `claude-haiku-5-5`, offline). Keys only from .env, never printed;
`redact()` on every prompt/log; pacing 4.5 s, backoff on 429/5xx, usage log `.cache/llm_usage.jsonl`.
Plans need confirmation and are never applied; Q&A / summaries pass a grounding check (cited ids and every
number must be in the records) or fall back to the records' own text. `python -m backend.llm check|eval|demo`.

## Day 6 v2 (2026-11-19, laptop only; everything chosen on validation)

- Twin v2 (`TwinSim(transient=...)`, `python -m ml.twin fit_v2`, `ml/models/twin_v2.json`): connection-level
  balancing (lifetime from the loadgen config), ramp term k 3, 1-min window lag; calibrated on Day 4 run a,
  a2 MAE 45.8 -> 26.4 ms but still 0/5 a2 breaches predicted. v1 kept; decision what-ifs still use v1.
- Rules v2 (`agents/rules_v2.py`, params `ml/models/rules_v2.json`): full pods per Ready node, node at 60 % of
  the server's planned capacity (projection / forecast), worker removal after 10 min < 50 %, SLA safety.
  **Chosen for Day 7 by the fixed rule** (val: same SLA minutes as AWS-like, worker $ 0.245 vs 0.268).
- RL v2 (`ml/rl2.py`, MaskablePPO, sb3-contrib): PPO v2 and hybrid are as robust as AWS-like in the twin but
  never scale in (worker always on) -> not cheaper. Use them in shadow mode only.
- SLA-penalty sweep (`python -m ml.rl2 sweep_train|sweep_eval`, X = 1/2/5/10/25 worker-hours per SLA minute,
  2 seeds, 1M steps): the fixed rule picked **hybrid X=1 seed 0** on validation ($0.239 vs rules v2 $0.245, same
  SLA minutes; the other seed $0.289). `rl2.all_policies()` adds it from `day6v2_sweep_val.json`, so Night 4
  compares it with rules v2. Rules v2 stays the live default unless hybrid_p1 also wins on Night 4.
- Groq models for the key: gpt-oss-120b / 20b, qwen3.8-27b (llama-3.3-70b is not available).
  8000 tokens/min free tier; limiter budgets 6000.
- **Night 4 final held-out evaluation (run ONCE, after Night 4 is finished and collected):**
  `RUN=night4 ./experiments/run_incluster.sh status`, then `RUN=night4 ./experiments/finish_overload.sh`
  (cluster: user's go-ahead), then `python -m ml.night4_eval` (frozen forecasters on the measured Night 4
  rate + all policies on the Night 4 trace in twin v2 k 1.0 / 0.8 and twin v1, + the Day 6 v1
  `ml.rl eval night4`). It refuses to run twice; `--check` runs the same code on Night 3 val only.

## Day 7: live integration (2026-11-19)

- **Live policy = `hybrid_p1`** (setting `decision_policy`, CLI `--policy`; `rules_v2` one setting away, `rules` =
  Day 4 capacity model). `agents/policy_v2.py`: rules v2 + live forecast own scale-up (forecast-driven ones are
  flagged `proactive`, trigger `forecast`), twin safety override (pods to full, else a worker), PPO
  (`ml/models/rl_hybrid_p1_seed0.zip`, setting `hybrid_model`) owns worker removal only when the training mask
  allows it. Missing / failing PPO -> rules v2 decides scale-down and the reasons say so. The live observation
  equals `rl2.Features` (parity test). With a v2 policy the cost agent's scale-down proposals are recorded, not
  used. The load-generator worker is never counted as a web worker. The cooldown check moved to
  `core/cooldown.py` (`cooldown_for`, `in_cooldown_fn`, read-only) so agents never import core.actions.
- **Latency:** every loop node is timed (`timings`, decision = `timings.decision`); first live pass (idle
  cluster, recommend): decision 15 ms, pass 20.0 s (collect 19.4 s: Prometheus + K8s + AWS reads).
- **Recorded for replay:** each pass writes a `loop_passes` row (full summary JSON + timings) and a `metrics` row.
- **Backend API** `backend/main.py` (`python -m backend.main`, port 8000; read-only, never imports core.actions):
  JWT login (`backend/auth.py`, users via `python -m backend.auth add-user <name> --role admin`, password from
  `$NEW_PASSWORD` or a prompt; `JWT_SECRET` >= 32 chars in .env, else a random per-process secret), REST for
  overview / metrics / passes (agent steps) / decisions / actions (audit, pending) / forecast / agents / security /
  failures / latency / experiments / replay / policy, `POST /api/llm/why|plan` (plan never applied), WebSocket
  `/ws/events?token=` pushing metrics, pass, decision, action, action_update, agent_report (`since_minutes` backfill).
- **Live autonomous test (2026-11-19 19:39Z - 11-20 00:08Z)**: `experiments/results/day7_live.md`. Night 4 days 8-11
  (day 0 warm-up), hybrid_p1 autonomous for 173.7 min: **30 s SLA violation (only in the seeded 330 req/s spike, at
  the setup's max size)**, p95 median 135 ms, 1.36 M requests / 24 failures, 12 agent actions all verified, 0 rolled
  back, web-worker 2.106 h ($0.194; always-on would be 2.895 h), decision p50 20.7 ms. 1 of 7 scale-ups
  forecast-driven (day 3, lead 300 s); days 1-2 the LSTM under-predicted the ramp (peak 110-113 < 124.8 threshold).
  Drivers: `experiments/day7_live.sh` (run/watchdog/safe-stop/collect), `experiments/day7_finish.sh` (collect, faults,
  teardown, report), `python -m experiments.day7_report`.
- **Day 7 fault-regression bugs, FIXED in code 2026-11-20 (tests `tests/test_day7_fixes.py`; live re-test
  prepared in `experiments/day7_retest.sh`, not run yet; details in day7_live.md):**
  (1) Trivy runs in the background (`security.ImageScanner`: digest cache, tag->digest map, time box, never blocks);
  optional collectors time-boxed (`collector_timeout_seconds`), pass budget (`pass_budget_seconds`) with logged
  `overrun`. (2) Rollback only TO a known-good image (table `known_good`, recorded by the loop after
  `known_good_after_seconds` healthy); params `to_image` / `from_image`; core.actions refuses stale decisions and
  re-reads the Deployment before acting (resourceVersion). No known-good target -> recovery proposes wait + human.
  (3) Brute force from the app's login logs every pass (`security.LoginWindow`, sliding 10-min window per IP,
  incremental per-pod cursor); Prometheus is evidence only. No app change (no v1.2). (4) Forecast trust gate
  (`forecast_night3.trust_check`): backtest error ratio > 2.2 or pattern deviation > 0.19 (Night 3 val p99) ->
  untrusted -> policy treats it as no forecast ("reactive only"). On Day 7 data it blocks the fault-phase false
  scale-up and keeps day 3's real one, but marks 46 % of measured passes untrusted (not loosened).

## In-cluster manager (plan a, deployed 2026-11-20)

`docs/plan_a_incluster.md` (design, results, how-to). Namespace `ai-manager`: loop (Deployment x1, Recreate,
LOOP_LOCATION=cluster, recommend mode), backend + dashboard (TLS NodePort 30800, JWT), Postgres StatefulSet (2 Gi
local-path PVC on the server; laptop data migrated, counts identical). Image `shrinivas02/ai-manager:<sha>` in a
PRIVATE Docker Hub repo only (`docker build --build-context wheels=wheels`, wheels from `scripts/venv_wheels.py`).
`scripts/manager.sh secrets|tls|base|migrate|apps|switch|mode|status`; check: `scripts/manager_check.sh`.
**One active loop:** ConfigMap `demo/ai-manager-control` (laptop|cluster|none; missing = laptop) + Lease
`demo/ai-manager-loop` (90 s) in core/actions.py; agent requests without a fresh lease are refused. Worker launch
template v2 = IMDSv2 hop limit 2 (pods can use the instance role). The laptop and cluster Postgres are separate.

## Trace day allocation (German Wikipedia hourly pageviews, CC0) - keep these apart

| use | real days | file | notes |
|---|---|---|---|
| Night 3 (train 8 / val 2 / test 2) | 2026-11-02 .. 11-13 | `night3_trace.json` | CET, frame = UTC hours |
| Night 4 (frozen evaluation, never trained or tuned on) | 2026-10-13 .. 10-24 | `night4_trace.json` | CEST: days start 23:00 UTC the day before (frame shift +1 h) so the local curve matches |
| **Reserved for the final experiments (Day 8): never for training, tuning or pilots** | **2026-11-14 .. 11-17** | 11-14/15 are in Night 3's raw file but were never replayed | reserved Day 3 |
| **Reserved for the final experiments (Day 8): never for training, tuning or pilots** | **2026-11-18 .. 11-21** | not downloaded yet | reserved Day 7 (2026-11-19) |
| Not used | 2026-10-25 .. 11-01 | - | daylight-saving change on 10-25 |

Builder: `experiments/traces/build_trace.py night3|night4` (same compression, flash-sale and scaling
rules; noise seed 3 / 4). `tests/test_night3_trace.py` checks the sets are disjoint and that **no
`experiments/traces/*_trace.json` replays a reserved day (2026-11-14 .. 11-21)** unless the file is named
`day8*` / `final*` (the final experiments' own schedules). Live tests and pilots (Day 7) use Night 3 /
Night 4 days only.

## Night 4: frozen-model evaluation on unseen days (planned 2026-11-18)

Same setup and commands as Night 3, with `TRACE=traces/night4_trace.json` and `RUN=night4`
(`night4test` for the 10-min test). No agent runs; offered load is for evaluation only.
**Finish (2026-11-19):** collected 2,881 rows (12.00 h, 0 gaps), 5.37 M requests, 0 failures. The first
`finish_overload.sh` ran with Postgres down: step 6 drained and terminated worker `i-04770c4a1c6c02260`
(ASG 2 -> 1, 10:17:55Z) and only then failed on the DB commit, so that removal has **no audit row and no S3
record** (ASG activity history only). A re-run then truncated `orchestrator_night4.log` to 0 bytes (restored
from the orchestrator's S3 copy, 770 lines). The last worker was removed audited (action 195). Fixes:
`core/actions.py` refuses to act when the audit DB is unreachable; `finish_overload.sh` checks Postgres first
and is resumable (skips collected / exported / reported steps, stops if a teardown action fails);
`run_incluster.sh collect` never overwrites collected files with empty ones and falls back to S3.
**Evaluation (once, next day):** the FROZEN live Night 3 LSTM, seasonal naive and the baselines,
no retraining or tuning; compressed day 0 is warm-up only (seasonal input), days 1-11 are scored
with the Night 3 metrics (MAE/RMSE, early warning P/R/lead, flash sales anticipated).

## Night 3: trace replay without saturation (planned 2026-11-18)

- Workload: real Wikimedia de.wikipedia hourly pageviews (CC0), 12 different days compressed to
  60 min each = 12 h, + a flash sale at 12:30 trace time every day; max 302 req/s
  (`experiments/traces/`, README there). Locust `LOAD_SHAPE=trace`, `WAIT_MODE=throughput`
  (1 request/s per user, so users = offered req/s and a slower server does not reduce the offered
  load), `TRACE_START` absolute (a restarted Locust pod continues in place), a `target` log line
  every 15 s = ground-truth offered load (evaluation only; agents never see it).
- Setup `experiments/night3.sh setup`: ASG 2 (one load-generator worker, tainted; one web worker),
  web spread per node, cycler 0. Orchestrator phase `trace`: web fixed at 8 pods, Locust STOP_AT,
  30-min saves to ConfigMap + S3, hard stop 13 h. No agent loop runs during the night.
- `RUN=night3test ./experiments/run_incluster.sh start trace --test` (10 min incl. a flash sale),
  then `RUN=night3 ... start trace`. Morning: `RUN=night3 ./experiments/finish_overload.sh`
  (collects, takes the full Locust log from S3, exports, `night3.sh undo`, ASG -> 0).
- **Result (ran 2026-11-17 22:23 to 11-18 10:23 UTC):** 2,881 samples, 8 pods throughout, p95
  max 206 ms, 0 SLA violations, 0 restarts, served/offered 1.0008. Days 8 train / 2 val / 2 test,
  chosen on val, test once (`ml/forecast_night3.py`). Test MAE: seasonal naive **5.70**, LSTM +
  time of day + seasonal input 6.91 (best on val, 6.50 vs 7.44), last value 30.88, linear trend
  45.84. Both seasonal models warned of 6/6 capacity crossings ~10 min ahead and every flash sale
  9-10 min ahead; the non-seasonal baselines anticipated no flash sale. Details: day5_ml.md.
- **Live forecaster = seasonal naive since 2026-11-20** (was the Night 3 LSTM; switched for a controller-induced
  feature shift in the LSTM's CPU/p95 inputs, see day5_ml.md; trust thresholds per model in
  `forecast_trust_thresholds`; LSTM retrain on demand-only inputs planned 11-24/25). (`ml/forecast_night3.predict_live`, setting `forecaster`:
  `lstm_night3` | `seasonal_naive`). Needs one compressed day (`forecast_day_seconds`, 3600) of
  history, fresh data and a past-day mean >= 10 req/s; otherwise no forecast and the reasons say
  "reactive only". Margin = per-step validation MAE (`night3_forecast_margins.json`). The Night 2
  LSTM (`ml/forecast.py`) is archived. **Day 8:** replay unseen trace days, with one compressed day
  of warm-up history before each run, and set `forecast_day_origin_epoch` to TRACE_START.
- Locust `constant_throughput` pacing gave p95 ~0.4 s at 145 req/s (cause not identified);
  WAIT_MODE=throughput now uses random-phase 0.8-1.2 s pacing (p95 135 ms, same as think time).
- finish_overload.sh removes workers with `core.actions ... --teardown` (audited, scale-down
  cooldown not applied, only `scale_nodes -1` of a named worker) and cleans stale Node objects with
  `replace_node`; it no longer calls the ASG directly. On night3 the old raw
  `update-auto-scaling-group --desired-capacity 0` fallback had terminated the web worker without
  drain/audit and left its Node object (2 ghost web pods).

## Day 4 live tests (autonomous, 2026-11-17)

`experiments/results/day4_live.md` (+ `day4_<a..f>.jsonl`, `day4_events.csv`). web v1.1, readiness
3 s, a tainted load-generator worker for Locust. All six scenarios ran; the verifier never reverted.
- a: pods 3→4, node +1, pods →8; down 8→2 and node −1 with hysteresis. **p95 stayed above the
  SLA under the ramp**: the Service balances connections, and keep-alive connections opened before
  the worker existed kept 82 % of the traffic on the saturated server. The 120 s cooldown refused
  15 scale proposals.
- b: rollback 9 s after a broken deploy (first run found a 2nd-rollback bug, fixed + re-run).
- c: rollback 35 s after the first OOMKilled. d: evicted pod cleaned up (ReplicaSet had replaced it).
- e: replace_node 81 s after stop-node; 5/5 after 2 min 21 s (Day 3 without the agent: 6 min 13 s).
- f: block_ip 21 s after the attack; ConfigMap reaches pods in 15–82 s; expiry exact (1 s).
  block_ip trusts X-Forwarded-For (limitation).
- Live tests need `experiments/day4_live.sh` (loop/locust/event/status); start faults in the
  FOREGROUND: a background job inside `wsl bash -c` is killed when that session exits.

## Python environment

Use `uv` (`~/.local/bin/uv` in WSL) for a Python **3.12** venv (WSL's system Python is
3.14, too new for some ML wheels). The venv lives on the **WSL filesystem** at
`~/venvs/ai-infra-manager`; `ai-infra-manager/.venv` is a symlink to it. On `/mnt/d`
imports and installs were 5-10x slower (import 33 s, install 114 s vs 10 s).
Recreate: `uv venv --python 3.12 ~/venvs/ai-infra-manager && ln -s ~/venvs/ai-infra-manager .venv
&& uv pip install --python .venv/bin/python -r requirements.txt`.
Run everything as `.venv/bin/python -m ...` from `ai-infra-manager/`.
Local Postgres: `docker compose up -d`. Prometheus on localhost:9090:
`scripts/prom-forward.sh --start | --stop | --status | --check`. `--start` runs ONE detached
loop (PID file `/tmp/prom-forward.pid`, log `/tmp/prom-forward.log`) that restarts kubectl
3 s after it exits, so **`pkill kubectl` does not stop it; use `--stop`**. Before 2026-11-17,
`finish_overload.sh` and `watch.sh` started an extra untracked loop each time the check
failed (three were found running).

## actions.py behaviour (Day 2)

- `execute(action, params, requested_by="human"|"agent"|"verifier", ...)` is the only entry point.
- Order of checks: guardrails → mode → cooldown → run (or dry run). A guardrail refusal
  wins over everything. Agents in `manual`/`recommend` mode get status `recommended`
  (stored, not run); humans may always request. Cooldown counts only successful,
  non-dry-run changes (not `wait`); `skip_cooldown=True` is for the verifier's rollback only.
- Every request (also refused) is a row in `actions` and a JSON object in
  `s3://<audit bucket>/actions/YYYY/MM/DD/HHMMSS-<id>-<action>.json`.
- **Write-ahead audit (Day 7):** before a state-changing operation runs, a `pending` row is committed to
  Postgres AND written to S3 (same key as the final record); the result then overwrites both. If either
  write-ahead write fails, nothing is done (`failed`, "write-ahead audit failed"); the audit DB is pinged
  before anything. A crash mid-action leaves the `pending` trace: `python -m core.actions pending` lists
  actions still pending after 5 min. `pending` counts like `success` for cooldowns (it may have changed
  something). Ctrl-C / SystemExit mid-action is recorded as `failed` "interrupted ...".
- scale_nodes is ±1 per call. −1 removes `instance_id` if given, else the emptiest worker:
  drain (only if Ready; evictions, 180 s timeout, uncordons on failure), then
  `terminate-instance-in-auto-scaling-group` with decrement, then deletes the node object.
- replace_node uses the same steps without the decrement. A NotReady node is not drained
  (evictions cannot finish there); deleting its Node object lets Kubernetes recreate its pods.
- Day 3: replace_node tested with DRY_RUN and fake clients only; the live test is Part B
  (`faults.sh stop-node`).

## Measured on the live cluster (Day 3 Part B, 2026-11-15)

- **Evictions:** on k3s 1.37 an emptyDir eviction leaves the pod `Succeeded`/`Completed`
  (graceful stop, exit 0), not `Failed/Evicted`. Only the Kubernetes Event (reason
  `Evicted`, message `Usage of EmptyDir volume "data" exceeds the limit "200Mi".`) says why.
  The kubelet evicted ~70-78 s after the disk filled.
- **kube-state-metrics lags 15-30 s**: a fresh rollout or scale looks "unplanned" from
  Prometheus alone. The failure agent also uses the ReplicaSet creation time and its own
  memory of `metadata.generation`.
- **Crash loops flap**: between back-offs the container is briefly Running. Findings are
  held 60 s before they count as resolved.
- **Stopped worker:** node NotReady after ~52-68 s; the ASG (EC2 health check) marked it
  Unhealthy at 86 s and launched a replacement at 103 s by itself. k3s has no cloud
  controller, so the dead Node object and its pods stay: web stuck at 3/5 until the 300 s
  unreachable toleration evicted the pods (5/5 after 6 min 13 s), and the old pods stay
  `Terminating` forever until the Node object is deleted. `replace_node` on an instance the
  ASG already terminated (EC2 tag `aws:autoscaling:groupName`) only deletes that Node object.
- New worker joins k3s ~26-40 s after the instance launches.
- **ReplicaSet reuse:** setting an image used before reuses its old ReplicaSet (new revision
  number, OLD creationTimestamp). "When did this revision start" = oldest pod of the current
  ReplicaSet, not the ReplicaSet's creation time.
- Fault windows for anomaly-detection evaluation (Day 5): `experiments/results/fault_log.csv`.

## Failure agent state

Open failures are stored in the `open_failures` table (one row per type + target,
first_seen, seen_count, latest finding). `FailureAgent.load(session)` before a run and
`agent.save(session)` after keep dedup across loop restarts and `run_once`; resolved
failures are deleted from the table and reported once under `resolved`.
CPU utilisation stays measured against the 200m request (same basis as HPA, the
Day 8 baseline), so `warning`/`critical` cpu_util under heavy load is expected.

## Security scanning

Run Trivy through the Docker image `aquasec/trivy` (not installed locally), e.g.
`docker run --rm aquasec/trivy image --format json <image>`.

## Experiments

Same Locust scenario for every run. Only one setup active at a time. Pods and nodes are
compared separately so every comparison is like-for-like:

| Group | Fixed | Setups compared |
|---|---|---|
| A — pod scaling | worker nodes fixed | threshold (CPU > 80% → +1 pod) vs Kubernetes HPA vs this system (pod actions only) |
| B — node scaling | pod count fixed | AWS Auto Scaling target tracking on `capstone-workers` vs this system (node actions only) |
| Bonus | — | this system with pod + node actions together |

**Day 8 write-up note:** every method ran on the same instance types — server
m7i-flex.large, workers c7i-flex.large (the AWS Free plan does not allow t3). Flex
instances have a 40% CPU baseline and can burst to full CPU most of the time, so some
run-to-run variation comes from the hardware; it affects all methods equally.

## Cluster facts the agents rely on

- Instance types: server `m7i-flex.large`, workers `c7i-flex.large` (AWS Free plan).
  The cost agent fetches their prices from the Pricing API (`pricing:GetProducts`,
  region `ap-south-1`); never hardcode prices.
- Worker k8s node name = its EC2 instance id; label `capstone/role=worker`.
- Security agent: S3 calls can return `NoSuchBucketPolicy` and
  `NoSuchPublicAccessBlockConfiguration`. These mean "not configured" (a finding), not a
  failure. On 2026-11-14 account-level S3 Block Public Access was not configured.

Metrics: average + p95 response time, SLA violations (seconds with p95 > 300 ms),
scaling operations, cost (node-hours × real EC2 price), recovery time.
Results are saved raw in `experiments/results/`. Report them as measured.
