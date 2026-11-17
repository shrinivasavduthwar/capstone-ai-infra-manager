# Day 5: demand forecasting and anomaly detection (2026-11-18)

All numbers are measured on the saved data and models (`day5_forecast.json`,
`day5_forecast_v1_direct.json`, `day5_forecast_extra.json`, `day5_anomaly.json`, `day5_live.jsonl`).
Code: `ml/dataset.py`, `ml/forecast.py`, `ml/anomaly.py`. One CPU machine (WSL, 16 threads),
PyTorch 2.15.0, scikit-learn 1.9.1.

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
