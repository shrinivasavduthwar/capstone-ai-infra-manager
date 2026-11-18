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
