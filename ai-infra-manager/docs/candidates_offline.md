# Final-experiment candidates: offline evidence (2026-11-25)

Implemented on the night of 11-25, before the validation run. **Everything in sections 2 to 4 is an ESTIMATE**: the
digital twin, not a live run. Numbers marked **[M]** are measured; source files are named. No reserved day
(2026-11-14..21) was used. The trace loader asserts it, and the traces are the pilot1 trace (Night 4 days 1–2 plus the
injected spike), Night 3 days 1–11 and Night 4 days 1–11. No results file was edited: the new files are
`experiments/results/candidates_offline.json` and `experiments/results/c2_demand_only_calibration.json`.

## 1. The candidates (settings; c0 is the default and unchanged)

| id | settings on the loop | what changes |
|---|---|---|
| c0 | none (`node_forecast_horizon_s` unset, `forecaster=seasonal_naive`) | the live hybrid_p1, exactly as deployed |
| c1 | `NODE_FORECAST_HORIZON_S=180` | the **worker request** looks only 180 s ahead in the forecast. Affects rules v2 step 2 and the twin override's add-a-worker branch. Pod targets, scale-down and the PPO features keep the 10-min forecast. |
| c2 | c1 + `FORECASTER=lstm_demand_only` | the demand-only LSTM (plan c's model, not retrained) as the live forecaster, with its own margins and trust gate |

**Why 180 s** (measured start-up, request to the first web pod Ready on the new worker):
- **[M]** pilot1 Ours: 78 s (01:20:08 request; pod in the 15-s sample at 01:21:26; `planb_samples.csv`).
- **[M]** pilot1 AWS-triggered adds: about 60–65 s after the alarm.
- **[M]** Day 4: 129.7 s, with the same "pods follow on the next pass" behaviour (`day6_delays.json`).
- The longest of these is 129.7 s. Adding one 30-s loop pass for decision timing gives 160 s; rounded up to a whole
  minute, that is 180 s. The forecast curve has 15-s steps, so 180 s means its first 12 points, minus the same
  validation margin c0 uses.

**c2 calibration** (Night 3 validation days 8–9 only, the same rule as the live models; `c2_demand_only_calibration.json`):
- Validation MAE: mean 9.38 req/s, 12.97 at 10 min. Seasonal naive on the same windows: 7.44 and 7.49.
- Trust-gate limits (99th percentile, rounded up): error ratio 2.4, pattern deviation 0.19.

## 2. Method

`python -m experiments.candidates_offline` runs the real live policy object every 30 s in the twin:
- `agents/policy_v2.ScalingPolicyV2("hybrid_p1")`: rules v2 + twin override + PPO removal.
- The twin: v1 queueing + the v2 transient terms, as `ml.rl2.compare`, at nominal capacity (k 1.0) and pessimistic
  capacity (k 0.8).
- The forecast comes from the live `predict_live`, margins and trust gate included, on each day's own past: the
  previous day plus the current day up to "now".
- Baseline: AWS-like target tracking in the same twin (`ml.rl.AWSTargetTracking`), the node part of methods a and b.
- Start: 3 app copies and no web worker, as in the protocol.

**Check against reality:**
- On the pilot1 trace the replayed c0 requests the worker at D + 12.5 min. **[M]** The live pilot1 request was D + 13.1.
- The twin's AWS-like baseline is **earlier** than the real one: 15.5 vs **[M]** 18.2 and 19.0 min. On 7 of 22
  days it adds at minute 0 because of the starting CPU. So the measured a / b times are the reference for the
  baselines; the twin's numbers are for comparing our variants.

## 3. Results [E] (per measured day; means over the days of each set)

| trace set | variant | worker requested (D + min) | worker-hours | worker $ (sum) | SLA min k 1.0 / k 0.8 (sum) | p95 max (ms) | pod changes | node changes |
|---|---|---|---|---|---|---|---|---|
| pilot1 D | AWS-like (twin) | 15.5 | 0.742 | 0.0684 | 2.0 / 3.5 | 580 | 2.0 | 1.0 |
| | c0 | 12.5 | 0.750 | 0.0692 | 2.0 / 3.5 | 580 | 2.0 | 2.0 |
| | **c1** | **19.0** | **0.642** | **0.0592** | 2.0 / 3.5 | 580 | 2.0 | 2.0 |
| | c2 | 19.0 | 0.683 | 0.0631 | 2.0 / 3.5 | 580 | 2.0 | 1.0 |
| Night 3 days 1–11 | AWS-like (twin) | 12.8 (0.0–16.0) | 0.756 | 0.767 | 8.0 / 12.0 | 478 | 2.4 | 1.4 |
| | c0 | 14.4 (11.5–20.5) | 0.739 | 0.750 | 8.0 / 12.0 | 478 | 2.0 | 1.5 |
| | **c1** | **19.2 (18.5–20.5)** | **0.658** | **0.668** | 8.0 / 12.0 | 478 | 2.0 | 1.5 |
| | c2 | 19.2 (18.5–20.5) | 0.651 | 0.661 | 8.0 / 12.0 | 478 | 2.0 | 1.9 |
| Night 4 days 1–11 | AWS-like (twin) | 9.9 (0.0–16.0) | 0.771 | 0.782 | 11.0 / 11.5 | 388 | 2.7 | 1.7 |
| | c0 | 13.5 (11.5–21.0) | 0.752 | 0.763 | 11.0 / 11.5 | 388 | 2.0 | 1.5 |
| | **c1** | **19.1 (18.5–21.0)** | **0.658** | **0.669** | 11.0 / 11.5 | 388 | 2.0 | 1.5 |
| | c2 | 19.2 (18.5–21.0) | 0.655 | 0.665 | 11.0 / 11.5 | 388 | 2.0 | 1.6 |

- **c1 vs c0 [E]:** −0.08 to −0.11 worker-hours per measured day (−11 % to −14 %), about $0.008–0.010 per day. On the
  pilot trace this is −0.108 h; the measured gap to HPA + ASG in pilot1 was 0.071 h (`pilot_diagnosis.md`).
- **SLA: no candidate makes SLA worse.** On every one of the 23 days, at k 1.0 and k 0.8, c1 and c2 have the same SLA
  minutes and the same p95 max as c0. The minutes that remain are at the flash sale or spike, and are the same for
  every policy, including the baseline. The twin is optimistic on fast ramps (Day 6), so these minutes say nothing
  about the absolute live SLA, only that c1 and c2 do not differ from c0 here.
- c1 requests the worker **10.25–12.75 min before the flash sale** starts, on all 23 days. Its request is triggered by
  the 2-min projection (rules v2 step 2, trigger `rules_v2`), not by the 3-min forecast.
- **c2 ≈ c1.** The worker is requested at the same time; a few days differ only in when PPO removes the worker, in the
  last 3 minutes of the 60-min day. That is censored by the end of the day: no flapping, no extra adds. c2 has no
  measurable gain over c1. Its model is less accurate on validation (9.38 vs 7.44 MAE), and PPO was trained with
  seasonal-naive forecasts in its features.
- The forecast was untrusted on 29–34 % of passes (seasonal naive) and 28–41 % (LSTM), mostly in the first 10 min of
  each day, where the trust check lacks history, and around the flash sale.

**Risk of c1 (not seen in these 23 days):** on a day where the flash sale is the *first* time demand passes 60 % of
the server's planned capacity, c1 sees it only 3 min ahead. The worker would then be Ready about 1–2 min before the
flash sale instead of about 8 min. The twin override (pods to full, then a worker) still applies.

## 4. The pilot1 spike: why Ours peaked at 241 ms (HPA + ASG: 194 ms), and an optional c1b [M]

Per node at the spike (D + 46–48 min, `planb_samples.csv`):

| method | server: copies / req/s / p95 | worker: copies / req/s / p95 |
|---|---|---|
| a Threshold + ASG | 6 / 176–190 / 185–213 ms | 4 / 104–122 / 145–157 ms |
| b HPA + ASG | 6 / 163–185 / 178–212 ms | 4 / 114–123 / 147–183 ms |
| c Ours | **4** / 140–155 / **224–246 ms** | 4 / 136–155 / 200–250 ms |

Ours ran 8 copies (pods mode "full" = 4 per machine); the baselines ran 10, with 6 on the server. At about the same
total traffic, each of our copies carried about 36 req/s against about 29. The baselines' 6 copies on the server
served more traffic at a lower p95 than our 4 did. So the measured "4 useful copies per machine" limit (overload1, old
probe settings) did not hold here.

**Proposed c1b (not implemented, not in validation unless you approve):** while a worker is Ready, target the
guardrail maximum of 10 copies instead of 8. Server-only phases stay at 4, which already meets this traffic.
- Cost: **none**. Copies are not billed, and the machines are the same.
- Pod changes: the same number (4 → 10 instead of 4 → 8).
- Pod-hours: about +2 copies × the worker's lifetime (about 0.8 pod-hours per day).
- It touches three places that assume 4 per machine:
  - the rules' "full" target;
  - the twin override's `full_pods`;
  - the rule that scales copies back to 4 × machines, which would otherwise undo the 10 at once.
- **Evidence is only the measured pilot1 per-node data (n = 1 per method).** The twin cannot evaluate it: twin v1 caps
  each machine at 4 useful copies.
- Risk: memory and CPU requests on the server at 6 copies. The baselines ran it in pilot1 without restarts **[M]**.
- If approved, it would need its own validation slot (+145 min).

## 5. "Add 1 app copy" on every check at near-zero traffic (explanation only, not changed)

- **Cause:** rules v2 runs in pods mode "full". The always-on server's copies are treated as free, so the target is
  4 copies per Ready machine at any traffic. The cluster's default is 3 (`target-app` manifest), so the rule proposes
  3 → 4.
  - In **autonomous** mode it executes once and then holds at 4. **[M]** pilot1 action 6556, 01:07:12, 8 s into D:
    "scaled web 3 -> 4".
  - In **recommend** mode nothing executes. Recommendations do not start a cooldown, and the "no repeats" rule only
    skips *executed* proposals, so the same recommendation is written on every check. That is what the live loop
    showed.
- **Cost:** none (server copies are not billed).
- **Stability:** one change per run, at the start.
- **Pod-change metric:** Ours always pays one change at the start of D, because every method starts at 3 copies.
  **[M]** In pilot1 that was 1 of Ours' 3 changes (3 → 4, 4 → 8, then back to 4 after the worker left), against 8
  for each baseline. It also adds about 1 pod-hour per measured hour (4 vs 3 copies on the server); pods are free.
- **Fix:** none proposed for the experiments.
  - Starting every method at 4 would just move the change to the baselines: HPA (minimum 3) would scale 4 → 3.
  - Starting only Ours at 4 breaks "the same starting size for every method".
  - The repeated recommendation in recommend mode is cosmetic. It could be de-duplicated on the dashboard later; that
    does not change any result.

## 6. Recommendation for the validation run

- **Run c0 and c1.**
  - c1 is the only change with a clear estimated gain: −11 to −14 % worker-hours, with no SLA difference on any of
    the 23 days. It is a one-setting change, and c0 stays exactly reproducible.
- **Drop c2.**
  - It brings nothing measurable over c1 in the twin.
  - Its forecaster is less accurate on validation.
  - It adds a new model under PPO's features.
  - It costs a 145-min validation slot.
  - If kept, the protocol runs it as decided; the selection rule would choose between c1 and c2 on cost alone, since
    their worker-request times are equal.
- **c1b only with your approval:** measured evidence n = 1, and the twin cannot evaluate it.
