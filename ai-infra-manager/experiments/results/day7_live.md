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

## Fixes after the fault regression (2026-11-20, code and tests only; NOT yet re-tested live)

No AWS or cluster change was made for these fixes (the cluster stayed at web v1.1 x3, ASG 0). The only cluster
access was a read-only Prometheus export of the fault-phase minutes (port-forward, then stopped) for the trust check.
Tests: `tests/test_day7_fixes.py` (one test file per fix below, plus a replay of the fault-b sequence); full suite
result in the commit message.

### 1. The loop never waits for a security scan (finding 1a)

- `agents/security.py` `ImageScanner`: Trivy runs in a **background thread** (one scan at a time), cached by
  **digest** (valid forever); a tag-only image (the previous revision) is looked up through a tag -> digest map of
  every image seen running, so it is never re-scanned because a tag cache expired (the 311-s pass). A stale tag cache
  is still used while a refresh runs in the background. Each scan is **time-boxed** (`trivy_timeout_seconds` 600; the
  container is named and killed). While a scan is pending the image is reported "not scanned yet" (no veto from it
  until its scan finishes: a known limitation).
- `agents/loop.py`: the optional collectors (cost, security, forecast, anomaly) are **time-boxed**
  (`collector_timeout_seconds` 15): after that the pass continues with that collector's previous result (or none)
  and says so in `errors`; a call still running is never started twice.
- **Per-pass time budget** (`pass_budget_seconds` 30 = one interval): an overrun is written to the pass summary
  (`overrun`: pass ms, over ms, the 3 slowest steps) and printed as `PASS OVERRUN ...`; `timings.collect_detail`
  now has the time of every collector.

### 2. Rollback only to a known-good image, re-checked (finding 1b)

- New table `known_good`: the loop records the running image once it has **passed verification**: rollout complete
  (all replicas updated and available), no crash-loop / OOM / image-pull failure, p95 within the SLA, held for
  `known_good_after_seconds` (300 s) continuously. Recorded in every mode (recommend too).
- The recovery agent proposes `rollback {to_image: <newest known-good image that is not running>, from_image:
  <the image it saw>}`; with no such image it proposes **wait + a human** instead of "the previous revision".
- `core/actions.py`: a rollback goes only TO a known-good image (`rollback_target`); it is refused when
  `from_image` is no longer running (**stale decision**), when the target is not known-good, or when it already
  runs. `do_rollback` reads the Deployment again right before acting, re-checks, copies the template of the newest
  ReplicaSet with the target image, and replaces with the resourceVersion it just read (a change in between ->
  409, nothing overwritten). Replayed in a test: the 23:46 decision (from v2-broken) executed after the 23:51:07
  reset is refused, and a bare `rollback {}` can no longer reach a non-known-good image.

### 3. Brute force from the app's login logs every pass (finding 2)

- `agents/security.py` `LoginWindow`: the app's JSON login lines are read from **every running web pod on every
  pass** into a 10-min **sliding window per IP**; per pod a cursor (time of the last line read) so a pass reads
  only about one interval of log (60-90 s) and overlapping reads are not counted twice; events of a replaced pod
  stay counted. Prometheus `rate`/`increase` are kept as evidence only. Test: the measured burst (65 + 76 + 77 + 82
  = 300 failures in ~3 s, Prometheus 1.09) -> 300 counted, `block_ip 198.51.100.77` proposed.
- **No app change was needed**, so no v1.2 image was built or pushed.

### 4. Proactive scaling only when the forecaster is trustworthy now (fault-phase false scale-up)

- `ml/forecast_night3.py` `trust_check`, run with every live forecast (history is fetched 10 min longer):
  `error_ratio` = MAE of the same model run as of 10 min ago against what then happened, divided by the mean
  validation MAE; `pattern_dev` = |last 10 min - the same 10 min one compressed day earlier| / level.
  Untrusted when error_ratio > **2.2** or pattern_dev > **0.19**, or when there is not enough contiguous history.
- `agents/policy_v2.py`: an untrusted forecast is treated exactly like no forecast (rules, PPO features, twin
  planning): reactive only, and the reasons say `forecast not trusted now: <why>: reactive only`.
- **Thresholds chosen on Night 3 VALIDATION days only** (`python -m ml.forecast_night3 trust` ->
  `forecast_trust_calibration.json`; fixed rule: 99th percentile there, rounded up). Val p99: error ratio 2.148,
  pattern deviation 0.186 (train p99: 3.08 / 0.285).
- **Check (not tuning) on the Day 7 live data** (`forecast_trust_day7_check.json`, LSTM, same thresholds):

| what | result |
|---|---|
| fault phase (steady 60 req/s), 97 forecasts | **97 untrusted**; at 00:01:45 pattern deviation 56 % -> the false worker add would not happen |
| day 3 22:54:27 (the one real proactive scale-up) | **trusted** (error ratio 1.04, pattern 0.173) -> kept |
| day 1 20:57:58 / day 2 21:58:28 worker adds (projection-driven) | untrusted (error ratio 3.7 / 3.3) -> unchanged, they were reactive anyway |
| measured days, all 695 forecasts | **322 untrusted (46 %)**: 270 by error ratio, 79 by pattern (day 1 106/214, day 2 90/240, day 3 125/240) |
| PPO worker removals 21:37 / 22:38 / 23:39 | trusted / untrusted / untrusted |

- Cost of the gate, stated plainly: the live error of the LSTM on these Night 4 days was often above 2.2x its
  Night 3 validation MAE, so with the validation-chosen threshold the forecast is switched off for about half of the
  measured passes. The decisions that mattered are kept (the one proactive scale-up) or blocked (the false one), but
  PPO would have seen "no forecast" at 2 of its 3 worker removals; with "no forecast" it plans on current demand,
  which tends to keep the worker longer (safer, possibly costlier). PPO's actual choice under the gate was not
  replayed (needs the live re-test). The threshold was NOT loosened on this data.

## Live re-test (prepared, not run)

`experiments/day7_retest.sh plan` prints every change; `run` (full, ~1 h 50 min) or `run --faults-only` (~55 min).

| phase | what | checks |
|---|---|---|
| setup | `night3.sh setup`: **ASG 0 -> 2** (load-generator + web worker), web 8 spread | app reachable from the laptop |
| 0:00-1:00 (full run only) | Locust trace day 0 (Night 4 day 8), loop **recommend** | v1.1 recorded known-good; forecaster gets one day of history |
| 1:00-1:12 (full run only) | Locust steady 60 req/s, loop **recommend** | trust gate untrusted, no proactive recommendation (fix 4 live) |
| 1:12-1:45 | loop **autonomous**: faults b, c, f; nothing is reset by the script | b, c: rollback TO v1.1; f: block_ip within ~2 passes; no pass overrun (fix 1) |
| 1:45 | teardown: web v1.1 x3, Locust/cycler 0, workers removed via core.actions --teardown, **ASG 0** | - |

AWS changes: only `set-desired-capacity 2` at setup and the audited worker removals at teardown; during the
autonomous phase the agent may remove the web worker or (only if demand needed it) add one, within the 2-worker
guardrail (no third instance possible). Cost (c7i-flex.large $0.08479/h + IPv4 $0.005/h + 20 GB gp3 = $0.0923/h
per worker, `.cache/prices.json`): full run at most 2 workers x ~1.85 h = **~3.7 worker-hours ~ $0.34**;
`--faults-only` 2 x ~0.95 h = **~1.9 worker-hours ~ $0.18**. The server runs anyway. No new Docker image.

## Forecaster parity check (2026-11-20, offline)

`python -m ml.forecast_parity` (-> `forecast_parity_day7.json`) replays the measured Day 7 demand through the
LIVE path (`predict_live` with a fake Prometheus fetch over the recorded rows, origin = TRACE_START, day 3600 s)
and through the OFFLINE evaluation path (`windows()` + `predict()`, as night4_eval) at all 661 measured origins.

- **No pipeline bug.** Identical model inputs: max difference **0.0** for every one of the 6 input features
  (request rate, cpu_cores, p95, node CPU busy, sin, cos = time of day) and for the 40 seasonal values; outputs
  differ by at most 0.005 req/s. The forecasts the loop actually recorded live match the replay closely
  (rps_now MAE 1.65, peak MAE 1.96: Prometheus at query time vs the later export). The Day 7 trace equals Night 4
  days 8-11 step for step (same time-of-day alignment, shift 0). New test: `tests/test_forecast_parity.py`
  (live vs offline inputs and outputs for the same data; time of day follows `forecast_day_origin_epoch`).
- **Where the live error comes from** (`python -m ml.forecast_parity attribution` -> `forecast_parity_attribution.json`):
  on the SAME trace days, served demand in the two runs differs by only MAE 1.5 req/s, yet the LSTM's MAE is
  **10.32 on the Night 4 run and 16.51 on the Day 7 run** (seasonal naive: 9.27 / 10.17). Putting Day 7's columns
  into the Night 4 frame one at a time: request rate 11.09, cpu_cores 10.52, **node_cpu_busy 13.65, p95 12.53**,
  all three side features together **15.78**. The LSTM was trained with 8 pods spread over two nodes; in Day 7 the
  agent ran 3-8 pods and moved web on and off the server, which changes server CPU busy and p95 at the same
  demand. The model reads those configuration-dependent features as demand signals (a train/serve skew created
  by the agent's own actions). Seasonal naive uses demand only and is unaffected.
- Not fixed in code (it is a modelling choice, not a bug). Options for the user: (a) live forecaster
  `seasonal_naive` (one setting); with its own trust gate chosen the same way on Night 3 validation (p99: error
  ratio 2.7, pattern 0.19) it would be untrusted in **127 of 695** Day 7 measured passes (LSTM: 322), still 97/97
  untrusted in the fault phase, and trusted at all three worker adds (`forecast_trust_seasonal_naive_option.json`);
  (b) retrain the LSTM on request rate + time of day only (needs a new selection protocol and unused evaluation days).

## Live re-test of the fixes (2026-11-20 09:56-11:33Z, `experiments/day7_retest.sh run`)

Events `day7r_events.csv`, loop `day7r_loop.jsonl/.log`, fault output `day7r_faults_cmd.log`, driver `day7r_driver.log`.
Setup ASG 0 -> 2 at 09:56:38Z; trace day 0 (loop recommend) 09:59-10:59; steady 60 req/s (recommend) 10:59-11:11;
loop autonomous 11:11:46; teardown 11:31:51-11:32:30.

| check | result |
|---|---|
| known-good recording (fix 2) | `shrinivas02/web:v1.1` recorded at 10:04:00 (rev 41), re-verified until 11:11:30; v2-broken and v1-leaky never recorded |
| b broken-deploy 11:13:25 | **rollback 30 s later** (pass 11:13:55, action 225): `to_image v1.1, from_image v2-broken`, "rolled back to the known-good image ... (template of revision 41)"; v1.1, all pods available 45 s after the fault; verified. (Day 7: 6 min 16 s and then a stale rollback to v2-broken) |
| c memory-leak 11:16:54 | **no rollback**, by design: with 8 pods the 60 leak calls (20 MB each) were spread out and only ONE pod was OOMKilled, once (11:18:25); the recovery rule for a single OOM is "wait (the kubelet already restarted the container)". Repeated OOMs (the rollback trigger) need fewer pods, as in Day 4 (3 pods) and the Day 7 fault phase (4 pods). Not a valid re-test of the c rollback; v1-leaky stayed until the teardown |
| f brute-force 11:29:11 | **block_ip 198.51.100.77 25 s later** (pass 11:29:25, action 226); Day 7: not detected |
| trust gate (fix 4), steady phase | 22 of 22 passes untrusted, 0 proactive recommendations; whole run: 150 usable forecasts, 150 untrusted, 0 proactive scale-ups. Caveat: the forecaster only became usable after one day of history, i.e. from the steady phase on, so "trusted on a normal day" was not exercised live |
| loop never blocked (fix 1) | 186 passes, pass p50 9.1 s, max 25.2 s, **0 overruns** (budget 30 s), 0 collector time-outs; security collector max 10.0 s |
| teardown | web v1.1 3/3, Locust and cycler 0, both workers removed via core.actions --teardown (actions 227, 228), **ASG 0**, no pending actions |

Cost: 2 x c7i-flex.large, launched 09:56:51, terminated 11:32:35 / 11:33:10 = **3.20 worker-hours x $0.0923 = $0.30**
(approved <= $0.34). AWS changes were only the approved ones (ASG 0 -> 2, the two audited removals); the agent made
no scale_nodes change.

Open: a fair live re-test of fault c needs web at 3-4 pods (the leak concentrated on fewer pods). It does not need
the workers (faults.sh sends the leak calls from the laptop), so it could run on the server alone without an AWS
change, but it is a cluster change and needs the user's go-ahead.

## Live forecaster switched to seasonal naive (2026-11-20)

Decision after the parity check above: setting `forecaster = seasonal_naive` (LSTM still selectable), with its own
trust gate from Night 3 validation (error ratio 2.7, pattern deviation 0.19; LSTM keeps 2.2 / 0.19). Reason: the
controller-induced feature shift in the LSTM (pipeline parity confirmed). Recorded in day5_ml.md. Planned
2026-11-24/25: retrain the LSTM on demand-only, controller-invariant inputs with months of Wikipedia data, chosen on
validation.

## Fault c re-run at 3-4 pods (2026-11-20 12:03-12:10Z, `experiments/day7_fault_c.sh run`)

Cluster change only, **no AWS change**: ASG stayed 0 (the loop ran with `MAX_NODES=0`, so core.actions would have
rejected any worker add; none was proposed), web on the server, leak calls from the laptop through the NodePort.
Events `day7c_events.csv`, loop `day7c_loop.jsonl/.log`, fault output `day7c_faults_cmd.log`.

| time (UTC) | what |
|---|---|
| 12:03:33 | loop autonomous (hybrid_p1), web 3 pods |
| 12:04:11 | agent: scale_pods 3 -> 4 (rules v2: fill the server's 4 slots) |
| 12:05:33 | `faults.sh memory-leak`: v1-leaky rolled out, 60 x `/leak?mb=20` |
| 12:06:40 | pass sees **2 pods OOMKilled** (repeated OOM) -> rollback `to_image v1.1, from_image v1-leaky` |
| 12:06:45 | action 230 success: "rolled back to the known-good image shrinivas02/web:v1.1 (template of revision 46)" |
| 12:06:59 | v1.1, all pods available (**86 s after the fault start; rollback 72 s after it**) |

Day 4 (3 pods): rollback 35 s after the first OOMKilled; Day 7 fault phase (4 pods, old code): rollback at 23:55:36
after a cooldown refusal. The 8-pod re-test above did not reach a repeated OOM (one pod, once), so this run is the
valid live re-test of c with the fixed code. Afterwards web was set back to v1.1 x3 through core.actions.
