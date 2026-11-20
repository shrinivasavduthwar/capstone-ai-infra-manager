# Day 7 step 3: live autonomous test (2026-11-19 19:39Z - 2026-11-20 00:08Z)

Everything below is measured; sources are the files in this folder (`day7_*`, `locust_day7.log`).
Numbers come from `python -m experiments.day7_report` -> `day7_live_numbers.json` unless stated otherwise.

## Setup

| item | value |
|---|---|
| workload | `traces/day7_trace.json`: Night 4 days 8-11 (2026-10-21..24, never trained or tuned on), 60 min per compressed day, Locust `WAIT_MODE=throughput` (offered req/s = users), reconnect every 20 requests |
| seeded spike | day 3 at trace hour 20.56 (23:31:06Z): +120 req/s capped at 330, up 20 s / hold 150 s / down 30 s |
| cluster | server m7i-flex.large + ASG `capstone-workers` c7i-flex.large (ap-south-1a): one tainted load-generator worker (Locust only, never web capacity) + at most one web worker (worker guardrail 0-2) |
| warm-up (day 0, 19:39:42-20:39:42Z) | web fixed at 8 pods on server + web worker, no agent; gives the forecaster one compressed day of history |
| boundary | 20:39:56Z `scale_pods 3` (action 199), 20:45:15Z web worker removed with `scale_nodes -1` (action 200), both through core/actions.py as human requests |
| measured (days 1-3) | agent loop **autonomous**, policy **hybrid_p1** (rules v2 + live Night 3 LSTM forecast + twin safety + PPO for worker removal), 20:46:00Z - 23:39:42Z = 173.7 min, 349 passes |
| run ids | TRACE_START 1795117182 (19:39:42Z), STOP_AT 1795132182, load generator i-06ea39d719e144104, first web worker i-06fd7037d87c8cece (from `day7_state.env`, kept local) |
| driver | `experiments/day7_live.sh` (watchdog every 60 s: cluster / Postgres / Prometheus / loop alive, 3 failures -> safe stop); after the run `experiments/day7_finish.sh` (collect, fault regression, teardown, report) |

The watchdog never fired; no safe stop. The driver ended normally (DONE 23:41:14Z).

## Results over the 3 measured days

| metric | day 1 (10-22) | day 2 (10-23) | day 3 (10-24, spike) | all 3 days |
|---|---|---|---|---|
| SLA violation (p95 > 300 ms, 15-s samples) | 0 s | 0 s | 30 s | **30 s** of 173.7 min |
| p95 max / median | 192 / 135 ms | 191 / 134 ms | 322 / 134 ms | 322 / 135 ms |
| served req/s mean (offered) | 131.1 (131.4) | 124.8 (125.1) | 134.5 (134.8) | 130.2 (130.4) |
| served req/s max | 243.7 | 242.4 | 333.7 | 333.7 |

- Locust over the measured window: **1,360,288 requests, 24 failures**.
- Warm-up day (8 fixed pods, worker always on, no agent): 0 s SLA violation, p95 max 185 ms.
- The only SLA seconds are the two samples 23:33:42Z and 23:33:57Z, inside the seeded spike (below).

### Agent actions (measured window)

12 agent actions, **all success, all verified after 60 s, 0 rolled back**. The same cycle every day:

| day | scale up | scale down |
|---|---|---|
| 1 | 20:46:13 pods 3->4 (rules v2: fill the server) · 20:58:04 worker +1 · 20:59:04 pods 4->8 | 21:37:36 worker -1 (PPO, P(remove) 0.71) · 21:42:04 pods 8->4 |
| 2 | 21:58:34 worker +1 · 21:59:40 pods 4->8 | 22:39:13 worker -1 (PPO, 0.72) · 22:43:38 pods 8->4 |
| 3 | 22:54:40 worker +1 (**forecast-driven**) · 22:55:40 pods 4->8 | 23:39:43 worker -1 (PPO, 0.80) |

- Worker removals were PPO's (hybrid_p1), each time with the reason "the twin predicts the server alone holds the
  planned demand below the SLA" (planned 107 / 116 / 118 req/s, forecast falling). No SLA second followed any removal.
- Twin safety and SLA safety triggers: **none** were needed.
- Worker timing (ASG activity history + loop passes): the ASG launched the instance 7-13 s after `scale_nodes +1`;
  the loop first saw it Ready 48-54 s after the request (30-s pass resolution).

### Cost (worker instances only; the server runs in every setup)

Price c7i-flex.large $0.08479/h + public IPv4 $0.005/h + 20 GB gp3 = **$0.0923/h** (`.cache/prices.json`, Pricing API).

- Web-worker hours in the measured window: **2.106 h = $0.194**.
- For scale (arithmetic, not a measured baseline run): a web worker kept on for the whole 173.7 min would be
  2.895 h = $0.267, so the agent used 27 % fewer web-worker hours, with 30 s of SLA violation (all in the spike).
- Whole test including the load generator, warm-up and fault phase: 7.873 worker-hours = $0.727.

### Latency of the agent

349 passes, 0 errors. Decision step p50 **20.7 ms**, p95 48.9 ms, max 300.8 ms. Whole pass p50 14.2 s, p95 30.5 s,
max 37.4 s; the pass is dominated by collect (Prometheus + Kubernetes + AWS reads).

### The seeded spike (day 3, 23:31:06-23:34:26Z, offered peak 330 req/s)

Window spike - 1 min .. end + 5 min: p95 max 322 ms, median 191 ms, served max 333.7 req/s, 30 s above the SLA
(23:33:42, 23:33:57). The agent waited in every pass: the cluster was already at the largest size this setup
allows (8 pods = 4 per node on the server and the one web worker; the worker guardrail is 2 and one worker is the
load generator). The policy's projection was up to 393 req/s, so more capacity was wanted but none was available.
PPO correctly refused to remove the worker ("the twin says the server alone would breach the SLA").

## Why scale-ups were (mostly) not forecast-driven

**1 of the 7 measured scale-ups was forecast-driven** (day 3, 22:54:27Z worker +1). A scale-up counts as
forecast-driven ("proactive") only when rules v2 *without* the forecast would not take it in that pass.
The policy plans on max(5-min demand, 120-s linear projection, conservative forecast); the conservative forecast is
the LSTM's 10-min peak MINUS its validation MAE margin (3.5-8.5 req/s), so the forecast only acts when it is
confidently higher. A worker is added when the planned demand exceeds 60 % of the server's 208 req/s = 124.8 req/s.

| scale-up | 120-s projection | raw forecast peak | conservative forecast | max raw forecast in the 10 min before | driver |
|---|---|---|---|---|---|
| d1 20:46:00 pods 3->4 | 19.7 | 43.8 | 35.4 | - (first pass) | rule "fill the server to 4 pods": taken with or without a forecast |
| d1 20:57:58 worker +1 | **126.7** | 110.4 | 101.9 | 109.6 | projection |
| d1 20:58:59 pods 4->8 | 136.9 | 112.7 | 109.2 | 112.8 | worker Ready -> fill it |
| d2 21:58:28 worker +1 | **131.2** | 112.5 | 104.0 | 110.9 | projection |
| d2 21:59:28 pods 4->8 | 141.3 | 115.1 | 111.6 | 112.5 | worker Ready -> fill it |
| d3 22:54:27 worker +1 | 49.0 | 136.9 | **129.0** | 130.9 | **forecast** (lead 300 s) |
| d3 22:55:28 pods 4->8 | 62.8 | 137.4 | 129.5 | 140.9 | worker Ready -> fill it |

So the answer is: **not "not ready"** (the forecast was usable in all 349 passes: fresh, complete, one day of
history) and **not mainly the margins** (only 12 of 349 passes had the raw forecast above the projection with
the margin pulling it below). On days 1 and 2 the **forecast under-predicted the morning ramp**: its 10-min peak
stayed at 110-113 req/s, below the 124.8 req/s node threshold even before the margin, while demand rose to ~140 req/s
(before each day's flash sale, which peaked at 243.7 / 242.4 req/s served, with 0 SLA seconds); the 120-s linear projection crossed the threshold first (126.7 and 131.2). On day 3 the forecast
saw the ramp coming: the conservative forecast crossed 124.8 at 22:54:27Z while demand was 38.9 req/s and the
projection 49.0. **Lead time 300 s** against the counterfactual (rules v2 without the forecast, replayed on the
measured demand with the cluster held at its pre-action size, capped at 15 min). The pods 4->8 steps are never
forecast-driven by design: they follow the worker becoming Ready. Over all passes the conservative forecast was
the largest planning input in 212 of 349, but mostly at low demand, where it did not change any decision.
The seeded spike is random by construction; no forecast could see it and none did.

## Fault regression (after the measured days, agent autonomous, Locust steady ~60 req/s)

`experiments/day7_finish.sh`, faults from `target-app/faults.sh` (foreground), events in `day7_events.csv`,
loop output `day7_faults.jsonl/.log`, fault command output `day7_faults_cmd.log`.

| fault | started | agent response | result | Day 4 (same fault) |
|---|---|---|---|---|
| b broken-deploy (v2-broken) | 23:45:04 | first pass after the fault started 23:46:16 and decided **rollback**, but that pass's collect step took **311.5 s**; the rollback ran at 23:51:20 | **not recovered within the script's 360 s**; see finding 1 | rollback 9 s |
| c memory-leak (v1-leaky) | 23:53:45 | rollback proposed 23:55:05, refused by the recovery cooldown (29 s left, from 23:53:34); executed 23:55:36 | back on v1.1, all pods available, 23:55:50 | rollback 35 s after the first OOMKilled |
| f brute-force (300 failed logins, 198.51.100.77) | 23:58:32 | **no finding, no block_ip** | not detected within 300 s; see finding 2 | block_ip 21 s |

### Finding 1: a slow pass and a stale rollback (fault b)

- The 311.5-s collect: the Trivy cache file for `shrinivas02/web:v1.1` (the rollback target, cached by tag for
  24 h) was rewritten at 23:51:16, 4 s before the rollback, so the security collector most likely re-ran a full
  Trivy scan inside the pass. Every measured pass took at most 37.4 s; the other fault-phase passes 11-22 s.
- Because the decision was 5 minutes old, the test script's timeout had already run `faults.sh reset` (v1.1,
  3 replicas) at 23:51:07. The agent's `rollback` (rollout undo) then went back one revision from v1.1, i.e. **to
  v2-broken** (action 213: "rolled back to revision 34 (image shrinivas02/web:v2-broken)"). The agent detected the
  crash loop again, was held by the 120-s recovery cooldown twice (actions 215-217), and rolled back to v1.1 at
  23:53:34 (action 218). The old v1.1 pods kept serving throughout (a crashing rollout does not remove them);
  p95 in those passes 127-188 ms.
- Two problems, not fixed tonight: (a) Trivy runs synchronously in the loop's collect step; (b) `rollback` acts on
  the state at decision time without checking that the current revision is still the bad one; it should roll back
  to a named known-good revision/image and refuse if the deployment changed since the decision. The reset that
  exposed (b) came from the test harness, not from the agent.

### Finding 2: the brute-force detector never looked (fault f)

The app counts failed logins per pod. All 300 requests arrived within one 15-s scrape, so each of the 4 pods'
`login_failures_total{source_ip="198.51.100.77"}` series appeared for the first time already at its full value
(65, 76, 77, 82 = 300). Prometheus `rate()`/`increase()` take a new series' first sample as the baseline, so they
saw ~1 failure. The security agent only reads the exact app logs for IPs that the Prometheus pre-filter flags
(rate >= 0.5/s or >= 30 in 10 min), so the attacker was never checked. Not fixed tonight. Fix: also flag series
that are new in the window (value without an `offset 10m` sample) or a burst of 4xx on `/login`.

### Also in the fault phase: one false forecast-driven scale-up

At 00:01:55Z, with a steady 60.6 req/s, the conservative forecast was 127.8 req/s (projection 66.0) and the agent
added a worker (proactive). The fault phase ran at compressed-day minute ~22 of a 4th day, where every trace day
ramps up; the forecaster expected that ramp, and the steady fault load never had it. The worker
(i-0b54e1d640dc69f47) ran 0.095 h until the teardown. This is the cost side of forecast-driven scaling when the
workload departs from the daily pattern.

## Teardown and final state (00:06:10-00:07:13Z)

Loop stopped, Locust and cycler 0, `STOP_AT` cleared, web `shrinivas02/web:v1.1` 3/3, `night3.sh undo`, both
workers removed through `core.actions scale_nodes -1 --teardown` (actions 223, 224), **ASG desired 0, 0 instances**,
only the server node left, `python -m core.actions pending` empty. The blocklist ConfigMap still holds one expired
Day 4 entry (ignored by the app).

## Notes on the run itself

- After `run`, two scripts were edited while the driver was running (the finish script was added). Bash reads a
  script lazily, so after `driver` returned it read a few bytes past the old end and hit a syntax error
  (`day7_driver.log`): harmless, the driver had already written DONE and nothing ran; the ASG activities file it
  could have truncated was re-collected afterwards.
- The ASG activities were re-read (read-only) after the teardown so that the load generator's and the fault-phase
  worker's end times are in the cost numbers.
- Not collected: Locust's failure count during the fault phase (Locust's env change restarts its pod; the trace
  log was saved before that).
