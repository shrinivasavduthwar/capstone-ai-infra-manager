# Day 5: demand forecasting and anomaly detection (2026-11-18)

All numbers are measured on the saved data and models (`day5_forecast.json`,
`day5_forecast_v1_direct.json`, `day5_forecast_extra.json`, `day5_anomaly.json`, `day5_live.jsonl`,
`night3_forecast_select.json`, `night3_forecast_test.json`). Code: `ml/dataset.py`,
`ml/forecast.py`, `ml/forecast_night3.py`, `ml/anomaly.py`. One CPU machine (WSL, 16 threads),
PyTorch 2.15.0 (CPU wheel), scikit-learn 1.9.1.

Two forecasting cases:
1. **Night 3 - predictable demand** (real trace with daily seasonality, no saturation). Below.
2. **Night 2 - random spikes, saturated server** (the first Day 5 evaluation). Further down.

## Case 1: Night 3 - real daily traffic, no saturation (2026-11-17 22:23 to 11-18 10:23 UTC)

**Workload.** Hourly page views of German Wikipedia (Wikimedia Pageviews API, CC0) for 12
different real days (2026-11-02..13), each compressed to 60 min (one trace hour = 2.5 min), smooth
seeded noise (3 %), plus a recurring 2.5-min "flash sale" (+90 req/s at 12:30 trace time every day).
Offered load 17-302 req/s. Locust paced each user at 1 request/s (users = offered req/s) and
logged the offered rate every 15 s. Web fixed at 8 pods (4 on the server, 4 on one web worker),
Locust on its own tainted worker, cycler off, no agent. Source and build: `experiments/traces/`.

**Measured run** (`collection_night3_report.md`): 2,881 samples (12.0 h, 0 gaps), replicas 8 the
whole time, p95 max 206 ms (p50 131 ms), **0 SLA violations**, 0 restarts, 2,879 of 2,880 schedule
steps logged (the last step is the end of the schedule). **Served vs offered:** mean 118.87 vs
118.78 req/s (served/offered 1.0008), MAE 1.64 req/s after a 30 s lag (the 1-minute rate window):
served load = offered load, so the forecast target is the real demand.

A first 10-min test with Locust's `constant_throughput` pacing gave p95 0.36-0.47 s at ~145 req/s
with the nodes 40 % busy; with random-phase pacing (0.8-1.2 s gaps) p95 was 135 ms at the same rate
(A/B on 8 pods: think time 134 ms). The cause was not identified (not reproduced locally); the
night used the jittered pacing.

**Splits** (whole compressed days; a window belongs to the split of its 40 target steps, its 30-min
input may reach back into earlier days): train days 0-7 (2026-11-02..09, 1,761 windows), validation
days 8-9 (11-10, 11-11, 441 windows), test days 10-11 (11-12, 11-13, 441 windows).

**Models.** last value, moving average (5 min), linear trend (10 min), **seasonal naive** (value one
compressed day earlier for each future step), and LSTMs (2 x 64, residual: predict the change from
now) with time of day (sin/cos of the position in the compressed day): `lstm_tod` (inputs request
rate, CPU, p95, server CPU, time of day) and `lstm_tod_seasonal` (+ the seasonal values of the 40
future steps given to the output layer). 3 seeds each. **Choice rule, fixed before training:**
lowest validation MAE. Validation MAE: lstm_tod 6.94 / 7.09 / 7.56, lstm_tod_seasonal 6.82 / 6.65 /
**6.50** -> chosen `lstm_tod_seasonal`, seed 23. The test set was evaluated once
(`ml/forecast_night3.py test` refuses a second run).

| model | val MAE | val RMSE | **test MAE** | **test RMSE** | test MAE at 10 min |
|---|---|---|---|---|---|
| last value | 34.23 | 48.15 | 30.88 | 43.88 | 52.01 |
| moving average | 44.83 | 56.80 | 40.66 | 52.31 | 56.14 |
| linear trend | 52.99 | 69.54 | 45.84 | 60.26 | 73.56 |
| **seasonal naive** | 7.44 | 9.83 | **5.70** | **7.82** | **6.52** |
| LSTM + time of day + seasonal input (chosen) | **6.50** | **9.02** | 6.91 | 9.90 | 11.15 |

(req/s, all 40 steps; test demand averages ~119 req/s.)

**Early warning** ("demand will exceed the capacity of N pods within 10 min", N = 2/3/4 pods =
105.9 / 157.3 / 225.8 req/s measured; replicas were fixed at 8, so these are the thresholds an
autoscaler would face). Evaluated at origins below the threshold; lead is capped at the 10-min horizon.

| model | val P / R | val onsets warned (lead) | **test P / R** | **test onsets warned (lead)** |
|---|---|---|---|---|
| last value | - / 0.00 | 0/8 | - / 0.00 | 0/6 |
| moving average | 0.30 / 0.05 | 0/8 | 0.15 / 0.03 | 0/6 |
| linear trend | 0.50 / 0.39 | 4/8 (233 s) | 0.45 / 0.43 | 3/6 (155 s) |
| seasonal naive | 0.95 / 0.99 | 8/8 (593 s) | 0.84 / 1.00 | 6/6 (600 s) |
| LSTM (chosen) | 0.96 / 0.84 | 8/8 (503 s) | 0.83 / 1.00 | 6/6 (598 s) |

On the test days demand never crossed the 4-pod threshold (maximum 225.0 at a flash sale vs 225.8),
so every 4-pod alarm there is a false one: seasonal naive 42 (of its 46 false alarms on test),
LSTM 18 (of 48), linear trend 66; this explains most of the drop from validation precision. Per threshold on test: 2 pods seasonal naive P 0.97 / R 1.00, LSTM
1.00 / 0.99; 3 pods 0.99 / 1.00 vs 0.84 / 1.00.

**Flash sale anticipated?** For each flash sale: the earliest time before its start from which the
forecast continuously showed a rise of >= 45 req/s (half the +90) above the current demand.

| model | val day 8 | val day 9 | test day 10 | test day 11 | forecast peak 5 min before (test d10 / d11; actual 225.0 / 221.2) |
|---|---|---|---|---|---|
| last value, moving average, linear trend | not anticipated | not | not | not | 125.8-202.0 (no rise of 45) |
| seasonal naive | 555 s | 555 s | 555 s | 555 s | 234.8 / 225.0 |
| LSTM (chosen) | 540 s | 555 s | 600 s | 585 s | 216.5 / 212.1 |

**Conclusion (Night 3).** With predictable daily demand and served = offered load, forecasting works:
the two seasonal models anticipated all 6 test capacity crossings ~10 min ahead (the full horizon)
and every flash sale 9-10 min ahead, where last value / moving average anticipated none and the
linear trend 3 of 6 crossings (155 s) and no flash sale. On test the **simple seasonal-naive
baseline was the best model** (MAE 5.70 vs 6.91, at 10 min 6.52 vs 11.15); the LSTM had the
lowest validation error but did not keep that edge on the test days, and it under-forecast the
flash-sale peaks by ~9 req/s where seasonal naive over-forecast day 10 by ~10. The practical
choice for the decision agent on this kind of demand is seasonal naive (or the LSTM only with the
seasonal input). Limit: 12 compressed days; the "days" are replayed in 60 min each, so this tests
the method, not real-time daily operation.

### Decision: the live forecaster (2026-11-18)

On the test days **seasonal naive was slightly more accurate** (MAE 5.70 vs 6.91 req/s) and **both
warned of 6/6 capacity crossings and 2/2 flash sales about 10 minutes ahead**. The agent uses the
**Night 3 LSTM (time of day + seasonal input) live** because it matches seasonal naive on early
warning and can take richer inputs (CPU, latency, time of day) as the system grows; seasonal
naive is one setting away (`FORECASTER=seasonal_naive`). Live rules (`ml/forecast_night3.predict_live`):
- needs **one compressed day of history** (240 samples) in Prometheus; with less, or stale data,
  there is **no forecast** and the decision reasons say "reactive only";
- the error margin is the per-step **validation** MAE (`night3_forecast_margins.json`; LSTM 2.3
  req/s at 15 s to 8.5 at 10 min, seasonal naive 7.4-7.5); conservative demand = forecast peak -
  that margin, used only if above current demand (as before);
- measured 2026-11-18 on the idle cluster (0 req/s for the past hour): the LSTM still drew its
  learned daily shape (70 req/s peak). So the forecast is refused when the past day's mean demand
  is below 10 req/s (Night 3 trained on 17-302 req/s, daily means 112-135).
The Night 2 LSTM (`ml/forecast.py`, case 2 below) is kept as an archived result only.

**Day 8 planning:** experiments must replay **trace days the models have not seen** (Night 3 used
2026-11-02..13; the raw file also has 11-14 and 11-15), and each run needs a **warm-up of one
compressed day of history** before the measured part, so the forecaster has its seasonal input.
Set `FORECAST_DAY_ORIGIN_EPOCH` to the replay's TRACE_START so time of day lines up.

## Case 1b: Night 4 - frozen models on 11 unseen days (held-out, run once 2026-11-19 10:43 UTC)

Night 4 replayed 12 real days the models never saw: 2026-10-13..24, built with the same rules as
Night 3. Compressed day 0 is warm-up only; days 1-11 are scored, giving 2,561 forecast origins.
- Measured: 2,881 samples, 0 gaps, 5.37 M requests, 0 failures; served/offered 1.0009.
- 8 fixed pods; p95 max 217 ms, so 0 s above the SLA.
- Nothing was retrained or tuned: the Night 3 LSTM (seed 23) and the baselines were applied as frozen models.
- `python -m ml.night4_eval` was run once by the user. Result file: `day6v2_night4.json` ("forecasting").

| model | MAE | RMSE | MAE at 10 min |
|---|---|---|---|
| last value | 40.72 | 57.74 | 68.77 |
| moving average | 53.40 | 69.16 | 74.62 |
| linear trend | 60.60 | 83.79 | 97.03 |
| seasonal naive | 10.36 | 14.75 | **10.50** |
| **LSTM + time of day + seasonal input** | **8.95** | **13.55** | 11.48 |

(req/s, all 40 steps.)

Early warning, all thresholds: 54 capacity crossings (2/3/4 pods = 11/22/21).

| model | P / R | onsets warned (mean lead) | 2 pods P / R | 3 pods P / R | 4 pods P / R (onsets) |
|---|---|---|---|---|---|
| last value | - / 0.00 | 0/54 | - | - | - |
| moving average | 0.29 / 0.05 | 1/54 (135 s) | | | |
| linear trend | 0.60 / 0.42 | 32/54 (270 s) | 0.76 / 0.27 | 0.69 / 0.65 | 0.42 / 0.28 (10/21) |
| seasonal naive | 0.92 / **0.94** | **53/54** (555 s) | 0.96 / 0.98 | 0.93 / 0.95 | 0.90 / **0.90 (20/21)** |
| LSTM | **0.94** / 0.80 | 49/54 (499 s) | 0.99 / 0.96 | 0.91 / 0.97 | 0.94 / **0.56 (16/21)** |

**Flash sales anticipated:** both seasonal models anticipated all 11; the other three baselines anticipated none.
- Seasonal naive led by 555-570 s.
- LSTM led by 525-600 s.
- The LSTM under-forecast most peaks. Five minutes before, it showed 214-253 req/s against actual peaks of
  233-268.

**Reading (honest):**
- **The LSTM is the most accurate on average** (MAE 8.95 vs 10.36, RMSE 13.55 vs 14.75). This reverses the
  small Night 3 test result (5.70 vs 6.91, 2 test days); Night 4 has 11 scored days.
- **Seasonal naive is better at the 10-min horizon** (10.50 vs 11.48).
- **Seasonal naive has the higher recall** (53/54 vs 49/54). The difference is entirely at the 4-pod
  threshold, the evening peak plus flash sale: 20/21 vs 16/21. The LSTM's under-forecast of the highest
  peaks costs it there.
- **The LSTM raises fewer false alarms** at 2 pods (5 vs 20) and at 4 pods (28 vs 88), but more at 3 pods (73 vs 55).
- Both anticipate every flash sale ~9-10 min ahead. The non-seasonal baselines do not.
- **Live forecaster stays the Night 3 LSTM** (decided on validation, 2026-11-18). Seasonal naive remains
  one setting away (`FORECASTER=seasonal_naive`).
- **2026-11-20: live forecaster switched to seasonal naive** (setting `forecaster`; `lstm_night3` stays selectable).
  Reason: a **controller-induced feature shift** in the LSTM, found in the Day 7 live test. Pipeline parity was
  confirmed (`ml/forecast_parity.py`, `tests/test_forecast_parity.py`: the live and offline paths build identical
  inputs, max difference 0.0; outputs within 0.005 req/s). But on the SAME trace days (Night 4 days 9-11) the
  LSTM's MAE was 10.32 in the Night 4 run (8 pods spread, no agent) and 16.51 in the Day 7 run (the agent ran
  3-8 pods and moved web on and off the server), while served demand differed by only MAE 1.5 req/s. Swapping
  Day 7's server CPU busy and p95 into the Night 4 inputs reproduces most of it (15.78): the LSTM reads these
  configuration-dependent features as demand, and the agent's own scaling changes them. Seasonal naive uses
  demand only (9.27 vs 10.17 on the same days). Its trust gate was chosen the same way on Night 3 validation
  (p99: error ratio 2.7, pattern deviation 0.19); on Day 7 data it would be untrusted in 127 of 695 measured
  passes (LSTM: 322). PPO's training forecast was also seasonal naive minus its MAE (ml/rl.py), so live and
  training now match.
- **Planned 2026-11-24/25:** retrain the LSTM on demand-only, controller-invariant inputs (request rate + time of
  day + seasonal input; no CPU / p95 / node features) with months of Wikipedia pageview data, and choose between it
  and seasonal naive on validation only.
- **Limit:** compressed days of one website (German Wikipedia), at 8 fixed pods.

## Case 2: Night 2 - random spikes, saturated server (the first Day 5 evaluation)

## Data

| run | time (UTC) | rows (15 s) | load | probes |
|---|---|---|---|---|
| night1 | 11-14 18:59 - 11-15 08:35 | 3,231 (pause 19:12-19:21 excluded) | mixed_night, all normal (peak 60 users), cycler 2-6 pods | OLD: liveness 1 s x3, readiness 1 s |
| overload1 | 11-15 12:45 - 15:15 | 601 | mixed_overload, every segment above capacity (peaks 1.5 x server) | OLD (58 liveness restarts) |
| night2 | 11-15 17:24 - 11-16 04:24 | 2,641 | mixed_night2, 60/40 normal/overload | liveness 5 s x6, readiness 1 s (0 ready pods for 960 s during spikes) |

Labels per sample from the Locust segment lines: `overload_spike` (segment kind overload or shape
spike/spikes) or `normal`; `saturated` = server CPU >= 0.95 or p95 > 300 ms.

**Served vs offered load.** Locust users are closed-loop: each waits for the answer (plus 0.5-2 s)
before the next request. When the server saturates, users send fewer requests, so the measured
request rate is the load the server SERVED, not the load users would have offered. Handling:
(1) the models forecast served load, the same quantity the capacity model and the agents use;
(2) errors are reported separately for windows that contain saturated samples; (3) the early
warning compares with the measured SLA capacity (CAPACITY_RPS: 44.8 / 105.9 / 157.3 / 225.8 req/s
for 1/2/3/4+ pods), which served load does reach under overload. Effect: forecasts under-state
the true offered peak, and forecast errors are largest in saturated windows (below).
The probe changes between runs (old liveness in night1/overload1) mostly matter for anomaly
detection: overload1's liveness restarts are real restarts without a code fault.

**Splits (chronological, windows never cross a split or a gap):** train = night1 + overload1 +
night2 before 20:00 (4,454 rows, 1,575 overload/spike); val = night2 20:00-22:00 (480 rows, 196
overload/spike: "spikes" at 20:20, overload ramp at 21:12); test = night2 22:00-04:24 (1,539 rows,
640 overload/spike: spikes at 22:01, 22:46, 23:30, overload waves, plateau, ramps). Saturated
share: train 10 %, val 30 %, test 23 %.

## Forecasting (request rate and CPU cores, 10 min ahead from 30 min)

Input 120 steps (30 min), output 40 steps (10 min). Test: 1,380 windows (527 normal, 853 with
overload/spike in the horizon, 619 with saturated samples). MAE / RMSE over all 40 steps:

| model | req/s all | req/s normal | req/s overload/spike | req/s saturated | req/s at 10 min (MAE) | CPU cores all |
|---|---|---|---|---|---|---|
| last value | **40.6** / 73.5 | **18.8** / 38.9 | **54.1** / 88.4 | **68.7** / 105.5 | 69.3 | **0.241** / 0.382 |
| moving average (5 min) | 54.3 / 85.4 | 33.6 / 59.3 | 67.0 / 98.2 | 80.0 / 113.0 | 77.6 | 0.305 / 0.442 |
| linear trend (10 min) | 60.1 / 100.3 | 42.0 / 63.2 | 71.4 / 117.6 | 87.6 / 135.7 | 98.0 | 0.399 / 0.566 |
| LSTM v1 (absolute values) | 53.9 / 73.1 | 38.2 / 50.2 | 63.6 / 84.2 | 76.1 / 95.8 | 69.2 | 0.286 / 0.385 |
| **LSTM v2 (change from now, saved model)** | 41.9 / **67.3** | 18.9 / **32.6** | 56.1 / **81.6** | 70.7 / **96.2** | **68.7** | 0.306 / 0.393 |

- v1 learned absolute values and lost to last value on MAE (53.9 vs 40.6). v2 (predicts the
  change from the current value, weight decay, dropout 0.2) roughly ties last value on MAE
  (41.9 vs 40.6) and has the lowest RMSE (67.3 vs 73.5) and 10-min MAE (68.7 vs 69.3): it makes
  fewer large errors. For CPU cores last value is best (0.241 vs 0.306 MAE).
- Validation (used for choices; test was not used to choose): v2 MAE 46.0 vs last value 47.2,
  RMSE 63.9 vs 71.9 -> `beats_last_value_on_val = true`.
- Seed spread (v2, seeds 7 / 11 / 23): test MAE 41.9 / 51.8 / 56.3, val MAE 46.0 / 44.1 / 47.5.
  The training set is small (3,923 windows) and the result depends on the seed. The saved model is
  seed 7 (chosen before the seed test).
- Training: 26.6 s on CPU (early stop after 8 epochs).

### Early warning: "demand will exceed the current capacity within 10 min"

Evaluated at the 1,132 test moments where demand was still BELOW the capacity of the current
replica count; 314 of them were followed by demand at/above capacity within 10 min (8 onsets).
Alarm = forecast maximum over the next 10 min >= capacity.

| model | precision | recall | onsets warned | mean (median) lead |
|---|---|---|---|---|
| last value | - (never alarms) | 0.00 | 0/8 | - |
| moving average | 0.00 (36 false alarms) | 0.00 | 0/8 | - |
| linear trend | 0.63 | **0.42** | **7/8** | 330 s (345 s) |
| LSTM v1 | 0.63 | 0.25 | 3/8 | 450 s (420 s) |
| LSTM v2 (saved) | 0.75 | 0.01 | 2/8 | 22 s (22 s) |

Last value and moving average cannot warn by construction (they only reach capacity once demand
already has). Spike onsets in these runs come from a random seeded schedule, so they are not
predictable from the past 30 min; ramps are. On validation (3 onsets) the ranking is different
(moving average 2/3, linear trend 3/3 with precision 0.26, LSTM v2 0/3) and seeds 11 / 23 of the
LSTM warned 4/8 and 5/8 on test. **Conclusion: on this data no model gives a reliable early
warning; the simple linear trend gives the most warnings (7/8 onsets, ~5.5 min ahead, 37 % false
alarms). The "predict before overload" claim is only weakly supported.**

## Anomaly detection

Data exported read-only from Prometheus (`ml/data/anomaly_*.csv`, 15 s). Features: p95, CPU vs
request, CPU per req/s, memory per pod (share of 256 MiB), share of pods unavailable, restarts in
2 min, login failures/s, 5xx/s. Training = clean normal samples (night1 + night2 normal segments
before 22:00, 3,921 rows). Evaluation: 17 labelled faults (11 from fault_log.csv on 11-15, 6 Day 4
live), 899 held-out normal samples (night2 normal after 22:00) and 1,842 overload-without-fault
samples (overload1, night2 overload segments, Day 4 a, a2). Threshold for the forest: 99.5th
percentile of the training scores. Detection delay = first flagged sample after the fault start.

| detector | faults detected | sample recall | precision (all held-out rows) | precision (without overload rows) | median delay | FP rate normal | FP rate overload, no fault |
|---|---|---|---|---|---|---|---|
| Isolation Forest v1 (8 features) | 3/17 | 0.13 | 0.02 | 0.29 | 26 s | 5.1 % | 63 % |
| Isolation Forest v2 + range check | 11/17 | 0.39 | 0.07 | 0.51 | 26 s | 5.9 % | 68 % |
| range check alone | 11/17 | 0.39 | **0.10** | **0.67** | 26 s | **1.1 %** | **42 %** |
| threshold rules (baseline) | **12/17** | **0.45** | 0.07 | 0.67 | 28.5 s | 2.1 % | 71 % |

v1 problem (found from its evaluation, so v2 was designed after seeing it): in the clean training
data restarts and 5xx are always 0 and unavailable pods almost always 0. A forest cannot split on
a constant feature, so v1 never treated restarts as unusual. v2 = forest on the 5 features that
vary in normal operation + a range check (any feature above its maximum in the training data:
p95 0.689 s, CPU 2.46 x request, memory 0.316 of the limit, unavailable 0.5, restarts 0, login
failures 0.978/s, 5xx 0). The forest part alone still detects only 3/17; all of v2's extra
detections come from the range check.

Per fault (delay or missed):

| fault | samples | IF v1 | IF v2 + range | range only | threshold rules |
|---|---|---|---|---|---|
| day3 memory-leak 08:44 | 12 | missed | 43 s | 43 s | 73 s |
| day3 broken-deploy 08:53 | 10 | missed | 26 s | 26 s | 26 s |
| day3 fill-disk 09:01 | 9 | missed | missed | missed | missed |
| day3 fill-disk 09:09 | 8 | missed | missed | missed | missed |
| day3 kill-pod 09:16 | 4 | missed | missed | missed | missed |
| day3 brute-force 09:21 | 7 | 26 s | 26 s | 26 s | 26 s |
| day3 stop-node 09:31 | 32 | missed | missed | missed | 72 s |
| day3 memory-leak 09:45 | 13 | missed | 31 s | 31 s | 61 s |
| day3 broken-deploy 09:53 | 10 | missed | 22 s | 22 s | 22 s |
| day3 memory-leak 10:00 | 13 | missed | 40 s | 40 s | 70 s |
| day3 broken-deploy 10:07 | 10 | missed | 22 s | 22 s | 22 s |
| b broken-deploy | 19 | missed | 23 s | 23 s | 23 s |
| b2 broken-deploy | 25 | missed | missed | missed | missed |
| c memory-leak | 13 | missed | 58 s | 58 s | 58 s |
| d fill-disk | 19 | missed | missed | missed | missed |
| e stop-node | 23 | 7 s | 7 s | 7 s | 7 s |
| f brute-force | 12 | 31 s | 31 s | 31 s | 31 s |

- No metric-based detector sees fill-disk (the pod's /data usage is not in Prometheus on k3s and
  the ReplicaSet replaces the evicted pod at once) or kill-pod (healed in seconds). b2 was rolled
  back by the agent 9 s after the fault and the old pods kept serving, so the metrics never moved.
  These are caught by the failure agent (Kubernetes events / pod states), not by anomaly scores.
- Memory leaks: the range check flags them 30 s earlier than the 80 % memory rule (memory per pod
  above the training maximum of 0.316 of the limit).
- The Day 3 fault period had almost no traffic (median p95 in fault windows 0.018 s), so latency
  could not reveal those faults.
- Overload without a fault is flagged 42-71 % of the time by every detector (high p95, and old-probe
  restarts in overload1). This is why the anomaly score never triggers an action by itself.

Conclusion: on this data **the Isolation Forest adds no detection over a range check learned from
normal data; the learned range check has the lowest false-alarm rates; the hand-set threshold
rules detect one more fault (stop-node on 11-15) with more false alarms.** The live score uses
v2 (forest + range check) and reports which features are outside the training range.

## Integration and live check (RECOMMEND mode)

- Monitoring report: `forecast` (usable, peak, when, conservative peak, validation MAE at that
  step) and `anomaly_score` (score, threshold, anomalous, features outside the training range).
  An anomaly is listed in `problems` as evidence; the status is unchanged.
- Decision agent: needed pods from max(current demand, forecast peak - validation MAE at that step)
  when the forecast is usable (model beat last value on validation, input >= 95 % complete, last
  point <= 60 s old); the same forecast blocks a cost scale-down that would leave too few pods.
  The forecast and the anomaly score appear in every decision's reasons; the anomaly never acts.
- Live check 2026-11-17 20:55-21:05 UTC (`day5_live.jsonl`, 18 passes, 0 collector errors), web
  v1.1 x 3 on the server, Locust ramp 40 -> 330 users on its own worker, loop in RECOMMEND mode:
  - all 18 passes had a usable forecast; its peak was between 15.4 req/s below and 28.3 req/s
    above current demand, but peak minus the validation MAE at that step (5.9-65.2 req/s) was
    below current demand in all 18 passes, so the forecast never changed a recommendation. With
    errors this size it is used conservatively, as intended.
  - recommendations: scale_pods 3 -> 4 at 117 req/s (p95 297 ms), scale_nodes +1 from 154 req/s
    (p95 675 ms); nothing executed (status `recommended`).
  - the anomaly score marked 13 of 18 passes anomalous, from 20:58:17 (83 req/s) to 21:04:17
    (load and p95 above the training range): overload-without-fault false positives, shown as
    evidence only.

Sample reason lines (21:01:46, scale_nodes +1, recommended):
- forecast (LSTM): peak 155.64 req/s in 75 s, minus its validation MAE 21.625 = 134.01 req/s - not above current demand, so current demand is used
- needs 5 pods, more than the 4 the nodes can run now (the server saturates at 4 pods / ~226 req/s)
- anomaly score 0.7875 (threshold 0.6876): ANOMALOUS, unusual p95_latency=0.6493, ... - evidence only, never acts alone

## Case 3 (plan c): 11 months of real Wikipedia traffic, demand-only LSTM (2026-11-22, offline)

`python -m ml.forecast_longterm download|select|test` (results `longterm_forecast_select.json`,
`longterm_forecast_test.json`). de.wikipedia hourly pageviews 2025-11-01..2026-10-11 (8,280 hours, CC0), local
Europe/Berlin days, the same compressed-day transform as the traces (345 days x 240 steps, flash sale 12:30, AR(1)
noise). Never downloaded: Night 4 + warm-up (10-12..24), DST 10-25..11-01, Night 3 (11-02..13), reserved 11-14..21.
Splits fixed before training: train 2025-11-03..2026-08-16 (287 days), validation 08-17..09-13 (28), **fresh test
09-14..10-11 (28), run once**. Demand-only LSTM = request rate + time of day + seasonal input (no CPU / p95 / node
features: controller-invariant), 3 seeds; validation MAE 3.376 / 3.497 / 3.502 (seed 7 chosen, 28 epochs).
The live Night 3 LSTM cannot be evaluated here (it needs cluster features pageview data does not have).

| model | val MAE | **test MAE** | test MAE at 10 min | test warn P / R | onsets warned | mean lead |
|---|---|---|---|---|---|---|
| **lstm_demand_only** (chosen on validation) | 3.38 | **4.12** | 5.33 | 0.974 / 0.948 | 91 / 92 | 570 s |
| seasonal naive weekly (7 days before) | 4.65 | 4.53 | 4.53 | 0.939 / 0.942 | 88 / 92 | 591 s |
| seasonal naive (daily) | 6.24 | 6.92 | 6.95 | 0.892 / 0.915 | 86 / 92 | 580 s |
| last value | | 27.43 | 44.78 | - / 0.0 | 0 / 92 | - |
| moving average | | 35.41 | 49.32 | 0.098 / 0.019 | 1 / 92 | 240 s |
| linear trend | | 41.92 | 67.26 | 0.435 / 0.405 | 32 / 92 | 354 s |

- Over 11 months the demand-only LSTM has the lowest MAE on the fresh test (4.12 vs 4.53 weekly seasonal naive,
  6.92 daily seasonal naive) and the best early-warning precision/recall; at the 10-min point weekly seasonal naive
  is better (4.53 vs 5.33).
- Flash sales: every seasonal model anticipates 28 / 28 (~585 s) because the synthetic flash sale is at the same
  time every day; this is not evidence of skill on real flash sales.
- **The live forecaster is unchanged** (seasonal_naive). Using the demand-only LSTM live would need its own trust-gate
  calibration and a live check; not done.
