# Final experiments protocol (validation 2026-11-26 morning IST, final runs 2026-11-27)

**Schedule changed on 2026-11-25** (the guide meeting was cancelled; section 8 has the new schedule). Every rule is
unchanged:
- the reserved days (2026-11-14..21) are never used for training, tuning, pilots or candidate evidence;
- the selection rule (section 6) is fixed before any test run;
- result files in `experiments/results/` are never edited (new runs write new files);
- every AWS command is shown before it runs, and nothing on AWS changes and no run starts without the user's "go".

Written 2026-11-24 from pilot1 (`docs/pilot_protocol.md`, `docs/pilot_diagnosis.md`); the user's decisions of
2026-11-25 are in section 12 and applied throughout. Follow it in order. Times are UTC, with IST (UTC+5:30) in
brackets. **[M]** = measured, **[E]** = estimate. Every command that creates, changes or deletes an AWS resource is
printed and shown to the user before it runs (ASG desired changes, the target-tracking policy, detailed monitoring, the
inline IAM policy, `faults.sh stop-node`), and **before any run (validation or final) the estimated AWS cost is shown
against the remaining credit** (section 11).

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
  downloaded before the final setup on 11-27**). They are not looked at before the final runs, beyond the builder's check
  that they exist and are complete.

| repeat | W (warm-up, forecaster history) | D (measured) | tail (measured, 20 min) |
|---|---|---|---|
| r1 | 2026-11-16 (Mon) | 2026-11-17 (Tue) | first 20 min of 11-18 |
| r2 | 2026-11-18 (Wed) | 2026-11-19 (Thu) | first 20 min of 11-20 |
| r3 | 2026-11-14 (Sat) | 2026-11-15 (Sun) | first 20 min of 11-16 |

  Weekday follows weekday and weekend follows weekend, so the "one day earlier" forecast compares like with like.
  Within a repeat, every method gets the identical D + tail and **the same start state at the start of D**. Only c
  replays W (its forecaster needs one compressed day of history); a and b do not use history and start at D directly
  (decision 1, section 4).
- **Tail (new, from the diagnosis):** pilot1's fixed 60-min window ended while target tracking still held its worker,
  so the baselines' slow scale-in was never charged (`pilot_diagnosis.md` 2.5). The measured window is **D + 20 min of
  the next day's night traffic**. D-only numbers are reported as well, so they stay comparable with pilot1.
- **Validation trace `experiments/traces/validation_trace.json`** (the validation run, morning of 11-26 IST, only): Night 3 validation days. W =
  2026-11-10, D = 2026-11-11, + the same spike, and as tail the first 20 min of 11-10 again (11-12 is a Night 3 test
  day and is not used).
- **Start state at the start of D, identical for every method:** web v1.1 at 3 pods, 0 web workers (only the
  load-generator worker), no HPA, no scaling policy, loop idle, then the method is switched on.
  - c: after W (web fixed at 8 pods + one web worker, no autoscaler, loop idle with `loop_location none`), web → 3 pods
    and the web worker removed with an audited `core.actions --teardown` (as pilot1). Forecast origin = TRACE_START
    (`forecast_day_origin_epoch`).
  - a, b: prepared directly in that state; Locust TRACE_START = the start of D.
  - Check before switching on: `kubectl get deploy web`, ASG instances, `kubectl get hpa`, scaling policies = the state
    above; otherwise the run is not started.

## 3. Run length (from pilot1) [M]

pilot1: method a 19:47:01 → 21:56:57 (129.9 min, including the W worker launch), b 21:56:57 → 00:01:57 (125.0 min),
c 00:01:57 → 02:06:57 (125.0 min). That is 5 min of preparation (Locust TRACE_START is 5 min after prepare) +
60 min W + 60 min D. Between methods the driver goes straight to the next prepare; the teardown Job ran after the last
method.

**One final run of c = 5 prepare + 60 W + 60 D + 20 tail = 145 min; of a or b = 5 + 60 + 20 = 85 min.** Fixed
overheads: setup 30 min before the first run. Collect + report + teardown take 45 min after the last.

## 4. How many runs fit in ~20 hours

| option | runs | run time | + faults (section 9) | + setup / teardown | total | slack |
|---|---|---|---|---|---|---|
| A: pilot design, W before every run | 3 methods × 2 repeats = 6 × 145 min | 14 h 30 | 2 h 30 | 1 h 15 | 18 h 15 | 1 h 45 (one re-run) |
| **B (CHOSEN 2026-11-25)**: W only before c (a/b do not use history): a/b = 85 min, c = 145 min | 3 methods × **3 repeats** = 6 × 85 + 3 × 145 min | 15 h 45 | 2 h 30 | 1 h 15 | **19 h 30** | 30 min (no re-run) |
| pilot design, 3 repeats | 9 × 145 min | 21 h 45 | 2 h 30 | 1 h 15 | 25 h 30 | does not fit |

**Decided (1):** option B, 3 repeats per method, no warm-up for the baselines, the same start state at the start of D
on the same trace for every method (section 2). There is no slack for a re-run: a failed run is reported as failed
with its reason, and that method's mean ± spread uses the remaining repeats (n is stated). If time runs short, the
fault phase (section 9) is shortened before any repeat is dropped.

Order (fixed now, to spread drift over the day): r1 = a, b, c; r2 = c, b, a; r3 = b, c, a.

## 5. Metrics

Per run, over **D + tail** (primary) and over D only (pilot-comparable), from `planb_samples.csv` (15 s), ASG
activities, events and `db_actions.csv`, with `experiments/pilot_report.py` once the agent-action bug is fixed (section 10):

- **SLA seconds over target** = 15 s × samples with p95 > 300 ms. Also reported without the first 120 s of D (the
  boundary cut gave a its 45 s in pilot1). The primary number keeps them.
- **p95 median, p95 max, p50 median** (ms).
- **Worker cost** = web-worker hours × the Pricing-API worker price (`.cache/prices.json`: c7i-flex.large $0.08479 +
  public IPv4 $0.005 + 20 GB gp3 = $0.0923/h); **worker-hours**; **pod-hours** (spec and available); **CPU-core-hours
  requested** (web pods × 200m) and **used** (cAdvisor web containers); web-worker vCPU-hours.
  Web-worker hours = 15 s × (ASG instances − the load generator) per sample, **except** at the start of D: while the
  ASG still lists the W worker removed at the boundary (instances > desired, measured ~1 min in pilot1 and in the
  11-25 test), the desired count is used. That instance belongs to the harness (b has no W, so it has none), not to
  the method. Fixed 2026-11-25, after the short test and before any validation result (`experiments/pilot_report.py`).
- **Pod changes** and **node changes**; the add/remove timestamps of every worker (decision time → instance start →
  first web pod Ready → removal).
- Served vs offered req/s, Locust failures, 5xx.

Per method: **mean ± spread** over the 3 repeats, spread = the sample standard deviation (n − 1); if a repeat failed,
the half-range of the 2 left ((max − min) / 2). Every repeat's values are also listed. Headline comparison: per
repeat, c − b and c − a (paired by trace), then their mean. No significance claim with n = 3.

**Primary window (decided 3):** D + the 20-min tail for every method. D-only numbers are listed next to them for
comparison with pilot1.

## 6. Selecting the final version of Ours (fixed BEFORE any final result)

**Candidates on the validation run** (the same image,  or its successor, with different
settings on the loop; freezing is only a settings choice). Decided by the user on 2026-11-25:

| id | loop settings | what changes |
|---|---|---|
| c0 | none (defaults) | the live hybrid_p1 (rules v2 + seasonal naive + twin override + PPO removal), unchanged |
| c1 |  | the worker request uses only the next 180 s of the forecast (measured start-up 129.7 s max + one 30-s pass, rounded up); pods, scale-down and PPO features unchanged |
| c1b | ,  | c1 + 10 app copies (instead of 8) while a worker is Ready; no change without a worker. PPO's inputs show the pod state it was trained on (4 per machine), so its removal decision is the same as c1's |

Dropped: c2 (demand-only LSTM; no measurable gain over c1 in the twin, less accurate on validation: 9.38 vs 7.44 MAE),
RL v3, forecast-aware scale-down + minimum node lifetime. Offline evidence: . No candidate
is flagged as making SLA worse in the twin. c1b's latency benefit cannot be shown in the twin (it caps each machine at
4 useful copies); its evidence is the measured pilot1 per-node data.

**Selection rule (fixed 2026-11-25, before validation starts; the user's wording made exact):**
1. Validation run = b (HPA + ASG) and the candidates c0, c1, c1b, each on  with the run design of
   section 2 (b without W, each candidate with W), one run each, in the order b, c0, c1, c1b.
2. Metrics over the primary window **D + 20-min tail** (section 5): SLA seconds over target (15 s x samples with
   p95 > 300 ms), web-worker cost (worker hours x /bin/bash.0923/h, Pricing API), p95 max.
3. **Eligible** = the candidate's run completed and its **SLA seconds <= b's SLA seconds**.
4. Among the eligible, choose the **lowest worker cost**. **Tie-break:** if two eligible candidates are **within 3 % on
   worker cost** (|cost_x - cost_y| <= 0.03 x the lower of the two), choose the one with the **lower p95 max**; if
   that is equal too, the lower id (c0 < c1 < c1b). With three candidates within 3 % of the cheapest, all of them are
   compared on p95 max.
5. **No eligible candidate:** keep **c1** if its SLA seconds equal c0's, otherwise **c0**.
6. Write the inputs (every number above, per run), the rule's steps and the choice to
    and commit it **before the first final run starts**; the choice is
   then frozen (section 7).

## 7. Freeze (evening of 2026-11-26)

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
New schedule (2026-11-25, guide meeting cancelled):

| when (UTC) [IST] | what |
|---|---|
| night of 11-25 | implement c1, c2 (later dropped) and c1b as settings (c0 reproducible), offline evidence (`docs/candidates_offline.md`), agent severity fixes (display only), tests, new image, test pull, rollout with the loop OFF (`switch none`); validation pre-flight (section 10). **Stop and wait for the user's "go"** |
| before the validation setup | **show the estimated AWS cost vs the remaining credit to the user** (section 11) and wait for the go-ahead |
| 11-26 morning, start S (target ~11-25 23:30Z [05:00 11-26]) | validation setup (ASG 0 → 1 load generator; AWS commands shown first) |
| S + 0:30 → S + 9:10 | validation: b (85 min), c0, c1, c1b (3 × 145 min) = 8 h 40 |
| S + 9:10 → S + 10:15 | collect, report, teardown (ASG 0) |
| 11-26 evening [IST] | analyse, apply the rule (section 6), commit `final_selection.json`, freeze (section 7), set the chosen settings on the in-cluster loop, `loop_location none` |
| 11-27 02:30Z → 03:00Z [08:00 → 08:30] | **show the cost estimate vs remaining credit again**, download the reserved days, build `final_trace.json`, final setup + pre-checks (section 10) |
| 11-27 03:00Z → 18:45Z [08:30 → 00:15 11-28] | 9 runs (option B): r1 a, b, c; r2 c, b, a; r3 b, c, a |
| 11-27 18:45Z → 21:15Z [00:15 → 02:45] | fault comparison vs plain Kubernetes (section 9) |
| 11-27 21:15Z → ~22:30Z [02:45 → 04:00 11-28] | collect, teardown, verify ASG 0, `pilot_aws.sh remove` (with slack) |
| 11-28 | results and report; final teardown; **stop the server** (AWS change, shown first) |

The validation must end, and its teardown finish, before the 11-26 evening analysis; with S = 23:30Z it ends ~09:45Z
[15:15]. If the final runs start late, every row moves by the same amount and the fault phase is shortened first (section 4).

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
   Fixed in the manifests (commit c30d93a); applying it to the cluster was approved on 2026-11-25. Still required: run
   the teardown on the 10-min test and confirm ASG 0.
2. **Report bug:** `experiments/pilot_report.py` compared `db_actions.ts` (space) with ISO `T` bounds, so Ours' agent
   actions were counted under b. Fixed in c30d93a (both parsed as timestamps, test added). Still to add: the tail
   window and the D-only / first-120-s variants.
3. `tests/test_night3_trace.py` passes with `final_trace.json`; `validation_trace.json` replays no reserved day.
4. `pilot_finish.sh precheck`-style checks: ASG 0, only the server, web v1.1 × 3, Locust/cycler 0, no HPA, no scaling
   policy, loop `none`, no pending actions, budget read.
5. **Cost check:** the budget is re-read (`describe-budgets`, read-only) and the section 11 estimate is shown to the
   user against the remaining credit; no run starts without their go-ahead.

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
| final, option A for reference: load generator ~17.5 h + web worker ≤ 2.1 h × 6 runs + ~1.5 h for the fault phase (incl. the replacement after stop-node) | 17.5 + 14.1 | ≈ $2.92 |
| contingency: one re-run (2 workers × 2.4 h) | 4.8 | ≈ $0.45 |
| server, 11-25 to 11-28 (runs anyway; 4 days with the new schedule) | 96 | ≈ $10.51 |
| detailed monitoring + target-tracking alarms during a/b | not priced from the Pricing API here | check the budget after validation |
| **total incl. the server** | | option B (chosen) ≈ $10.6 with 2 server days; **≈ $15.9 with the 4 server days of the new schedule** [E]; recomputed from a fresh budget read in the pre-flight |

Validation with b + c0, c1, c1b is the same 4 runs as above (b is shorter without W, so ≤ $1.77).
**Before each night, the budget is read again and this table is recomputed and shown to the user against the
remaining credit; no run starts without their go-ahead (decision 4).**

That is well inside the remaining ~$56 to the $100 alert. The worst real risk is a stuck worker after a failed
teardown (9.2 h ≈ $0.85 in pilot1), which item 10.1 guards against.

## 12. Decisions (made by the user on 2026-11-25)

1. **Option B:** 3 repeats per method, no warm-up for the baselines; every method starts from the same size on the
   same trace (sections 2, 4).
2. **Candidates:** c1 (node-add lead-time fix) is allowed; RL v3 is dropped. Validation candidates: c0 (current
   hybrid_p1), c1 (+ lead-time fix), c2 (+ demand-only LSTM with a trust gate calibrated on validation). The final
   version is chosen by the fixed rule (lowest cost with SLA no worse than HPA + ASG on validation), decided and
   committed before any test run (section 6).
3. **Window:** D + the 20-min tail for every method (sections 2, 5).
4. **AWS approved:** worker group max 2 for both nights, the AWS target-tracking policy during a/b, detailed monitoring
   and the separate pilot group (`capstone-pilot-asg`) as in pilot1, and `stop-node` in the fault phase. Condition:
   the estimated AWS cost vs the remaining credit is shown to the user before any run starts (sections 10.5, 11).
   Each AWS command is still shown before it runs.

Superseded on 2026-11-25: the guide meeting was cancelled. Candidates are implemented and tested offline on the night
of 11-25, validation runs on the morning of 11-26 (IST), the final runs on 11-27 (section 8).

Decided on 2026-11-25 (second message): drop c2; add c1b = c1 + 10 app copies while a worker is Ready; validation
candidates b, c0, c1, c1b; the selection rule of section 6 (lowest worker cost with SLA seconds no worse than b; 3 %
cost tie -> lower p95 max; none eligible -> c1 if it equals c0 on SLA, else c0). Validation planned for the morning of
11-26 IST (or earlier the same night if everything is ready).

## 13. Harness changes from the offline dry run (2026-11-26, before any final run)

`docs/final_run_checklist.md` has the commands, checks and failure rules. These changes concern the driver, the scripts
and the fault injection only. The methods, the candidates, the selection rule and every metric definition are
unchanged.
- **One Job runs all 9 runs.** Entries are `<method>@<repeat>`. `final_trace.json` holds one 3-day block per repeat
  (W, D, the next day), and each run replays its own block.
- **The start state is checked at every D start.** One repair is attempted. A failed check makes that run "failed:
  start state" (section 4 rule).
- **The fault phase runs in-cluster after the last run** (`experiments/faultcmp.py`), with a fixed slot order:
  brute-force plain → ours (Ours' 30-min block would otherwise already stop the plain attack), broken-deploy ours →
  plain, memory-leak plain → ours, stop-node ours → plain (last: it is dropped first when time is short).
- **Observation window.** Every slot observes the full 10 min from START, then resets. The recovery time is polled
  every 5 s.
- **Memory-leak injection = /leak calls until the first OOMKilled** (superseded 2026-11-27, see below; at most 240), for both conditions. The fixed 60
  calls may not reach the limit while Ours runs 8–10 copies with a worker (twin, SIMULATION).
- **Correction 2026-11-27 (user decision, before any final result exists): the memory-leak injection is the realistic
  one of the Day 7 re-test.** v1-leaky is deployed for both conditions and `/leak?mb=20` is called once a second for the
  whole observation window while the Deployment runs v1-leaky, so the leak repeats after every OOM restart. The calls
  stop as soon as the image is no longer v1-leaky (Ours rolled back; `/leak` exists in v1.1 too), and the slot's reset
  restores v1.1. Reason: in the second short test (finaltest2) "until the first OOMKilled" produced a single OOM, and the
  frozen recovery rule answers that with "wait" ("single OOM: the kubelet already restarted the container"; rollback
  needs >= 2 restarts or >= 2 OOM pods), so neither condition could recover and the comparison measured nothing. The
  recovery definition (section 9) is unchanged. Driver only, no decision code.
- **Other fault-phase fixes from the live short tests (2026-11-26/27, driver only):** no Ours slot starts while the
  plain brute-force attack is still in the security agent's 10-min login window (+60 s); a brute-force slot errors if
  the attacker is already blocked when it starts, and is flagged `contaminated` if fewer than half its logins got a
  401. The fault budget is the expected phase length (`faultcmp.py typical`) + 20 min. The fault phase can also run on
  its own as a separate Job (`./experiments/pilot.sh faults <run>`): for the live test and as the backup if the final's
  fault phase fails.
- **stop-node from the cluster needs `ec2:StopInstances`** on `capstone-workers` instances only
  (`scripts/pilot_aws.sh apply-faults`, removed by `remove`). Without it the pair is skipped with that reason.

## 14. FROZEN 2026-11-26 (approved by the user): Ours = c1b on image c369348

Full record: `experiments/results/final_freeze.json`; git tag `final-freeze-2026-11-26` (local, not pushed). From now
on, nothing in this list changes until the last final run is collected.

**Selection.** val1, fixed rule (section 6): every candidate had 0 SLA s (= b). The cheapest was c1b at $0.0631, and
no other candidate was within 3 %.
- Note: c0's and c1's W → D worker removal failed (drain 404), so the test setup's worker was charged to them for about
  5 min.
- Without that charge, c1 costs $0.0630, which ties with c1b (within 3 %). The p95 max decides (210 vs 270 ms), so the
  choice is the same.

| item | frozen value |
|---|---|
| image | `shrinivas02/ai-manager:c369348`, digest `sha256:f154de4ff24a4c089e062a2ee16afc314a6fb332715910eb5715c20378394d36` |
| vs validated a9e94d1 | only `backend/llm.py` (Ask-the-AI retrieval fix); `agents/`, `core/`, `ml/`, models, margins byte-identical |
| c1b loop settings | `NODE_FORECAST_HORIZON_S=180`, `PODS_WITH_WORKER=10`; `hybrid_p1`, forecaster `seasonal_naive`, autonomous, 30 s |
| `rl_hybrid_p1_seed0.zip` / `_obsnorm.json` | `217b7b83…478a` / `63c189b3…4d2e` |
| `rules_v2.json` / `twin.json` | `84c6220a…c2c1` / `2089e181…35b1` |
| `night3_forecast_margins.json` | `678f5492…a49b` |
| `anomaly_iforest.joblib` / `.json` | `8267fb89…884b` / `e88e228d…135a` |
| web v1.1 / Locust 2.47.0 | `sha256:eee53af7…dee7f1a5` / `sha256:90fdf5b9…a42cc3` |
| baselines | a, b and the target tracking as in section 1 (values in `final_freeze.json`) |
| traces | `validation_trace.json` `add905e3…ccae`; `final_trace.json` hash added when it is built; builder `ffb8f638…09b9` |

The experiment driver and scripts (harness) are not frozen: driver-only fixes are allowed and listed in section 13.
