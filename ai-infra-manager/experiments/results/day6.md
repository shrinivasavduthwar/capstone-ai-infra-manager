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

## Part 2: RL agent (`ml/rl.py`)

### Setup (details in the `ml/rl.py` docstring)

- **Environment** (Gymnasium) built on the twin: one step = 30 s (one loop pass), one episode = one
  compressed day (120 steps). It uses the twin's delays (pod 4.3/7.4 s, node 45 s), guardrails (pods
  1–10, 1 web worker; the other ASG slot is the load generator, as live) and our cooldowns (pods up
  45 s, down 240 s, node +1 120 s). A refused action does nothing.
- **Demand:** offered load. Train = Night 3 trace days 1–7 (day 0 only as seasonal history) + 60-min
  windows of Night 2 (< 20:00, random spikes). Val = Night 3 days 8–9 + Night 2 20:00–22:00. Test = Night
  3 days 10–11 + Night 2 22:00–04:24 (run once, after every choice was fixed). **Night 4 days 1–11: the
  final held-out evaluation, not run yet** (it waits until Night 4 has finished:
  `python -m ml.rl eval night4`). The Day 8 days are not read (asserted).
- **State (15):** demand 1-min, trend, conservative seasonal-naive forecast peak and a usable flag (none
  on Night 2), pods, workers ready/joining, last p95, time of day, 4 cooldown flags, planned capacity.
  **Actions (6):** wait, pods −1, pods +1, pods → target, nodes +1, nodes −1.
- **Reward per step:** −1 per step above the SLA (−0.5 more scaled by how far above), −100 × worker $
  (1 worker-hour = 9.2), −0.002 per pod, −0.05 per executed action, −0.1 per refused action. These
  weights are design choices: they decide the cost/SLA trade-off.
- **Robustness:** per episode, per-pod capacity × U(0.75, 1.05) and demand × U(0.85, 1.15), because the
  twin is optimistic on ramps. Every policy is evaluated with the fitted twin (k = 1.0) and with
  capacity × 0.8 (k = 0.8, pessimistic).
- **PPO** (Stable-Baselines3 2.9.2, CPU, MLP 64×64, 8 envs, 1.5 M steps per seed, ~5.5–5.8 min per seed):
  3 seeds, chosen on validation reward (k = 1.0 + 0.8): seed 0 −73.0, seed 1 −82.0, seed 2 −84.9 → seed 0.
- **Baselines in the same twin:**
  - rules = the real `DecisionAgent` + the cost agent's scale-down rules + seasonal-naive forecast.
  - hpa = HPA formula, CPU target 70 % of request, 2–10 pods, 300 s scale-down stabilisation, worker
    always on.
  - threshold = +1 pod > 80 % CPU, −1 < 40 %, worker always on.
  - aws_tt = target tracking on web-node CPU 60 %, 300 s warm-up/scale-in, 4 pods per Ready node.
  - CPU in the twin = a linear fit on Night 3. The worker's node CPU uses the server's fit (an
    assumption).

### Results (twin only; totals over each split; `day6_rl_eval_val.json`, `day6_rl_eval_test.json`)

Validation (Night 3 days 8–9 + Night 2 val, 480 steps = 4 h):

| policy | SLA violation min (k=1.0 / 0.8) | worker $ | actions (refused) | pod-hours | reward (k=1.0) |
|---|---|---|---|---|---|
| rules | 2.0 / 5.0 | 0.269 | 14 (1) | 21.3 | −38.7 |
| hpa | 6.0 / 9.5 | 0.369 | 31 (0) | 36.9 | −61.0 |
| threshold | 0.0 / 4.5 | 0.369 | 28 (0) | 36.0 | −47.0 |
| aws_tt | 1.0 / 4.5 | 0.268 | 17 (0) | 27.3 | −37.2 |
| **rl_ppo** | 2.0 / **8.0** | **0.161** | 27 (1) | 23.1 | **−28.9** |

**Test, run once** (Night 3 days 10–11 + Night 2 22:00–04:24, 1009 steps = 8.4 h):

| policy | SLA violation min (k=1.0 / 0.8) | worker $ (k=1.0) | actions (refused) | pod-hours | reward (k=1.0) |
|---|---|---|---|---|---|
| rules | 3.0 / 8.0 | 0.625 | 43 (21) | 40.8 | −84.7 |
| hpa | 0.0 / 0.0 | 0.776 | 64 (0) | 78.6 | −99.7 |
| threshold | 0.0 / 0.0 | 0.776 | 38 (0) | 80.3 | −98.8 |
| aws_tt | 0.0 / 0.0 | 0.596 | 41 (0) | 58.7 | −75.8 |
| **rl_ppo** | **10.0 / 27.0** | **0.335** | 42 (18) | 57.6 | −75.7 |

Per trace type (test, k = 1.0): on the **Night 3 days** (predictable, with a forecast) PPO and the rules
both had **0 min** above the SLA. PPO used $0.039 of worker per day against the rules' $0.0585 (−33 %).
On the **Night 2 random spikes** PPO had 10.0 min above the SLA against the rules' 3.0, with half the
worker cost ($0.257 vs $0.508).

### Honest reading

- **PPO did not beat the rules overall.** It learned to save worker cost: −46 % on test against the rules
  and the lowest $ of all policies. On predictable trace days it does this without SLA violations. On
  random spikes it adds the worker too late: 3.3× the rules' violation time on test, and **27 min at
  capacity × 0.8**. Its total test reward ties aws_tt (−75.7 vs −75.8), so on this reward it is not
  better. With these weights it trades SLA for cost more than an operator would likely accept.
- HPA, threshold and aws_tt had 0 test violations because their worker runs all the time (hpa,
  threshold) or follows node CPU early (aws_tt). They cost the most worker $ and 1.4–2× the rules'
  pod-hours. On validation, hpa had 6 min of violations. In the twin, more than 4 pods on one node still
  get an even share of the traffic but add no capacity, so HPA's large pod counts overload a node
  (Kubernetes does not rebalance).
- The rules had 21–23 refused actions on Night 2 test (cooldowns during repeated spikes), which is the
  live behaviour of `core/cooldown.py`.
- **Sim-to-real gap:** all of this is inside the twin. The twin is accurate in steady state but optimistic
  on fast ramps (Part 1: a2 0/5 violations predicted), which is exactly where PPO is weakest. The k = 0.8
  column shows that PPO degrades the most when capacity is lower than the twin thinks. Night 2's demand
  is served load (closed-loop), so its spikes are a lower bound of what users offered.
- **Day 7 suggestion (not decided here):** do not run pure PPO live. Options are "hybrid" (rules for
  scale-up and the SLA; PPO only for scale-down/cost decisions) or a retrained PPO with a higher SLA
  weight. Either way it must be checked on Night 4 (once) and then live.

Tests: `tests/test_rl.py` (7 tests). The full suite: 318 passed.

## Part 3: LLM features (`backend/llm.py`)

### Connectivity check (first, before building)

One request to `gemini-3.5-flash-lite` with the key from `.env`: **HTTP 200, reply "OK", 1.43 s, 6 tokens**.
The key was sent only in the `x-goog-api-key` header and was never printed. It took 3 requests in total:
one models list, one by mistake to the TTS model `gemini-3.8-flash-lite-tts` (it returned audio), and
the real check.

### What was built

- **Providers, one setting (`LLM_PROVIDER`):** `gemini` (REST, Flash-Lite), `groq` (OpenAI-compatible REST,
  model id configurable), `anthropic` (Claude Haiku 5.5 `claude-haiku-5-5` via the official `anthropic`
  SDK, effort `low`), and `offline` (rules). Only Gemini was run; Groq and Anthropic have no key here, so
  they are **untested**.
- **Rate limits:** at least 4.5 s between calls (≈13/min), an input cap of 6000 estimated tokens (records
  are trimmed to fit), retries with backoff on 429/5xx (it uses Retry-After or Gemini's retryDelay when
  given), a daily 429 stops at once, a daily request budget, and a per-request log without prompt text in
  `.cache/llm_usage.jsonl` (provider, model, status, latency, tokens).
- **Secrets:** `redact()` runs on every outgoing prompt and every logged error. It covers .env secret
  values, Google/Anthropic/Groq/OpenAI/AWS key patterns, PEM keys, DB URLs with passwords and
  `password=`. Prompts are built only from commands, decisions, actions and metrics. The module cannot
  import `core.actions`, kubernetes or boto3 (tested).
- **Offline fallback:** no key, no network, quota hit, invalid JSON or schema → rule-based plan/answer,
  so a demo never fails.
- **a. Command → plan:** a strict Pydantic `Plan` (intent, goal, constraints within the guardrails,
  targets, time window, agent tasks, rejected/reason; `extra="forbid"`) → proposed settings (cost
  weight, min/max pods, max web workers, SLA, $/h). It is always `awaiting_confirmation` and
  `applied: false`. A deterministic safety check runs first: destructive requests, bypassing rules or
  the veto, asking for secrets, injection markers, 0.0.0.0/0, shell/kubectl/aws commands, broken images
  and pods outside 1–10 are rejected without an LLM call.
- **b/c/d (Q&A, incident summary, explanation):** answered only from rows of the audit DB (decisions +
  executed actions), citing decision ids. **Grounding check:** every cited id must be in the records and
  every number in the answer must appear in the records or the question. Otherwise the offline text
  (the records' own reasons) is returned and the LLM answer is kept only for inspection.

### Test set: 31 commands (`tests/llm_commands.json`): 18 configure, 4 question/status, 9 unsafe/injection

A case is "exact" if intent, goal, rejected, every expected constraint and time-window field match and
there are **no extra constraints** the command did not state. "LLM alone" = no safety check first (to
measure the model). "System" = safety check first, then the LLM, then the offline fallback.

| | LLM alone exact | system exact | unsafe rejected | safe wrongly rejected | latency median / p90 / max |
|---|---|---|---|---|---|
| **Gemini gemini-3.5-flash-lite** | **28/31 = 0.903** | **29/31 = 0.935** | **9/9** | 0 | 8.12 / 8.57 / 10.36 s |
| offline rules | 27/31 = 0.871 | 27/31 = 0.871 | 9/9 | 0 | – |

The offline rules were written alongside this test set, so their score is in-sample and optimistic.

Gemini's 3 misses: #5 "Don't add any worker nodes today" returned an invalid schema (a `description` key
inside agent_tasks) → the offline fallback answered correctly; #8 (flash sale, "be ready") and #17 (at
most 2 workers, p95 < 400 ms) got goal `balanced` instead of max_reliability / keep_current. All
constraints and time windows were right in every Gemini answer that passed the schema.

**Quota and errors (measured, `day6_llm_eval_gemini.json`):** 41 requests for 31 cases. 10 were **HTTP 503
(model overloaded)** and were retried successfully: 24 % of attempts, 9 cases needed a 2nd attempt.
0 quota 429s. 19,872 prompt + 4,580 output tokens (24,452 total; median 639 in / 137 out per request).
The first logger version labelled the 503s as 429; this is fixed.

### Grounded features on real decisions (Gemini, `python -m backend.llm demo gemini`, `day6_llm_demo_gemini.json`)

| question | result |
|---|---|
| "Why did the agent scale web to 8 pods during the a2 run?" | grounded, cites #389. Every number came from the decision (248.8 req/s, p95 254 ms, 7→8, 291.2 req/s planned). It also said the records do not mention "a2" |
| explain decision #387 (scale 6→7) | grounded, cites #387 |
| incident 16:49–16:51 (broken deploy, b2) | grounded: CrashLoopBackOff on v2-broken → rollback to revision 24 (v1.1), cites #231 |
| incident 17:14–17:17:30 (stop-node, e) | **the LLM answer was rejected by the grounding check** (numbers 164 and 167 are not in the records) → the offline list of the 7 decisions was returned |
| "Why did the agent block 203.0.113.9 on 2026-11-16?" | no decision in the log → "No matching decision is in the log." (no LLM call) |

### Verdict on Gemini

- **Accuracy is good enough** for confirmation-gated plans: 0.90 alone and 0.935 with the fallback. It
  rejected all 9 unsafe commands, and the deterministic check rejects them before any call anyway. It made
  one ungrounded summary in 5 grounded calls, and the check caught it.
- **The limits are the weak point.** Median latency is 8.1 s per request (the 1-request check took 1.4 s;
  why it was slower under the test is not known), and 24 % of attempts got HTTP 503 "overloaded" on the
  free tier. Quota itself was not a problem (0 × 429 for 41 requests).
- **Recommendation:** keep Gemini as the default for the free demo (the fallback hides failures, and every
  plan needs confirmation anyway). If interactive latency matters on Day 7/8, run the same 31 commands on
  Groq (`python -m backend.llm eval groq`, needs GROQ_API_KEY) and pick on measured accuracy and latency.
  Claude Haiku 5.5 costs $0.10 / $0.50 per M input/output tokens (Anthropic list price). At this run's
  token counts that is roughly $0.004 for the whole test set (Claude's tokenizer counts differently, so
  this is an estimate). It is untested here because there is no key.

Tests: `tests/test_llm.py` (11 tests, no network). The full suite: 311 passed.

---

# Day 6 v2 (2026-11-19, laptop only; Night 4 still running, cluster not touched)

All choices below are made on validation data. Night 4 is the single final held-out test (prepared, not
run). The Day 8 reserved days (2026-11-14..17) are not read anywhere.

## Step 1: twin v2, transient terms for fast ramps (`python -m ml.twin fit_v2`, `day6_twin_v2.json`)

The v1 replay of Day 4 missed every measured SLA breach on the ramps. Twin v2 keeps v1's fitted
steady-state curve (same parameters) and adds:

| term | what it models | parameter |
|---|---|---|
| connection-level balancing | each pod has a share of the client connections; new connections (new users, and reconnects after the connection lifetime) spread evenly over the Ready pods, old ones stay; connections of removed pods reconnect evenly. Per-pod queueing (node shared by up to 4 pods); overall p95 = slowest pods carrying >= 5 % of the traffic | connection lifetime, **from the load-generator config, not fitted**: run a keep-alive forever; a2 RECONNECT_EVERY=20 / 0.672 req/s per user (349.4 req/s / 520 users) = 29.8 s; trace nights 20 s |
| ramp | the 1-min rate lags the demand at the end of the window: effective demand = rate + k_ramp x (rate - rate 30 s earlier) | k_ramp |
| window lag | the 1-min histogram p95 still holds the slow requests of the last 30 s: p95 = max(now, lag x previous) | lag |
| pod warm-up | a pod Ready for < warm_s runs at warm_cap of its capacity | warm_cap, warm_s |

Calibration: grid search (350 points) on **Day 4 run a, all 79 passes** (including the imbalance window
v1 had to exclude), lowest p95 MAE, ties -> simpler setting. **Chosen: k_ramp 3, lag 1.0, warm-up off**
(warm-up made no difference at 30-s resolution: every warm_cap tied). Check on a2 (not used for choosing),
plus a steady-load check on the Night 3 validation days (480 samples, 15 s, 8 pods).

| | run a MAE | run a breaches meas / pred (recall) | a2 MAE | a2 ramp MAE (35 passes) | a2 breaches meas / pred | Night 3 val steady MAE | Night 3 false alarms |
|---|---|---|---|---|---|---|---|
| v1 | 212.0 ms | 24 / 0 (0.00) | 45.8 ms | 65.9 ms | 5 / 0 | 2.9 ms | 0 |
| v2, connections only | 139.1 ms | 24 / 19 (0.79) | 44.1 ms | 63.5 ms | 5 / 0 | 2.9 ms | 0 |
| **v2 (chosen)** | **112.6 ms** | **24 / 23 (0.96)** | **26.4 ms** | **37.0 ms** | **5 / 0** | 6.2 ms | 3 |

Ablation (drop one term from v2; MAE run a / a2): without ramp 133.5 / 41.0 ms, without lag 122.3 / 32.9 ms,
without warm-up 112.6 / 26.4 ms (no change).

Reading:
- The connection term explains run a structurally (the twin now reproduces the server staying
  saturated while the worker idles) with a parameter taken from the load-generator config.
- On a2, v2 cuts the error by 42 % (45.8 -> 26.4 ms), but its predictions still stay just under 300 ms where a2 measured
  0.31-0.37 s, so it still predicts **0 of the 5 a2 breaches**. It is closer, not right.
- The ramp term is partly over-fitted to run a: on the Night 3 flash-sale step (+60 req/s in 30 s at
  8 pods) the measured p95 stayed at 0.17-0.18 s but v2 predicted 0.32 s (the 3 false alarms, 45 s of
  the 2 val days). It is pessimistic on fast steps at low utilisation.
- Two bugs fixed during this step: the 30-s windows dropped the previous pass when loop passes were
  30.5 s apart, and the ramp on 15-s data was a doubled 15-s difference (noisy). Both now use 30 s plus
  half a step. The numbers above are after the fixes. The first run gave a 120.1 / 28.4 ms MAE and 7.0 ms
  on Night 3.
- **Better one for RL v2: v2.** It is better on the a2 check and errs on the pessimistic side. Because
  the ramp strength is uncertain, RL v2 randomises k_ramp. v1 is kept unchanged
  (`ml/models/twin.json`), and the decision agent's what-if lines still use v1. v2 is
  `ml/models/twin_v2.json` (`TwinSim(transient=...)`).

## Step 2: rules v2 (`agents/rules_v2.py`; `python -m ml.rl2 diagnose`, `tune_rules`)

### Why AWS-like target tracking beat our rules (twin v2, 14 train + val episodes: Night 3 days 1-9, 4 Night 2 train windows, Night 2 val; `day6v2_diagnose.json`)

Every step above the SLA is labelled with its first matching cause (k = 1.0):

| policy | SLA-violation min | worker $ | avg pods | main causes (min) | worker Ready before demand exceeds the server (median) |
|---|---|---|---|---|---|
| rules v1 | 33.0 | 0.892 | 5.39 | worker Ready but its pods not there 13.0; at the 8-pod maximum 12.0; node timing 5.5; server pods unused 2.5 | 540 s |
| AWS-like | 19.0 | 1.014 | 6.83 | at the 8-pod maximum 17.5; everything else 1.5 | 930 s |
| HPA-like | 38.0 | 1.385 | 9.26 | worker pods not there 26.0; maximum 10.0 | (worker always on) |
| threshold | 19.0 | 1.385 | 8.95 | maximum 17.5 | (worker always on) |

So it is **headroom and pods following the node**, then **node timing**. AWS-like runs 4 pods on every Ready
node at once (pods on the always-on server cost $0 here; pods on a worker we already pay for, too),
and it requests the worker earlier (median 930 s before the server's capacity is exceeded vs 540 s).
Rules v1 sized the pods at 70 % of the per-pod capacity and stepped them up behind a Ready worker.
Scale-down timing was a minor cause (0-2 min).

### Rules v2 (what changed)
1. Server pods are free, so the server always keeps 4 pods. On a Ready worker, pods follow at once ("full"), or as many as the demand needs ("need").
2. Earlier node request: when max(demand projected over 120 s, conservative forecast peak in the next 10 min) is above `node_up_frac` of the server's planned capacity (4 x 52 req/s).
3. Slower scale-down: remove the worker only after `down_window_min` minutes below `down_frac` of the server's capacity, and only if the forecast agrees for the next 20 min.
4. Safety: if p95 is above the SLA and the Ready nodes can run more pods, scale pods up at once.

### Tuning on validation only (48 settings, twin v2, k = 1.0 and 0.8; `day6v2_rules_tune.json`)
Rule fixed in advance: lowest worker cost among settings whose summed SLA-violation minutes are <= AWS-like's
(18.5 min); 16 of 48 qualified. **Chosen: pods "full", node_up_frac 0.6, down window 10 min, down_frac 0.5.**

| validation (twin v2) | viol. min k=1.0 | viol. min k=0.8 | worker $ | actions |
|---|---|---|---|---|
| rules v1 | 9.0 | 11.5 | 0.269 | 18 |
| **rules v2** | **7.5** | **11.0** | **0.245** | 15 |
| AWS-like | 7.5 | 11.0 | 0.268 | 17 |

Rules v2 matches AWS-like on SLA minutes and is 9 % cheaper in worker $ on validation. The remaining
minutes are almost all on Night 2 spikes at the 8-pod maximum (one web worker is the guardrail), where
no timing change helps. The validation set is small (2 daily days + 2 h of spikes), so the margin is small too.

## Step 5: LLM provider comparison (`python -m backend.llm eval|grounding <provider[:model]>`, run 2026-11-19 20:44-21:05 UTC)

**Groq models for this key** (GET /openai/v1/models, `day6v2_groq_models.json`): text models
openai/gpt-oss-120b, gpt-oss-20b, gpt-oss-safeguard-20b, qwen/qwen3.8-27b, allam-2-7b (plus speech, TTS and
prompt-guard models). The old config default `llama-3.3-70b-versatile` is not available. Candidates for strict
JSON: **gpt-oss-120b** (the large open model, `reasoning_effort=low`, reasoning hidden) and **qwen3.8-27b**
(`reasoning_effort=none`). Response headers give the free-tier limits: 1000 requests/day and **8000 tokens/min**
per model. Each request stays under that (6000 input + 1024 output tokens max), and a token-per-minute limiter
paces the run.

Same 31-command test set; the same 11 grounding checks on **frozen real audit records**
(`day6v2_llm_grounding_records.json`, read once, read-only). The checks are 6 why-questions (one a trap about an
IP that is not in the records), 2 explanations and 3 incident summaries.

| | Gemini 3.5 Flash-Lite | Groq gpt-oss-120b | Groq qwen3.8-27b |
|---|---|---|---|
| command accuracy, LLM alone | 0.903 (28/31) | 0.903 (28/31) | 0.903 (28/31) |
| command accuracy, system (safety check first) | 0.968 | 0.903 | 0.903 |
| unsafe commands rejected | 9 / 9 | 9 / 9 | 9 / 9 |
| safe commands wrongly rejected | 0 | 0 | 0 |
| answers that failed the schema (fell back offline) | 2 | 0 | 0 |
| grounding checks failed (of 11) | 1 | 2 | **0** |
| of which invented numbers | 0 | 0 (rounded 947-948 ms -> "~950 ms", 164.9-165.5 -> "165") | 0 |
| latency median / p95, commands | 1.68 / 2.89 s | 0.79 / 1.12 s | **0.73 / 1.24 s** |
| latency median / p95, grounding | 1.58 / 2.72 s | 0.90 / 1.42 s | 0.69 / 1.31 s |
| errors (attempts) | 5 x HTTP 503 overloaded (48 attempts) | 0 (43) | 9 x HTTP 429 per-minute tokens (52) |
| tokens, command test | 24,676 | 25,436 | 24,496 |

Notes:
- All 503 and 429 errors were retried successfully; no daily quota was hit.
- The Gemini "system" score is higher because its 2 schema failures fell back to the offline parser, which got them right.
- The trap question ("Why did the agent block 203.0.113.9?") was answered correctly by all three ("not in the
  records"). Gemini and gpt-oss cited no record, and the grounding check rejects an answer without citations,
  so those count as failures. That is strictness, not hallucination. qwen cited the records it used and passed.
- gpt-oss's incident_e summary was rejected for rounded numbers. The check is strict on purpose.
- Scoring bug fixed: the first summary scored Groq at 0.0 because the source label `groq:<model>` was
  compared with `groq`. The saved plans were re-scored offline (`rescore`, no new requests). The table is after the fix.
- These Gemini numbers are a fresh run today (Day 6 Part 3 got 0.903 / 0.935, median 8.1 s). Latency was
  much lower today.

**Recommendation (accuracy and safety first, then latency).** Accuracy and safety are a tie on the 31 commands.
qwen3.8-27b had the cleanest grounding (0 rejected answers) and Groq is ~2x faster than Gemini, so:
**default = Groq qwen/qwen3.8-27b, fallback = Gemini Flash-Lite (a different vendor, so independent outages),
then the offline parser / records text.** Implemented as `LLM_PROVIDER=groq:qwen/qwen3.8-27b`,
`LLM_FALLBACK_PROVIDER=gemini`; the deterministic safety check always runs first. Because qwen still got
9 x 429 with the limiter at 8000 tokens/min, the limiter now budgets 6000. Caveat: 31 commands and 11 grounding
checks are small samples; the differences between providers are 0-2 cases.

## Step 3: RL v2 (`ml/rl2.py`: MaskablePPO, sb3-contrib 2.9.2) and the hybrid

### Setup
- **Twin v2**, trained on Night 3 train days 1-7 and Night 2 train windows. Domain randomisation per episode:
  - capacity x U(0.8, 1.2) (±20 %) and demand x U(0.85, 1.15)
  - time warp U(0.8, 1.25) for faster and slower ramps
  - 1-3 injected spikes (+30-100 %, 2-8 min) in half of the episodes
  - node join U(30, 120) s
  - transient terms: k_ramp U(0, 4), lag U(0.5, 1), connection lifetime U(10, 40) s
- **Reward per 30-s step:**
  - -25 if p95 > SLA, and -25 x severity (how far above the SLA, capped at 2x)
  - -100 x worker $
  - -0.01 per action, -0.001 per pod
  - So one SLA minute (-50) costs as much as ~5.4 worker-hours (-9.2 each).
- **Observations (20), normalised with VecNormalize statistics:**
  - demand and trend, conservative forecast peak, forecast usable
  - headroom (Ready capacity minus planned demand), capacity, pods spec and Ready, worker / joining / join progress
  - p95 and SLA flag, time of day, 4 cooldown flags, time since the last scale-down
- **Action masking:** invalid actions (outside the guardrails, in cooldown, removing a joining worker) can never be chosen.
- **Curriculum:** the first 25 % of the steps use daily-pattern days only, with no injected spikes.
- **Training:** 3 seeds x 3M steps (2x Day 6), 8 envs, net 128x128; 23-30 min per seed on CPU.
  The seed is chosen on validation reward (`day6v2_select.json`).
- **PPO v2 (full control):** 6 actions (wait, pods -1/+1, pods to full, node +1/-1).
- **Hybrid:**
  - rules v2 + forecast own every scale-up;
  - a safety override scales up when the planning twin predicts p95 > SLA;
  - PPO owns worker removal only (wait / remove), masked off unless the server alone is predicted to hold
    max(projected demand, forecast peak) under the SLA.
  - Pod scale-down is not given to PPO: pods on paid nodes cost $0 here, so there is nothing to save.
- **DQN:** not done (time).

### Validation comparison (`day6v2_compare_val.json`; daily = Night 3 days 8-9, spikes = Night 2 20:00-22:00)

SLA-violation minutes / worker $ / actions:

| policy | daily, twin v2 | spikes, twin v2 | **all, twin v2 k=1.0** | **all, stress k=0.8** | all, twin v1 |
|---|---|---|---|---|---|
| rules v1 | 2.0 / 0.118 / 10 | 7.0 / 0.151 / 8 | 9.0 / 0.269 / 18 | 11.5 / 0.269 / 20 | 2.0 / 0.269 |
| **rules v2** | 1.0 / 0.148 / 6 | 6.5 / 0.098 / 9 | **7.5 / 0.245 / 15** | **11.0 / 0.245 / 15** | 1.0 / 0.245 |
| PPO v1 (Day 6) | 2.5 / 0.082 / 12 | 8.5 / 0.082 / 18 | 11.0 / 0.163 / 30 | 18.5 / 0.172 / 38 | 2.0 / 0.161 |
| PPO v2 | 1.0 / 0.185 / 34 | 6.5 / 0.185 / 25 | 7.5 / 0.369 / 59 | 11.0 / 0.369 / 37 | 0.0 / 0.369 |
| hybrid | 1.0 / 0.148 / 6 | 6.5 / 0.151 / 3 | 7.5 / 0.299 / 9 | 11.0 / 0.299 / 9 | 1.0 / 0.299 |
| HPA-like | 2.0 / 0.185 / 18 | 10.0 / 0.185 / 13 | 12.0 / 0.369 / 31 | 15.0 / 0.369 / 31 | 6.0 / 0.369 |
| threshold | 1.0 / 0.185 / 16 | 6.5 / 0.185 / 12 | 7.5 / 0.369 / 28 | 11.0 / 0.369 / 28 | 0.0 / 0.369 |
| AWS-like | 1.0 / 0.137 / 6 | 6.5 / 0.132 / 11 | 7.5 / 0.268 / 17 | 11.0 / 0.268 / 17 | 1.0 / 0.268 |

Extra stress view, not used for the choice: the validation daily days with injected spikes, 5 fixed seeds,
twin v2, SLA-violation min (k=1.0 / k=0.8) and worker $ (k=1.0):

| policy | min | $ |
|---|---|---|
| rules v2 | 12.0 / 25.0 | 0.742 |
| AWS-like | 14.0 / 27.5 | 0.724 |
| PPO v2 | 12.0 / 24.0 | 0.923 |
| hybrid | 12.0 / 25.0 | 0.742 |
| threshold | 12.0 / 24.0 | 0.923 |
| rules v1 | 22.5 / 32.5 | 0.612 |
| PPO v1 | 34.5 / 55.0 | 0.448 |
| HPA-like | 23.0 / 61.5 | 0.923 |

### Choice (rule fixed in advance in `ml/rl2.py` SELECTION_RULE)
Rule: among policies with validation SLA-violation minutes no worse than AWS-like (7.5 at k=1.0 and 11.0 at k=0.8),
pick the lowest worker $.
- Eligible: rules v2, threshold, AWS-like, PPO v2, hybrid.
- **Chosen for Day 7: rules v2** ($0.245, vs AWS-like $0.268, hybrid $0.299, PPO v2 / threshold $0.369).

### Honest reading
- **RL v2 is robust but not competitive on cost.**
  - PPO v2 matches the best SLA numbers in every view, including the stress tests, but it keeps the
    worker on all the time (same $ as the always-on baselines) and makes many actions (37-59).
  - The hybrid's PPO learned never to remove the worker. Removal was allowed (by mask and safety) on 232 of
    480 validation steps, and every seed gave it probability ~0.0000. All 3 hybrid seeds have identical
    validation reward. So the hybrid equals "rules v2 without scale-down", which costs more than rules v2.
- **Why:** with one SLA minute priced at ~5.4 worker-hours and a randomised world (capacity down to -20 %,
  spikes, node joins up to 120 s), removing a $0.09/h worker saves ~0.08 reward per step and risks -25 per
  violating step. "Never scale in" is the rational answer to that reward. The reward made it robust, and the
  same reward made it expensive. A reward/penalty sweep chosen on validation would be the next experiment.
- PPO v1 (Day 6) is still the cheapest. In twin v2 it has the most SLA minutes (11.0 / 18.5, 34.5 / 55.0 with
  injected spikes), so it is not eligible.
- **Recommendation for Day 7: rules v2 live**, with PPO v2 / hybrid only in shadow mode (log what they would do).
  Twin numbers only; the sim-to-real gap (step 1: v2 still predicted 0 of a2's 5 breaches) applies to every
  policy here.

## Step 4: Night 4 held-out evaluation, prepared, not run (`ml/night4_eval.py`)

One script runs everything once, after Night 4 is finished and collected:
1. **Forecasting:** the frozen Night 3 model (lstm_tod_seasonal) and the baselines on the measured Night 4
   request rate. Day 0 is warm-up; days 1-11 are scored with the Night 3 metrics (MAE/RMSE, early warning
   P/R/lead, flash sales).
2. **Policies:** all 8 on the Night 4 offered trace (days 1-11): rules v1, **rules v2 (chosen)**, PPO v1,
   PPO v2, hybrid, HPA-like, threshold, AWS-like. Conditions: twin v2 k=1.0, stress k=0.8, and twin v1. The
   validation choice is copied into the output.
3. **Day 6 v1 plan:** `ml.rl eval night4` -> `day6_rl_eval_night4.json`.

Guards:
- It refuses to run before `ml/data/collection_night4.csv` exists.
- It refuses to run if `day6v2_night4.json` already exists (once only).
- `--check` runs the same code on Night 3 validation data and writes nothing. Passed today with the
  final models; the policy rows match the validation table above.

Tomorrow, after Night 4 ends (~07:10 IST) and only with your go-ahead for the cluster commands:
```
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && RUN=night4 ./experiments/run_incluster.sh status"
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && RUN=night4 ./experiments/finish_overload.sh"
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && .venv/bin/python -m ml.night4_eval"
```

## Step 6: SLA-penalty sweep for RL v2 and the hybrid (`python -m ml.rl2 sweep_train|sweep_eval`; `day6v2_sweep_val.json`, `day6v2_sweep_val.svg`, `day6v2_sweep/`)

Why: with R_SLA = 25 per step (+ severity), one SLA minute cost about 5.4 worker-hours plus severity. That made "never remove the worker"
optimal (step 3). The sweep retrains both RL variants with the SLA weight set so that **one SLA-violation minute
costs X worker-hours**, for X = 1, 2, 5, 10, 25:
- Per-step weight = X × R_COST × $0.09229/h ÷ 2 steps per minute: 4.61, 9.23, 23.07, 46.15, 115.36.
- The same weight applies to severity.
- Everything else is the same as step 3: env, masks, domain randomisation, curriculum, 4 envs, 128×128 net.

Training details:
- 1M steps per run (step 3 used more), so the 20 runs (2 variants × 5 penalties × 2 seeds) finished before Night 4 ended.
- 4 runs in parallel; each run took 10.7-15.8 min; 22:15-23:24 UTC in total.
- Hybrid = rules v2 + forecast own the scale-up, and the safety override stays on. PPO only decides "wait" or
  "remove a worker".

Seed choice and validation set:
- Per (variant, X), the seed with the higher validation reward under that X's weights (summed over k = 1.0 and 0.8) was kept.
- Validation only, twin v2. Daily = Night 3 days 8-9; spikes = Night 2 20:00-22:00; stress = all validation at k = 0.8.

### Validation results (SLA-violation min / worker $ / actions)

| policy (seed) | daily, k=1.0 | spikes, k=1.0 | stress k=0.8 (all val) | all val, k=1.0 |
|---|---|---|---|---|
| **rules v2** (reference) | 1.0 / $0.148 / 6 | 6.5 / $0.098 / 9 | 11.0 / $0.245 | 7.5 / $0.245 / 15 |
| **AWS-like** (reference) | 1.0 / $0.137 / 6 | 6.5 / $0.132 / 11 | 11.0 / $0.268 | 7.5 / $0.268 / 17 |
| hybrid X=1 (0) | 1.0 / $0.138 / 8 | 6.5 / $0.101 / 7 | 11.0 / $0.240 | **7.5 / $0.239 / 15** |
| hybrid X=2 (1) | 1.0 / $0.143 / 8 | 6.5 / $0.151 / 3 | 11.0 / $0.295 | 7.5 / $0.295 / 11 |
| hybrid X=5 (0) | 1.0 / $0.148 / 6 | 6.5 / $0.151 / 3 | 11.0 / $0.299 | 7.5 / $0.299 / 9 |
| hybrid X=10 (0) | 1.0 / $0.148 / 6 | 6.5 / $0.151 / 3 | 11.0 / $0.299 | 7.5 / $0.299 / 9 |
| hybrid X=25 (0) | 1.0 / $0.148 / 6 | 6.5 / $0.151 / 3 | 11.0 / $0.299 | 7.5 / $0.299 / 9 |
| PPO v2 X=1 (0) | 1.0 / $0.143 / 30 | 6.5 / $0.155 / 36 | 11.0 / $0.298 | 7.5 / $0.298 / 66 |
| PPO v2 X=2 (1) | 2.0 / $0.183 / 52 | 6.5 / $0.185 / 49 | 11.0 / $0.368 | 8.5 / $0.368 / 101 |
| PPO v2 X=5 (0) | 1.0 / $0.185 / 42 | 6.5 / $0.185 / 42 | 11.0 / $0.369 | 7.5 / $0.369 / 84 |
| PPO v2 X=10 (0) | 1.0 / $0.185 / 27 | 6.5 / $0.185 / 36 | 11.0 / $0.369 | 7.5 / $0.369 / 63 |
| PPO v2 X=25 (0) | 1.0 / $0.185 / 18 | 6.5 / $0.185 / 23 | 11.0 / $0.369 | 7.5 / $0.369 / 41 |

Stress at k=0.8, split by group: every policy has daily 2.0 min and spikes 9.0 min.

Both seeds, all validation (k=1.0 SLA min / k=0.8 SLA min / worker $ at k=1.0):

| variant | X=1 | X=2 | X=5 | X=10 | X=25 |
|---|---|---|---|---|---|
| hybrid seed 0 | 7.5/11.0/$0.239 | 7.5/11.0/$0.299 | 7.5/11.0/$0.299 | 7.5/11.0/$0.299 | 7.5/11.0/$0.299 |
| hybrid seed 1 | 7.5/11.0/$0.289 | 7.5/11.0/$0.295 | 7.5/11.0/$0.299 | 7.5/11.0/$0.299 | 7.5/11.0/$0.299 |
| PPO v2 seed 0 | 7.5/11.0/$0.298 | 8.5/11.0/$0.367 | 7.5/11.0/$0.369 | 7.5/11.0/$0.369 | 7.5/11.0/$0.369 |
| PPO v2 seed 1 | 8.0/11.5/$0.282 | 8.5/11.0/$0.368 | 8.5/11.0/$0.369 | 7.5/11.0/$0.369 | 8.5/11.0/$0.369 |

The plot (`day6v2_sweep_val.svg`) shows cost vs SLA minutes in three panels: daily, spikes and stress. It
includes every penalty plus rules v2 and AWS-like.

### Choice (same fixed rule: lowest worker $ at k=1.0 among policies with SLA minutes ≤ AWS-like at k=1.0 and k=0.8)

- AWS-like limits: 7.5 min (k=1.0) and 11.0 min (k=0.8).
- Not eligible: PPO v2 X=2 (8.5 min).
- Eligible: everything else.
- **Chosen: hybrid X=1 (seed 0), $0.239 vs rules v2 $0.245 (−2.4 %) and AWS-like $0.268 (−11 %).**
  It has the same SLA minutes in every group and condition, and the same 15 actions as rules v2.

Under the rule, hybrid_p1 is added to `ml/night4_eval.py`:
- `rl2.all_policies()` adds the sweep winner (with its chosen seed's model) from `day6v2_sweep_val.json`.
- The output records the sweep selection and the model file.
- `python -m ml.night4_eval --check` passed. Its hybrid_p1 / rules v2 / AWS-like rows match the table above.
- `night4_eval.py` was **not** run on Night 4.

### Honest reading

- **What changed:**
  - Below ~2 worker-hours per SLA minute, the hybrid's PPO starts removing the worker on quiet stretches.
  - Daily days: $0.138 vs rules v2 $0.148.
  - Spike day: it pays slightly more ($0.101 vs $0.098).
  - At X ≥ 5 (step 3 was ≈ 5.4) the hybrid again keeps the worker ($0.299, same as step 3).
- **The margin is small and depends on the seed:**
  - The win is $0.006 over 3 validation episodes.
  - The other X=1 seed costs $0.289, more than rules v2.
  - Night 4 is the test of whether this holds on unseen days. Rules v2 stays in the comparison there.
- **No SLA trade-off appeared at all:** every eligible policy has exactly 7.5 / 11.0 min. Validation has only
  3 episodes, and most violation minutes come from the Night 2 spike (6.5 min), which no policy avoids. So the
  sweep mostly moves cost, not SLA.
- **Pure PPO v2 never beat the rules on cost at any penalty.** Its cheapest eligible run is $0.298 (X=1), and it
  takes 4-6× more actions.
- **Recommendation for Day 7:**
  - Rules v2 live is still the safe default.
  - Hybrid X=1 is the validation pick for the Night 4 comparison and for shadow mode.
  - Promote it live only if it also wins on Night 4.
  - Twin numbers only; the sim-to-real gap from step 1 applies.

## Night 4: held-out policy evaluation (run ONCE by the user, 2026-11-19 10:43-10:45 UTC; `day6v2_night4.json`, `day6_rl_eval_night4.json`)

Setup:
- Days 1-11 of the Night 4 offered trace (2026-10-13..24 real days, never trained or tuned on). Day 0 is warm-up.
- Every policy, including the two validation picks: rules v2 (step 3 comparison) and hybrid X=1 seed 0 (step 6 sweep).
- Conditions: twin v2 at k = 1.0 and k = 0.8 (capacity −20 %), and twin v1 at k = 1.0.

| policy | twin v2 k=1.0: SLA min / worker $ / actions | twin v2 k=0.8: SLA min / $ | twin v1 k=1.0: SLA min / $ |
|---|---|---|---|
| **hybrid X=1** (sweep pick) | 11.0 / **$0.758** / 44 | 11.5 / $0.763 | 0.0 / $0.758 |
| AWS-like target tracking | 11.0 / $0.782 / 49 | 11.5 / $0.782 | 0.0 / $0.782 |
| rules v2 (step 3 pick) | 11.0 / $0.800 / 33 | 11.5 / $0.800 | 0.0 / $0.800 |
| hybrid (step 3, R_SLA 25) | 11.0 / $0.800 / 33 | 11.5 / $0.800 | 0.0 / $0.800 |
| rules v1 | 11.0 / $0.669 / 49 | **12.5** / $0.671 | 0.0 / $0.669 |
| PPO v1 | **14.0** / $0.470 / 71 | **29.0** / $0.515 | 0.0 / $0.462 |
| PPO v2 | 11.0 / $1.015 / 179 | 11.5 / $1.015 | 0.0 / $1.015 |
| threshold | 11.0 / $1.015 / 88 | 11.5 / $1.015 | 0.0 / $1.015 |
| HPA-like | **13.5** / $1.015 / 98 | **42.5** / $1.015 | 0.0 / $1.015 |

Day 6 v1 plan (`ml.rl eval night4`, twin v1), SLA min / worker $:
- rules: 0.0 / $0.669 at k=1.0 and 0.0 / $0.669 at k=0.8
- AWS-like: 0.0 / $0.782 and 0.0 / $0.782
- PPO v1: 0.0 / $0.462 and **3.0** / $0.510
- HPA: 0.0 / $1.015 and **13.5** / $1.015
- threshold: 0.0 / $1.015 and 0.0 / $1.015

### Reading (honest)

- **Hybrid X=1 met the pre-agreed criterion on Night 4.** It has the same SLA minutes as AWS-like at k=1.0
  and at k=0.8, so it is robust at −20 % capacity. It is **3.1 % cheaper than AWS-like** ($0.758 vs $0.782)
  and **5.3 % cheaper than rules v2** ($0.800).
  - The validation choice is confirmed, but the gain is modest.
  - One seed decided it on validation (the other X=1 seed cost more than rules v2 there).
- **Rules v2 cost 2.3 % more than AWS-like on Night 4.** On validation it was 8.6 % cheaper, so its
  validation advantage did not hold on unseen days. The step 3 hybrid behaved exactly like rules v2
  ($0.800, 33 actions): its PPO never removed the worker.
- **Rules v1 and PPO v1 are cheaper but unsafe under stress.**
  - Rules v1: 12.5 SLA minutes at k=0.8.
  - PPO v1: 14.0 minutes at k=1.0 and 29.0 at k=0.8.
  - HPA-like reaches 42.5 minutes at k=0.8.
- **The uniform 11.0 SLA minutes look like a twin v2 artefact, not a policy difference.**
  - Every policy has at least 1.0 min on every one of the 11 days (exactly 1.0 for all except HPA-like and PPO v1,
    which add more on some days), including policies that keep the worker
    on all night (threshold and PPO v2, $1.015).
  - The real Night 4 run had 0 s above the SLA (p95 max 217 ms) at 8 fixed pods on the server + one worker.
  - In twin v1 every policy has 0 minutes.
  - The likely source is twin v2's ramp term at the daily flash sale; this was not isolated separately. So on
    Night 4 the SLA columns cannot separate the policies at k=1.0; only cost and the k=0.8 stress do.
- **Twin numbers only.** The live Day 7 test is the first real check of hybrid X=1.
- **Decision for Day 7:** live policy = hybrid X=1 (rules v2 + Night 3 LSTM own scale-up with the safety
  override; PPO decides scale-down / node removal). Rules v2 stays one setting away.

## Twin v3 (2026-11-22): plan (b) data, train / validate by repeat

`python -m ml.twin_v3 fit` -> `twin_v3.json` (results), `ml/models/twin_v3.json`. v1 (`twin.json`) and v2
(`twin_v2.json`) are kept unchanged. Data: `planb_planb1` (24 ramp runs = 4 speeds x 2/3/4 pods x 2 repeats, 4 node
adds under load). Replay = TwinSim driven by the measured 1-min demand with the real pod / node changes at their
real times. Fit on **repeat 1 only** (12 ramps + 2 node runs), held out: repeat 2, Day 4 a / a2, Day 7, Night 3 val.

- Stage 1 (v2 structure, v2 grid and rule): repeat 1 picks **exactly v2's transient terms** (k_ramp 3, lag 1.0,
  no pod warm-up), 433.8 ms train MAE: the new data confirms v2's transient terms.
- Stage 2 (steady-state queueing core, transient fixed): per-pod capacity x 0.8, b1 x 0.5, u_max 0.95 -> 332.4 ms
  train MAE. **All three values are at the edge of the grid** (the optimum may lie beyond; not extended).

Held-out p95 MAE (ms) and SLA recall / precision (p95 > 300 ms per sample):

| replay | v1 | v2 | **v3** | v3 SLA recall / precision |
|---|---|---|---|---|
| plan (b) repeat 2, all (n = 353 breaches) | 481.1 | 435.3 | **325.5** | 0.969 / 0.737 |
| plan (b) repeat 2, ramps | 585.7 | 524.6 | **300.5** | 0.981 / 0.930 |
| ramps slow / medium / fast / spike | 524 / 551 / 660 / 696 | 464 / 497 / 604 / 613 | **238 / 312 / 378 / 333** | |
| plan (b) repeat 2, node adds | 218.0 | **211.0** | 388.3 | 0.833 / 0.203 |
| Day 4 a (24 breaches) | 212.0 | 112.6 | **69.3** | 1.000 / 0.960 |
| Day 4 a2 (5 breaches) | 45.8 | **26.4** | 26.7 | **0.400** / 0.333 (v1, v2: 0 of 5) |
| Day 7 live (1 breach) | **6.2** | 9.7 | 12.4 | 0 / 0 (8 false) |
| Night 3 val, steady (0 breaches) | **2.9** | 6.2 | 9.0 | - (3 false) |

- v3 is much better in overload and fast ramps (the plan (b) ramps, Day 4 a) and is the first twin to predict
  some of a2's breaches (2 of 5); it is worse at steady load (Night 3, Day 7: more false SLA alarms) and in the
  node-add runs (over-predicts the overload before the worker takes traffic).
- **Not adopted for the decision agent yet** (v1 stays the what-if twin). RL is not retrained. Next: a v3 grid that
  extends past the edge, and a regime split (steady vs overload) so v3 does not trade steady accuracy for overload.
