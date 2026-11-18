# Day 6: digital twin, RL agent and LLM features (2026-11-18)

All numbers are measured or computed from the files named here. Nothing in Day 6 changed the
cluster: Prometheus and the audit DB were only read, while Night 4 ran.

## Part 1: digital twin (`ml/twin.py`)

### Data and splits (fixed before fitting)

| run | regime | train | val | test | notes |
|---|---|---|---|---|---|
| night1 | v1, server only | 3231 | | | 2–6 pods (cycler) |
| overload1 | v1, server only | 469 | | | rows where the old liveness probe was restarting pods are removed |
| capacity step tests | v1, server only | 240 | | | `capacity_samples*.csv` |
| night2 | v1, server only | 622 | 480 (20:00–22:00) | 1539 (22:00–04:24) | 16.9 % above the SLA |
| night3 | v1.1, 4 server + 4 worker pods | 1921 (days 0–7) | 480 (days 8–9) | 480 (days 10–11) | never above 206 ms |
| Day 4 run a | v1.1, server, then server + worker | 61 | | | 18 passes excluded: after the worker joined, 82 % of the traffic stayed on the server (connection balancing, day4_live.md finding 1) |
| Day 4 run a2 | v1.1, server, then server + worker | | | 52 | reconnecting Locust (51/49 split) |

Demand = measured request rate. p95 = 1-min histogram p95, capped at 5 s. In the v1 runs Locust was
closed-loop, so under saturation the measured rate is the served load. Pods per node in Day 4 come
from Prometheus (`day6_day4_pods.csv`).

### Models (both predict log p95; chosen on validation p95 MAE, test reported once)

- **queueing**: per node, utilisation ρ = demand × (pods on node / pods) / (c × min(pods on node, 4));
  p95 = b0 + b1 · u/(1−u), u = min(ρ, u_max); overall p95 = worst node carrying ≥ 5 % of the traffic.
  Fitted: c = **76.5** (v1) / **75.1** (v1.1) req/s per pod at ρ = 1, b0 = 98 / 103 ms, b1 = 95 ms,
  u_max = 0.834. Reaching the SLA at u = 0.674 means about **50.6 req/s per pod**, so 4 pods on one node
  handle ~202 req/s before p95 crosses 300 ms (measured v1 step test: 226 req/s). Log-residual sd 0.19
  gives the SLA risk = P(p95 > 300 ms).
- **ml**: HistGradientBoosting on demand, server pods, worker pods, usable pods, demand per usable pod
  and regime.

| | val p95 MAE | val SLA P / R / F1 | test p95 MAE | test SLA P / R / F1 |
|---|---|---|---|---|
| **queueing (chosen)** | **18.5 ms** | 0.952 / 0.988 / 0.969 | **45.5 ms** | 0.866 / 0.845 / 0.855 |
| ml (HistGradientBoosting) | 29.9 ms | 0.884 / 0.950 / 0.916 | 42.6 ms | 0.781 / 0.805 / 0.793 |

Test per run (queueing): night2 58.7 ms MAE (292 true / 290 predicted violation samples, F1 0.863);
night3 3.0 ms (no violations); **Day 4 a2 45.8 ms, 5 true violations, 0 predicted (recall 0)**.
The ML model found 2 of a2's 5 (P 0.33, R 0.40). It was not chosen because its validation MAE was
worse. Choosing on test would be tuning on test.

### Measured delays (`python -m ml.twin measure`, audit DB + kube-state-metrics, `day6_delays.json`)

| delay | n | median | max |
|---|---|---|---|
| scale_pods action → new pod Ready, on the server | 5 | 4.3 s | 12.2 s |
| scale_pods action → new pod Ready, on a worker | 9 | 7.4 s | 8.2 s |
| scale_nodes +1 → Node object created | 2 | 32.2 / 34.7 s | |
| scale_nodes +1 → Node Ready | 2 | 45 s | 50 s |
| scale_nodes +1 → first web pod Ready on it | 2 | 66 s (a2), 130 s (a: pods waited for the cooldown) | |

Day 4 scenario e (17:11) is missing: that worker was deleted by replace_node, so its Node metrics were
gone by the time of the query. The twin uses the medians: pod +4.3 s server / +7.4 s worker, node +45 s.
Kubernetes does not rebalance running pods: new pods go to the Ready node with the fewest web pods, and
a removed worker's pods are recreated on the remaining nodes.

### Cost model

Worker $/h = c7i-flex.large $0.08479 + public IPv4 $0.005 + 20 GB gp3 × $0.0912/GB-month = **$0.09229/h**
(Pricing API cache, the same formula as the decision agent). Pods add no $ (they use existing nodes).

### Validation against reality: replay of the Day 4 live actions (`python -m ml.twin replay`)

The twin was driven with the measured demand of each loop pass and the actions the agent really executed,
at their real times. Predicted vs measured p95 per pass (`day6_twin_replay.json`):

| run | passes | p95 MAE | passes > SLA measured / predicted | ramp (first 35 passes) MAE |
|---|---|---|---|---|
| a2 (test, held out) | 52 | 45.8 ms | 5 / 0 | 65.9 ms |
| a (train) | 79 | 212.0 ms | 24 / 0 | 463.4 ms |

Each executed action, p95 60 s later (the verifier's check):

| run | action | measured before → after | twin before → after |
|---|---|---|---|
| a2 | scale_pods 3→4 (20:30:18) | 297 → 281 ms | 211 → 183 ms |
| a2 | scale_nodes +1 (20:30:48) | 334 → 272 ms | 170 → 201 ms |
| a2 | scale_pods 4→5 (20:31:48) | 272 → 250 ms | 201 → 184 ms |
| a2 | scale_pods 5→6 / 6→7 / 7→8 | 267→285 / 272→254 / 254→272 ms | 204→190 / 199→189 / 189→182 ms |
| a | scale_pods 3→4 (15:57:24) | 282 → 420 ms | 216 → 184 ms |
| a | scale_nodes +1 (15:59:54) | 498 → 681 ms | 215 → 237 ms |
| a | scale_pods 8→2 (16:19:52) | 113 → 150 ms | 110 → 136 ms |
| a | scale_nodes −1 (16:30:23) | 150 → 165 ms | 135 → 135 ms |

**What this shows (honest reading):**
1. In steady state the twin is accurate: Night 3 test 3.0 ms MAE. Night 2 test classifies SLA
   violations with F1 0.86. Scale-downs were predicted within 15–25 ms.
2. **During fast ramps the twin is optimistic.** On a2 it under-predicted by ~60–160 ms and missed all
   5 passes above the SLA. Measured p95 on a ramp includes effects the steady-state model does not
   have: new pods only get traffic as clients reconnect, the 1-min rate lags the real load, and pods
   start under load.
3. **Run a is far off** (24 measured violations, 0 predicted). Its connections stayed on the
   saturated server after the worker joined, and even before that the measured p95 at 4 server pods
   was 360–500 ms at 130–162 req/s against the twin's ~200 ms. The twin assumes the even split seen
   in a2.
4. The direction of each action's effect is right for scale-downs and for node +1 with pods.
   For single scale-ups during the ramp, the measured p95 kept rising because load kept rising; the
   twin shows the same direction once the demand path is included.

Consequences: the decision agent shows the twin's what-if as **evidence only**, with the note
"steady-state model, optimistic under fast ramps". The RL environment randomises per-pod capacity
below the fitted value (Part 2) so that a policy does not rely on the optimistic capacity. Live testing
(Day 7) is what measures the remaining sim-to-real gap.

### simulate() and the decision agent

`simulate(state, action, horizon_s=300, demand=path)` → predicted p95 (max, end), SLA risk, expected
seconds above the SLA, capacity at the SLA, $/h delta and $ over the horizon. For `scale_nodes +1` it
also applies the agent's plan: pods follow to the target when the node is Ready. The decision agent
adds one reason line comparing the chosen action (or the capacity proposal, when it waits) with
waiting, over 5 min. It uses the forecast as the demand path when one is usable, else current demand
held constant, and fills `Decision.simulated`. Example (`python -m ml.twin demo`, 160→214 req/s,
4 pods, no worker):

> digital twin (queueing model, next 300 s at up to 214 req/s): wait: p95 max 339 ms, SLA risk 0.74,
> ~89 s above SLA, cost +0.0000 $/h; scale_pods replicas=5: p95 max 339 ms, SLA risk 0.74, ~89 s above
> SLA, cost +0.0000 $/h; scale_nodes delta=1 (then pods -> 7 when it is Ready): p95 max 221 ms, SLA
> risk 0.05, ~3 s above SLA, cost +0.0923 $/h

The 5th pod adds nothing because the server is saturated at 4; only the worker helps.

Tests: `tests/test_twin.py` (7 tests). The full suite: 294 passed.
