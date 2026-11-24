# Final experiments protocol (validation 2026-11-25 night, final runs 2026-11-26)

Written 2026-11-24 from pilot1 (`docs/pilot_protocol.md`, `docs/pilot_diagnosis.md`). Follow it in order. Times are
UTC, with IST (UTC+5:30) in brackets. **[M]** = measured, **[E]** = estimate. Items marked **DECIDE** need the
user's answer before 2026-11-25 12:00Z. Every command that creates, changes or deletes an AWS resource is printed and
shown to the user before it runs (ASG desired changes, the target-tracking policy, detailed monitoring, the inline
IAM policy, `faults.sh stop-node`).

## 1. Methods

| | pods | nodes |
|---|---|---|
| **a** Threshold + ASG | every 30 s web CPU / requested > 0.80 → +1 pod (max 10); < 0.40 for 5 min → −1 (min 3); 60 s after any change | AWS ASG target tracking on the server's `CPUUtilization` (1-min detailed monitoring), target 70 %, max 2 workers incl. the load generator, load generator protected from scale-in |
| **b** HPA + ASG | Kubernetes HPA autoscaling/v2, CPU 80 % of requests, min 3, max 10, default behaviour | same as a |
| **c** Ours (frozen) | the in-cluster loop, autonomous, the version chosen by the rule in section 6 and frozen in section 7 | the same loop |

These are exactly the pilot1 definitions. Same instance types (server m7i-flex.large, workers c7i-flex.large),
zone ap-south-1a, at most one web worker, web v1.1.

## 2. Traffic

- **Trace file `experiments/traces/final_trace.json`** (the `final*` name is what `tests/test_night3_trace.py` allows to
  replay reserved days). Built with the pilot builder's rules (`build_pilot_trace.py`): the same compression as
  night3/night4 (60 min per day, 15-s steps, the flash sale at 12:30 trace time every day, the same noise rule) and
  **one injected spike in every D** at trace hour 18.0 (+120 req/s, 20 s up / 150 s hold / 30 s down, cap 330).
- Reserved days used (Wikimedia de.wikipedia hourly, CC0; 11-14/15 are in the Night 3 raw file, **11-16..11-20 must be
  downloaded on 11-25 before 12:00Z**). They are not looked at before the final runs, beyond the builder's check
  that they exist and are complete.

| repeat | W (warm-up, forecaster history) | D (measured) | tail (measured, 20 min) |
|---|---|---|---|
| r1 | 2026-11-16 (Mon) | 2026-11-17 (Tue) | first 20 min of 11-18 |
| r2 | 2026-11-18 (Wed) | 2026-11-19 (Thu) | first 20 min of 11-20 |
| r3 (only with option B, section 4) | 2026-11-14 (Sat) | 2026-11-15 (Sun) | first 20 min of 11-16 |

  Weekday follows weekday and weekend follows weekend, so the "one day earlier" forecast compares like with like.
  Within a repeat, every method gets the identical W + D + tail and the same start state.
- **Tail (new, from the diagnosis):** pilot1's fixed 60-min window ended while target tracking still held its worker,
  so the baselines' slow scale-in was never charged (`pilot_diagnosis.md` 2.5). The measured window is **D + 20 min of
  the next day's night traffic**. D-only numbers are reported as well, so they stay comparable with pilot1.
- **Validation trace `experiments/traces/validation_trace.json`** (Nov 25 only): Night 3 validation days. W =
  2026-11-10, D = 2026-11-11, + the same spike, and as tail the first 20 min of 11-10 again (11-12 is a Night 3 test
  day and is not used).
- Start state at every W → D boundary (as pilot1): web → 3 pods, the web worker removed with an audited
  `core.actions --teardown`, then the method is switched on. W = web fixed at 8 pods + one web worker, no autoscaler,
  loop idle (`loop_location none`). Forecast origin = TRACE_START (`forecast_day_origin_epoch`).

## 3. Run length (from pilot1) [M]

pilot1: method a 19:47:01 → 21:56:57 (129.9 min, including the W worker launch), b 21:56:57 → 00:01:57 (125.0 min),
c 00:01:57 → 02:06:57 (125.0 min). That is 5 min of preparation (Locust TRACE_START is 5 min after prepare) +
60 min W + 60 min D. Between methods the driver goes straight to the next prepare; the teardown Job ran after the last
method.

**One final run = 5 prepare + 60 W + 60 D + 20 tail = 145 min.** Fixed overheads: setup 30 min before the first run.
Collect + report + teardown take 45 min after the last.

## 4. How many runs fit in ~20 hours

| option | runs | run time | + faults (section 9) | + setup / teardown | total | slack |
|---|---|---|---|---|---|---|
| **A (recommended)**: pilot design, W before every run | 3 methods × **2 repeats** = 6 × 145 min | 14 h 30 | 2 h 30 | 1 h 15 | **18 h 15** | 1 h 45 (one re-run) |
| B: W only before c (a/b do not use history): a/b = 5 + 60 + 20 = 85 min, c = 145 min | 3 methods × **3 repeats** | 15 h 45 | 2 h 30 | 1 h 15 | **19 h 30** | 30 min (no re-run) |
| pilot design, 3 repeats | 9 × 145 min | 21 h 45 | 2 h 30 | 1 h 15 | 25 h 30 | does not fit |

**DECIDE 1:** A (2 repeats, identical conditions, room for one failed run) or B (3 repeats, the baselines start D
without the 60-min W, no slack). The protocol assumes A.

Order (fixed now, to spread drift over the day): r1 = a, b, c; r2 = c, b, a; (r3 = b, c, a).

## 5. Metrics

Per run, over **D + tail** (primary) and over D only (pilot-comparable), from `planb_samples.csv` (15 s), ASG
activities, events and `db_actions.csv`, with `experiments/pilot_report.py` once the agent-action bug is fixed (section 10):

- **SLA seconds over target** = 15 s × samples with p95 > 300 ms. Also reported without the first 120 s of D (the
  boundary cut gave a its 45 s in pilot1). The primary number keeps them.
- **p95 median, p95 max, p50 median** (ms).
- **Worker cost** = web-worker hours × the Pricing-API worker price (`.cache/prices.json`: c7i-flex.large $0.08479 +
  public IPv4 $0.005 + 20 GB gp3 = $0.0923/h); **worker-hours**; **pod-hours** (spec and available); **CPU-core-hours
  requested** (web pods × 200m) and **used** (cAdvisor web containers); web-worker vCPU-hours.
- **Pod changes** and **node changes**; the add/remove timestamps of every worker (decision time → instance start →
  first web pod Ready → removal).
- Served vs offered req/s, Locust failures, 5xx.

Per method: **mean ± spread**. With 2 repeats the spread is the half-range ((max − min) / 2); with 3, the sample
standard deviation (n − 1). Both repeats' values are also listed. Headline comparison: per repeat, c − b and c − a
(paired by trace), then their mean. No significance claim with n = 2–3.

## 6. Selecting the final version of Ours (fixed BEFORE any final result)

**Candidates on the validation run** (each is the same image with different settings, so freezing is only a settings
choice):

| id | what | status on 11-24 |
|---|---|---|
| c0 | current hybrid_p1 (rules v2 + seasonal naive + PPO removal), as deployed in `shrinivas02/ai-manager:1c493e1` | exists |
| c1 | c0 + **node-add forecast horizon 3 min** (`pilot_diagnosis.md` 4.5) | to implement 11-24/25 |
| c2 | c1 + forecast-aware scale-down + minimum node lifetime 10 min (diagnosis 4.3) | only if implemented and tests pass by 11-25 12:00Z, else dropped |

Dropped: the demand-only LSTM (diagnosis 4.2: worse than seasonal naive on Night 3 validation, 9.38 vs 7.44 MAE; it
only saves cost by cancelling the proactive add) and RL v3 (4.4: cannot change the add, high seed variance, no time for
a live check). **DECIDE 2:** c1 is not one of the three originally listed fixes; confirm it is allowed as a candidate.

**Rule** (the user's rule, made exact):
1. Validation run = b and every candidate, each on `validation_trace.json`, with the same run design as section 2.
2. Eligible = runs that completed, with **SLA seconds (D + tail, primary) ≤ b's SLA seconds** on the validation run.
3. Choose the eligible candidate with the **lowest web-worker cost (D + tail)**. Ties (within one 15-s sample of worker
   time) → fewer node changes → the lower id (c0 < c1 < c2).
4. No eligible candidate → the one with the fewest SLA seconds, then lowest cost.
5. Write the choice and all validation numbers to `experiments/results/final_selection.json` and commit it **before
   the first final run starts**.

## 7. Freeze (morning of 2026-11-26)

Frozen and recorded in `experiments/results/final_freeze.json` (committed; git tag `final-freeze-2026-11-26`, not pushed
without the user's OK):
- git commit SHA; image `shrinivas02/ai-manager:<sha>` **and its registry digest** (`docker buildx imagetools inspect`);
  web image `shrinivas02/web:v1.1` digest; Locust image digest.
- sha256 of every model / parameter file the loop reads: `ml/models/rl_hybrid_p1_seed0.zip` + `_obsnorm.json`,
  `ml/models/rules_v2.json`, `ml/models/twin.json`, `experiments/results/night3_forecast_margins.json`,
  `ml/models/anomaly_iforest.joblib` + `.json`, and any file a chosen candidate adds.
- Settings: the resolved `core.config.settings` (`python -c` dump, secrets excluded), the loop Deployment's env /
  ConfigMap (`kubectl get -o yaml`, secrets excluded), `decision_policy`, `forecaster`, trust thresholds, the candidate's
  settings.
- Baseline definitions: threshold parameters, the HPA manifest, the target-tracking policy JSON.
- sha256 of `final_trace.json` and `validation_trace.json`, the builder commit.
After the freeze nothing in the list changes until the last final run is collected. A needed change voids the freeze
and is written in `final_freeze.json` with the reason.

## 8. Schedule

| when (UTC) [IST] | what |
|---|---|
| 11-24 / 11-25 to 12:00Z [17:30] | implement c1 (+ c2 if possible) as settings, tests, image; fix section 10 items; download 11-16..11-20; build `final_trace.json` + `validation_trace.json`; `pytest tests/test_night3_trace.py`; 10-min `pilottest`-style check with the new image |
| 11-25 13:00Z [18:30] | validation setup (ASG 0 → 1 load generator; AWS commands shown first) |
| 11-25 13:30Z → 23:10Z [19:00 → 04:40 11-26] | validation: b, c0, c1, c2 (4 × 145 min; with 3 candidates it ends 20:45Z) |
| 11-25 23:10Z → 11-26 00:15Z [→ 05:45] | collect, report, teardown (ASG 0) |
| 11-26 00:15Z → 02:30Z [05:45 → 08:00] | apply the rule (section 6), commit `final_selection.json`, freeze (section 7), set the chosen settings on the in-cluster loop, `loop_location none` |
| 11-26 02:30Z → 03:00Z [08:00 → 08:30] | final setup + pre-checks (section 10) |
| 11-26 03:00Z → 17:30Z [08:30 → 23:00] | 6 runs (option A): r1 a, b, c; r2 c, b, a |
| 11-26 17:30Z → 20:00Z [23:00 → 01:30] | fault comparison (section 9) |
| 11-26 20:00Z → 20:45Z [01:30 → 02:15 11-27] | collect, report, teardown, verify ASG 0, `pilot_aws.sh remove` |

## 9. Fault handling: Ours (frozen) vs plain Kubernetes

Setup: steady Locust load 60 req/s (within 2-pod capacity), web v1.1 at **4 pods** (the memory-leak rollback needs the
leak concentrated on few pods: `day7_live.md` re-test), ASG 2 (load generator + one web worker, web spread) for the
node failure. "Ours" = the frozen loop, autonomous, after ≥ 300 s healthy so v1.1 is recorded known-good
(`known_good_after_seconds`). "Plain Kubernetes" = `loop_location none`, no HPA, no target tracking: only the
built-in controllers. Each fault once per condition (time). Per slot: 2 min baseline, fault (`target-app/faults.sh`),
observe up to 10 min, `faults.sh reset`, 3 min recovery check: ~15 min × 8 slots + 10 min warm-up ≈ 2 h 10 (2 h 30
with the worker replacement).

| fault | time-to-recover = from `FAULT ... START` to | SLA impact (START → START + 10 min) |
|---|---|---|
| broken deploy (`broken-deploy`, v2-broken) | all spec pods available on a known-good image | SLA seconds, 5xx, unavailable pod-seconds |
| memory leak (`memory-leak`, v1-leaky) | all spec pods available on v1.1 and no OOMKilled for 3 min | same + OOMKilled count |
| node failure (`stop-node`, the web worker; **AWS change, shown first**) | web back to spec pods Ready | same |
| brute force (`brute-force`, 198.51.100.77) | first 403 to the attacker IP (block effective) | same + failed logins accepted |

Not recovered within 10 min is reported as "> 600 s (not recovered)". Earlier measured references for the write-up
[M]: Ours broken deploy 45 s to all available (rollback 30 s, Day 7 re-test), memory leak 86 s (4 pods, Day 7 c),
brute force blocked 25 s; node failure 2 min 21 s with Ours (Day 4 e) vs 6 min 13 s plain (Day 3).

## 10. Pre-checks that must pass before the validation run

1. **Teardown permission** (pilot1 failure, `pilot_diagnosis.md` 5): the `ai-manager-planb` service account could not
   evict the loop pod (`pods/eviction` in `ai-manager`), so the load generator ran 9.2 h after the pilot (~$0.85 [E]).
   Grant that verb, or keep the ai-manager pods off workers. Run the teardown on the 10-min test and confirm ASG 0.
2. **Report bug:** `experiments/pilot_report.py` compares `db_actions.ts` (space) with ISO `T` bounds, so Ours' agent
   actions were counted under b. Parse both as timestamps; add the tail window and the D-only / first-120-s variants.
3. `tests/test_night3_trace.py` passes with `final_trace.json`; `validation_trace.json` replays no reserved day.
4. `pilot_finish.sh precheck`-style checks: ASG 0, only the server, web v1.1 × 3, Locust/cycler 0, no HPA, no scaling
   policy, loop `none`, no pending actions, budget read.

## 11. AWS cost of the protocol vs the remaining budget

**Spend so far [M]:** AWS Budget `capstone-budget` (read-only `describe-budgets`, 2026-11-24, last updated 10:53Z):
**actual $43.52** this month (period from 2026-11-01, `IncludeCredit=false` = before credits), AWS's forecast for the
month $70.21, budget limit $100. The $120 Free-plan credit balance is not readable from the budget. If the credit has
paid all usage so far, ~$76.48 of it remains, and $56.48 remains to the $100 alert.

**Protocol estimate [E]** (prices `.cache/prices.json`, Pricing API 2026-11-19: worker $0.0923/h incl. IPv4 + 20 GB;
server $0.10075 + $0.005 + 30 GB gp3 = $0.1095/h):

| item | hours | cost |
|---|---|---|
| validation: load generator ~10.7 h + web worker ≤ 2.1 h × 4 runs (W 1.0 + D ≤ 0.8 + tail ≤ 0.33) | 10.7 + 8.4 | ≈ $1.77 |
| final (A): load generator ~17.5 h + web worker ≤ 2.1 h × 6 runs + ~1.5 h for the fault phase (incl. the replacement after stop-node) | 17.5 + 14.1 | ≈ $2.92 |
| contingency: one re-run (2 workers × 2.4 h) | 4.8 | ≈ $0.45 |
| server, 11-25 + 11-26 (runs anyway) | 48 | ≈ $5.26 |
| detailed monitoring + target-tracking alarms during a/b | not priced from the Pricing API here | check the budget after validation |
| **total incl. the server** | | **≈ $10.4** (option B ≈ $10.6) |

That is well inside the remaining ~$56 to the $100 alert. The worst real risk is a stuck worker after a failed
teardown (9.2 h ≈ $0.85 in pilot1), which item 10.1 guards against.

## 12. Decisions needed from the user

1. Option A (2 repeats) or B (3 repeats, no W for the baselines) (section 4).
2. Allow c1 (node-add horizon 3 min, not in the original list of three fixes) as a candidate (section 6).
3. The measured tail of 20 min and the primary metric window D + tail (section 2). The alternative is D only, as in
   pilot1, which keeps the censoring that favours slow scale-in.
4. AWS go-ahead for: ASG to 2 for both nights, the target-tracking policy during a/b, detailed monitoring and
   `capstone-pilot-asg` (as for pilot1), and `stop-node` in the fault phase.
