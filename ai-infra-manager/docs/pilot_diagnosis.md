# Pilot1 diagnosis: why "Ours" used ~10 % more worker cost than HPA + ASG

Written 2026-11-24, analysis only (no change to the cluster, loop, policy, models or `experiments/results/`).
Data: `experiments/results/pilot_pilot1/` (planb_samples.csv, planb_events.jsonl, asg_activities.json, db_actions.csv,
db_loop_passes.csv, pilot_metrics.csv, pilot_report.json). The protocol is in `docs/pilot_protocol.md`.
No reserved day (2026-11-14..21) was used. Everything marked **[M]** is measured from those files. Everything marked
**[E]** is an estimate: an offline replay of recorded request-rate series through the live rule code, not a live run.

## 1. Result in one paragraph

The whole extra cost comes from one decision. **[M]** At 01:20:05Z (D + 13.1 min) Ours added the web worker
*proactively*: demand was 38 req/s, and the seasonal-naive forecast's conservative 10-minute peak was 125.6 req/s, just
above the 124.8 req/s node threshold (60 % of the server's planned 208 req/s). The forecast was right: demand passed
124 req/s at 01:28 and peaked at 140–150 req/s. The lead time was the problem. The rule looks **10 min** ahead, but a
worker is Ready **82 s** after the request ([M], pilot) or 48–54 s after it (Day 7). AWS target tracking added its
worker at D + 18.2 min in (a) and D + 19.0 min in (b), about 5–6 min later than Ours. Neither baseline had an SLA
problem from that later add: (b) had 0 s over target, and all 45 s of (a)'s violations were in the first 45 s of D (see 2.4).
Ours removed its worker 2.3 min before the end of D. The baselines never removed theirs within D, so the measured
window **censors** their scale-in (2.5). Ours did not keep the worker longer, did not remove it later, and no minimum
node lifetime was involved.

## 2. Measured breakdown (D = the measured hour of each method)

### 2.1 Per method, D only [M]

| | a: Threshold + ASG | b: HPA + ASG | c: Ours |
|---|---|---|---|
| D window (UTC) | 2026-11-22 20:56:57 – 21:56:57 | 22-11 23:01:57 – 23-11 00:01:57 | 2026-11-23 01:06:57 – 02:06:57 |
| SLA seconds over target (p95 > 300 ms) | 45 | 0 | 0 |
| p95 median / max (ms) | 121.3 / 455.7 | 123.3 / 193.7 | 133.3 / 241.1 |
| served req/s, mean | 123.2 | 123.1 | 123.1 |
| **web-worker hours** (report rule: 15 s × (ASG instances − load generator)) | 0.708 | **0.696** | **0.767** |
| web-worker cost at $0.0923/h | $0.0654 | $0.0642 | $0.0708 (+10.3 % vs b, +8.3 % vs a) |
| web-worker hours with ≥ 1 web pod Ready on the worker | 0.683 | 0.671 | 0.729 |
| web-worker vCPU-hours (2 vCPU × worker-hours) | 1.416 | 1.392 | 1.534 |
| **pod-hours** (spec / available) | 8.592 / 8.400 | 8.746 / 8.521 | **7.062 / 6.979** |
| pod-hours on the worker | 2.688 | 2.663 | 2.917 |
| **CPU-core-hours requested** (web pods × 200m) | 1.718 | 1.749 | **1.413** |
| **CPU-core-hours used** (web containers, cAdvisor) | 1.905 | 1.887 | 1.892 |
| pods min–max / pod changes | 3–10 / 8 | 3–10 / 8 | 3–8 / 3 |
| ASG instance-count changes in D | 2 | 2 | 3 |

Computed from `planb_samples.csv` (240 samples of 15 s per method). The first ~4 samples of every D still count the W
worker while it drains (removed 7 s after D starts), so ~0.017 h of each method's worker-hours belong to the boundary.
That share is the same for all three methods.

Ours used **19 % fewer pod-hours and 18–19 % fewer requested CPU-core-hours** than both baselines, with the same CPU
actually used (1.89 core-hours) and the same throughput. Pods on the server cost nothing extra (the server runs anyway),
so the dollar difference is worker time only.

### 2.2 Worker timeline [M] (ASG activity history + events + loop passes)

| method | worker added (decision → instance start) | web pods Ready on it | removed | in D |
|---|---|---|---|---|
| a | AWS alarm 21:15:07 (**D + 18.2 min**) → i-03eaded25efe5c4a2 started 21:15:15 | 21:16:12 (1 pod), 4 pods 21:17:57 | **not in D**: kept until the b-boundary teardown 23:02:03 (it was b's W worker) | 41.8 min |
| b | AWS alarm 23:20:56 (**D + 19.0 min**) → i-0b191cc0d061f50c9 started 23:21:00 | 23:21:57 (2 pods), 4 pods 23:22:57 | **not in D**: kept until the c-boundary teardown 01:07:03 (it was c's W worker) | 41.0 min |
| c | agent `scale_nodes +1` 01:20:05 (**D + 13.1 min**, action 6557, *proactive*) → i-061b9d78552da80e8 started 01:20:16 | 01:21:27 (4 pods; pods 4 → 8 at 01:21:07) | agent `scale_nodes −1` 02:04:38 (**D + 57.7 min**, action 6559, PPO P(remove) 0.61), terminated 02:04:44 | 44.6 min |

Every method's W worker was removed at its boundary (audited teardown actions 6553/6554/6555, 7–8 s after D started).

### 2.3 Pod count over time [M] (change points of `replicas_spec`, D-relative minutes)

- **a**: 8 → 3 (boundary, +0.1) → 4 (+1.1) → 5 (+2.1) → 6 (+13.6) → 7 (+14.6) → 8 (+15.6) → 9 (+17.1) → 10 (+20.6),
  then 10 until the end (CPU < 40 % for 5 min never happened).
- **b**: 8 → 3 (+0.1) → 6 (+0.6, HPA) → 5 (+7.9) → 6 (+13.4) → 7 (+14.4) → 8 (+16.1) → 9 (+17.1) → 10 (+20.6), then 10.
- **c**: 8 → 3 (+0.1) → 4 (+0.4, rules v2 fills the server) → 8 (+14.1, full pods once the worker is Ready), then 8.
  After the worker removal at +57.7, available pods fell to 6 with spec 8 until the end of D.

### 2.4 Where the SLA seconds were [M]

- a: 20:57:12, 20:57:27, 20:57:42 (D + 0.25..0.75 min). p95 was 347 / 413 / 456 ms at 63 → 37 req/s, right after the
  boundary cut 8 → 3 pods while the W worker was draining. It is a boundary artefact, not the autoscaler's add timing.
- b, c: none. Flash sale (D + 30..37 min, ~240 req/s): p95 max 147 (a) / 148 (b) / 191 ms (c). Injected spike
  (D + 44..58 min, ~300 req/s): p95 max 190 (a) / 194 (b) / 241 ms (c). Ours ran 8 pods (4 per node) where the
  baselines ran 10, so its p95 was higher but still under 300 ms.

### 2.5 The censoring of the baselines [M] + [E]

[M] Target tracking never scaled in during D: the server's CPU (node exporter, the ASG metric's source) stayed at
mean 0.74, min 0.57–0.59 in the last 5 min of D for both (a) and (b), and the tracking policy was deleted at the end of
D. [E] Target tracking scales in only after its low alarm has held for ~15 one-minute datapoints, so any extension of
the measured window would have charged the baselines at least ~15 more worker-minutes, while Ours was already at 0.
The pilot's fixed 60-minute window therefore favours slow scale-in. `docs/final_protocol.md` adds a measured tail.

## 3. Why the proactive add happened [M] (loop pass 01:20:05, decision 7355)

```
policy hybrid_p1: demand 37.9 req/s (5-min 27.6), projected 120 s 48.2, forecast peak 10 min (conservative) 125.6
rules v2: planned demand 126 req/s (projected 48, forecast 126) > 60% of the server's 208
proactive: without the forecast the rules would not scale up now
```

- Forecast at that pass: seasonal naive, peak 133.07 req/s at +600 s, minus the validation MAE 7.49 = 125.58 > 124.8,
  **trusted** (backtest error ratio 0.22, pattern deviation 0.065).
- Forecast trust over c's D: untrusted 01:07–01:14 (the W → D boundary breaks the "same as yesterday" check), trusted
  01:15–01:53, untrusted 01:54–02:04 (the injected spike is not in yesterday's data), trusted again from 02:04:35.
- Rules v2 (`agents/rules_v2.py`, step 2) uses `max(projected over 120 s, conservative forecast peak over the next
  10 min)`. `lookahead_s = 120` for the projection already matches the node-join time. The forecast term has no such
  limit, so any accurate forecast of a crossing up to 10 min ahead triggers the worker up to 10 min early.
- The worker was needed for capacity only from the flash sale on. Demand first exceeded 208 req/s at D + 32.25 min in
  all three replays. The 60 % threshold (124.8) was crossed at D + 21.25 / 22.0 / 21.5 min (a / b / c replays).

## 4. Candidate fixes: estimated saving and SLA risk [E]

Method (scratchpad script, not committed): the live rule (`rules_v2` step 2 with the live forecaster code
`ml.forecast_night3` trust check and margins) replayed every 30 s on recorded 15-s request-rate series. Series used:
the three pilot1 replays of the same W + D trace (pilot_metrics.csv) and the **Night 3 validation days 8 and 9**
(`ml/data/collection_night3.csv`, each with the previous day as history). It models the add decision only. The worker is
taken as Ready 82 s after the request (pilot1, measured). No twin, no cooldown interplay. **Check: the replay of the
live setting adds at D + 13.5 min on the c replay; the measured add was D + 13.1 min** (one 30-s pass apart).

### 4.1 Node-add time per variant (D-relative minutes) [E]

| variant | pilot a replay | pilot b replay | pilot c replay | N3 val day 8 | N3 val day 9 |
|---|---|---|---|---|---|
| **live: seasonal naive, 10-min peak** | 12.5 | 12.0 | 13.5 | 12.5 | 13.0 |
| seasonal naive, 5-min peak | 17.5 | 17.0 | 18.5 | 17.5 | 18.0 |
| seasonal naive, 3-min / 2-min peak | 18.5 | 18.5 | 18.5 | 18.0 | 18.5 |
| demand-only LSTM, 10-min peak, gate calibrated on N3 validation | 18.5 | 18.5 | 18.5 | 18.0 | 18.5 |
| reactive only (no forecast) | 18.5 | 18.5 | 18.5 | 18.0 | 18.5 |
| *measured AWS target tracking (a / b)* | *18.2* | *19.0* | | | |
| demand first > 208 req/s (flash sale) | 32.25 | 32.25 | 32.25 | 32.25 | 32.25 |

Worker Ready before demand > 208: 17.4–18.9 min (live) vs 12.4–13.9 min (every other variant).

### 4.2 Fix 1: switch the live forecaster to the demand-only LSTM (plan c), trust gate calibrated on validation

- Calibration on Night 3 validation days 8–9 [E, computed here, not saved]: per-step MAE mean **9.38 req/s (12.97 at
  10 min)** vs the live seasonal naive **7.44 (7.49 at 10 min)**. Gate thresholds (p99 rounded up, the live rule):
  error ratio 2.4, pattern deviation 0.19.
- So on the live-like data the LSTM is **less accurate** than the forecaster it would replace. Plan c's 4.12 vs 4.53 was
  measured on pageview-derived days against the **weekly** seasonal naive, which needs 7 days of history the live loop
  does not have. Against the daily seasonal naive used live, plan c measured 6.92.
- Saving [E]: it adds at the reactive time on all five series. That is −5.0 min (c replay) / −6.0 to −6.5 (a/b) /
  −5.5 (N3 val) of worker per measured day, ≈ **0.08–0.11 h ≈ $0.008–0.010 per day**. But it gets there only because its
  larger margin (12.97) cancels the forecast. It removes the proactive behaviour rather than improving it.
- SLA risk: the same as reactive scaling, i.e. what the baselines did (b: 0 s). It also loses the anticipation of
  flash sales on days where the normal ramp stays below 124.8 req/s (none in these five series). Work: model loader for
  3 inputs in `predict_live`, margins file, gate thresholds, parity test, a new image, a live check.

### 4.3 Fix 2: forecast-aware scale-down + minimum node lifetime, tuned on validation

- Pilot c: PPO removed at D + 57.7 min (113 req/s, falling). The earliest pass where demand, its 120-s projection and the
  seasonal forecast **upper** bound (forecast + validation MAE, next 10 or 20 min, trusted) were all below 124.8 req/s
  was **D + 58.0** [E]. So a forecast-aware scale-down would have removed **0.3 min later**. Saving on pilot1: **none**.
- Upper bound for any removal rule: the last sample with demand > 208 was D + 53.25. Removing right after it saves ≤ 4.5
  min (0.074 h, $0.0069), with the SLA risk of removing between spike phases.
- Minimum node lifetime: no effect on these traces. Pilot c had one worker lifetime of 44.6 min. Day 7 (`day7_live.md`)
  had three, of 39–45 min each, and no flapping. Its value is protection against flapping, not cost.
- SLA risk: low (it only makes removal more conservative).

### 4.4 Fix 3: RL v3 with a penalty sweep

- In hybrid_p1, PPO owns **only worker removal**. The pilot's extra cost is in the **add**, which PPO cannot change.
  Upper bound on pilot1 is the same ≤ 4.5 min as 4.3.
- Day 6 v2 sweep [M, twin]: the X = 1 pick was $0.239 vs rules v2 $0.245 on validation (−2.4 %), and the other seed of
  the same setting cost $0.289 (+18 %). Seed variance is larger than the effect. 20 runs took 22:15–23:24 UTC (4 in
  parallel) plus evaluation.
- SLA risk: highest of the three. Pure PPO had 10 vs 3 SLA minutes on random spikes (Day 6). A new policy could not be
  checked live before the freeze.

### 4.5 A direct fix the list does not contain: match the forecast lookahead of the node add to the node-join time

Limit the forecast term in rules v2 step 2 to the next 2–3 min (≥ 82 s Ready + one 30-s pass), and keep the 10-min
forecast for pod targets and as a veto on scale-down. [E] It adds at D + 18.0–18.5 on all five series (−5.0 to −6.5
min of worker per day). The worker is still Ready 12.4–12.9 min before demand passes 208 req/s. Estimated pilot c
worker-hours: 0.767 − 0.083 ≈ **0.68 h**, which is below b (0.696) and a (0.708), with the same measured SLA behaviour as
b's add timing. It is a one-parameter change (`horizon` for the node rule, e.g. 3 min), tuned on Night 3 validation.
Live `planned()` in `agents/policy_v2.py` and the PPO features read `demand_peak_conservative` (10-min peak), so the
peak has to be taken from `forecast["rps"][:H]` in both places. A parity test must keep `rl2.Features` unchanged.
The risk is a day where a flash sale is the *first* crossing: the worker is then Ready ~1.6 min before it instead of
~8.6 min.

### 4.6 Summary [E]

| fix | est. worker saving per measured day | SLA risk | effort before Nov 25 |
|---|---|---|---|
| 4.5 lead-matched node-add horizon (not in the list) | 5–6.5 min (≈ $0.008–0.010) | low (same add time as the baselines; worker Ready ≥ 12 min before the flash sale here) | small: rule + live planned() + tests + image |
| 1 demand-only LSTM + val gate | 5–6.5 min, only by disabling the proactive add | low–medium (reactive; no flash-sale anticipation) | medium: loader, margins, gate, parity, image, live check |
| 2 forecast-aware scale-down + min lifetime | ~0 on pilot1 (+0.3 min); ≤ 4.5 min upper bound | low | small–medium |
| 3 RL v3 penalty sweep | ≤ 4.5 min upper bound; validation −2.4 % with ±18 % seed spread | high | large (training, selection, no live check) |

Per measured day, the whole gap to b is 4.25 min of worker (0.071 h, $0.0066). The censored baseline scale-in (2.5) is
worth more than any of these fixes, so the final protocol must measure it.

## 5. Other findings (read-only; for follow-up)

- **Report bug** (`experiments/pilot_report.py`, `agent_actions`): `db_actions.csv` timestamps use a space
  (`2026-11-23 01:07:12`) and the window bounds use `T`, so the string comparison attributed Ours' four agent actions
  (6556–6559) to **b**, and c shows `{}` in `pilot_report.json`. It must be fixed before the final report.
  `scripts/build_results.py` does not use `agent_actions`, so the Results page is unaffected.
- **Teardown failure [M]**: the final load-generator removal (action 6560, 02:07:04) failed with 403: service account
  `ai-manager-planb` may not create `pods/eviction` in namespace `ai-manager` (the loop pod was on the load-generator
  worker). The load generator i-022491c3f6ff26994 ran until **11:16:32Z** (ASG activity, read 2026-11-24), 9.2 h after
  the pilot. At $0.0923/h that is ≈ $0.85 [E from measured times]. ASG is 0 now (read-only check 2026-11-24).
- Ours ran 8 pods at the flash sale and spike, against 10 for the baselines (pods_mode "full" = 4 per node, max_workers 1).
  Its p95 max was higher (241 vs 194 ms), still below the SLA.
