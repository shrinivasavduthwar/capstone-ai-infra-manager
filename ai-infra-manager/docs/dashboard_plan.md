# Skyward dashboard (formerly Stratus) — build plan and data map (2026-11-23)

Inputs: `docs/design/stratus_spec.pdf` (36 pages, read in full), the build prompt (wins on conflicts), the
existing code. This file is the contract between the UI and the backend: **every number on screen has a row in
section 2**. Anything without a real source shows the spec's empty state and logs `MISSING_DATA: <field>`.

## 1. Spec section H vs our system

| # | Need | Status before tonight | Where it lives / will live |
|---|---|---|---|
| H1 | Decision lifecycle events | **partial**: `decisions`, `actions` (status, `verified`, `after.verification`) and `loop_passes.summary` exist; no lifecycle events, no sentence, no "decided by", no outcome | new `backend/stratus/explain.py` (template, decided-by, outcome), `backend/stratus/events.py` (event builder), streamed on `/ws/events` |
| H2 | Node / pod lifecycle events | **missing** (only counts per pass; kube-state-metrics in Prometheus) | new `backend/stratus/infra_watch.py`: read-only watch (get/list/watch) on Nodes and on Pods in `demo`, recorded to new table `infra_events` (`core/db.py`); RBAC `ai-manager-backend-watch` (get/list/watch only) |
| H3 | Capacity estimate | **partial**: `capacity.csv` measured (overload1), `settings.per_pod_rps = 52` used by the policy | `backend/stratus/capacity.py` reads `capacity.csv` once at start-up, served by `/api/stratus/config` |
| H4 | Forecast range + trust | **partial**: point forecast (`rps[]`, `horizon_s` 600) + trust gate (`trusted`, `why_untrusted`, `error_ratio`, `pattern_dev`) per pass. **No quantiles**: `night3_forecast_margins.json` holds per-step validation MAE, not residual quantiles | forecast is passed through as recorded; **no band is drawn** (correction 7) |
| H5 | Cost per hour | **partial**: cost agent `usd_per_hour` (live Pricing API, includes server) | `backend/stratus/cost.py` + static table `backend/stratus/price_table.json` = the values the pilot used (`.cache/prices.json`, fetched 2026-11-19 from the AWS Pricing API) |
| H6 | Replay engine | **partial**: `/api/replay` (passes + actions in a window), frontend cursor replay | `scripts/export_replay.py` → `experiments/replays/<run>.json` (same event types as live); frontend replay player with speed + seek |
| H7 | Baseline comparison runs | **exists**: `experiments/results/pilot_pilot1/pilot_report.json` (a/b/c, 1 repeat) | `scripts/build_results.py` → `frontend/src/data/results.json` |
| H8 | Operator role + auth | **partial**: JWT with `viewer|operator|admin` roles; every endpoint read-only | `require_operator` dependency on every state-changing endpoint (tests) |
| H9 | Fault injection API | **missing**; faults are CLI scripts (`faults.sh`, experiment drivers) | recorded episodes only; live injection behind `FAULT_LAB_LIVE=false` (see 5) |
| H10 | Block list with TTL | **exists** in audit: `block_ip` actions (`ip`, `ttl_minutes`, `ts`, status); app reads ConfigMap | `/api/stratus/security` derives blockedAt / expiresAt; no unblock path exists in `core/actions.py` → **no Unblock button** |
| H11 | What-If simulator | **exists offline**: digital twin v1 (`ml/twin.py`, `TwinSim`, queueing model) | `backend/stratus/whatif.py` + `POST /api/stratus/whatif`; no import path to `core.actions` (test) |
| H12 | Ask the AI grounding | **exists**: `backend/llm.py` `answer_why` (grounded, cites ids) and `plan_command` (JSON plan, never applied) | `POST /api/stratus/ask` + Operator-only `POST /api/stratus/actions` → `core.actions.execute(requested_by="human")` |
| H13 | Server time + 1 Hz | **missing** (`ts` per row, polled every 1 s) | every message gets `serverTs`; live metrics tick from Prometheus at most once per second (actually every 5 s, the data's real resolution is the 15–30 s scrape) |
| H14 | Requests, not users | — | labels say "requests"; never "users" / "visitors" |

## 2. Every UI field and its real source

Units: traffic in **req/s**. SLA = `settings.sla_p95_seconds` (0.30 s today; printed from config, never a UI
constant). Forecast horizon = the forecast's own `horizon_s` (600 s for both live forecasters).

### Shell
| Field | Source |
|---|---|
| Mode chip "Acting automatically / Recommending only" | live: `loop_passes.mode` of the newest pass (config `settings.mode` if no pass); replay: the run's recorded mode |
| Policy (tooltip) | `loop_passes.policy` |
| Live pill "updated N s ago" | `serverTs` of the last message |
| Role chip | JWT claim `role` (`/api/me`) |
| "Attack blocked" chip | an active `block_ip` record (`status=success`, now < ts + ttl) |

### Overview
| Field | Source |
|---|---|
| Banner state | derived (rules in `frontend/src/data/status.ts`): offline = no message for 90 s; critical = 0 ready app copies or 5xx > 5 %; attention = p95 > SLA, an open failure, or a failure finding in the last pass; acting = a decision in `executing`; healthy otherwise |
| Banner line 2 | machines = ready nodes; app copies = ready web pods; failed % = `demand.error_rate_5xx` / `demand.rps_1m` (5xx/s over req/s; 1-min window, labelled "last minute"); last check = newest pass ts |
| Stepper | replay: `ai.step` events at the recorded node timings; live: last completed pass, then "Watching · next check in {s}s" (pass ts + 30 s interval) |
| Traffic now | Prometheus `sum(rate(http_requests_total{namespace="demo"}[1m]))` (live tick / replay series); delta vs the value 10 min earlier in the same series |
| Expected in {h} min | newest forecast `rps[-1]` (only when `usable` and `trusted`) |
| Response time | Prometheus p95 (`histogram_quantile(0.95, …)`) in ms; context "Good/Slow — target under {sla} ms" |
| Running | ready web pods (watch / kube-state-metrics) "on {n} machines" |
| Cost | **worker cost** = web-usable workers × worker price (same definition as Results); context line: server price (always on) |
| Hero: actual | Prometheus range, last 30 min, 15 s step (replay: exported series) |
| Hero: forecast | the forecast `rps[]` (15 s steps from `made_at`) — dashed, no band |
| Hero: capacity | `capacity(pods per ready node)` (section 3) per pass / infra event; stepped |
| Hero: crossing marker | first forecast point above capacity |
| Decision pins | `decision.created` events (non-wait) |
| Trust chip | forecast `usable`, `trusted`, `why_untrusted`, `error_ratio` (backtest MAE of last 10 min / validation MAE) |
| What the AI did | `decision.*` events (section 4) |
| Machine tiles | infra watch (live) / reconstructed from kube-state-metrics (replay); instance type from label `node.kubernetes.io/instance-type`; CPU/memory per node from node-exporter |
| Rings | CPU = mean node CPU busy of web-usable nodes; Memory = mean node memory used fraction; App copies = ready / `settings.max_pods`; Machines = ready nodes / (1 + `settings.max_nodes`). **No Network ring.** |

### Other pages
| Page | Fields → source |
|---|---|
| Decisions | `decisions` + `actions` + `loop_passes` via `/api/stratus/decisions`; summary counts from the same rows; waits hidden by default |
| Forecast | per pass: forecast made 10 min earlier vs measured `rps_1m` (both recorded); typical error = mean absolute % error over passes that have both; trust from the newest forecast |
| Security | `block_ip` audit rows + the deciding pass's security reasons; Trivy verdict from the latest security report |
| Results | `frontend/src/data/results.json` built from `experiments/results/pilot_*/pilot_report.json` |
| AI Activity | `loop_passes.summary.timings` (node names), agent statuses, `considered` proposals |
| Audit Log | `actions` table (all rows incl. refused), CSV export |
| What-If | twin v1 (`ml/twin.py`) |
| Fault Lab | recorded episodes (section 5) |

## 3. Capacity model (H3)

From `experiments/results/capacity.csv` (run overload1, web pinned to the server, step test until p95 > 300 ms
twice in a row), read once at backend start-up:

* **per-pod capacity** = median of the measured `rps_per_pod` over the 4 steps = (52.44 + 52.94) / 2 = **52.7 req/s**
* **slot limit per machine** = the pod count at which the server saturated (`node_saturated=True`): **4 pods**.
  Pods beyond 4 on one machine add nothing (measured: web CPU stopped growing at 4 pods).
* capacity = Σ over ready machines of min(ready app copies on it, 4) × 52.7 req/s. When pods per node are not
  known (old passes), min(ready app copies, 4 × ready machines) × 52.7.
* **Assumption, said in the UI tooltip:** the 4-slot limit is measured on the server (m7i-flex.large, which also
  runs k3s + monitoring); workers (c7i-flex.large) use the same limit (`pods_per_worker = 4`, not measured).
* Label: "What the current machines can handle (measured)". Results and report use the same function.

## 4. Decisions: decided-by, sentence, outcome (H1)

**Decided by** (from `loop_passes.summary`, never guessed):
`scaling.trigger` = `forecast` → Forecast rule · `ppo` → RL policy (PPO) · `twin_safety` → Twin safety override ·
`rules_v2` / `sla` → Safety rule (rules v2) · `considered[].source` = `capacity model` → Capacity rule (Day 4 rules) · chosen `considered[].source` = `security` → Fault handler (security
agent) · `recovery` → Fault handler (recovery agent; failure findings in the pass) · `requested_by=human` →
Operator · `verifier` → Verifier (revert). No pass record → "Not recorded".

**Sentence and Saw / Predicted / Did / Expected / Result**: server-side template (`backend/stratus/explain.py`),
spec section F, filled only with recorded numbers. In recommend mode the verb is "Recommends …" and the tracker
is "Recommended → (not executed — recommend mode)". The LLM is used only in Ask the AI and "Explain more".

**Outcome rule** (`judge_outcome`, tested):
* Only executed actions (`status` success / rolled_back) are judged. Recommended, refused, failed, dry-run: no
  outcome ("not executed").
* Window: the loop passes from **60 s to 180 s after the action** (the loop's own verify delay is 60 s; 180 s
  covers pod start 4–7 s and a new worker ~45 s + pods).
* Before = the pass that made the decision.
* Now < action + 180 s → **Checking…**. No pass with p95 in the window → **Not judged**.
* Verifier reverted (status `rolled_back`) → **Didn't help**.
* Capacity, recovery actions (scale_pods, scale_nodes, rollback, restart_pod, replace_node):
  **Worked** = every p95 in the window ≤ SLA and, for recovery actions, every app copy ready (ready = desired) in at
  least one pass of the window (changed 2026-11-23 after the first export: "at the end" judged the Day 7 rollback, all
  pods available 45 s after the fault, as "didn't help" because of a one-pass dip at 180 s);
  **Partly** = some p95 > SLA but the last p95 in the window < the p95 before;
  **Didn't help** = otherwise.
* block_ip: **Worked** = that IP's login-failure rate (metrics `extra.login_failures`) at the end of the window
  is lower than at the decision and below the warning level (0.5/s); no rate recorded for the IP → **Not judged**.

## 5. Fault Lab

Recorded (from the result files, each with a Replay link):
* dead machine: 2 min 21 s with the agent (Day 4 e, `day4_live.md`) vs 6 min 13 s without (Day 3, `fault_log.csv` stop-node)
* bad version → rollback 30 s (`day7_live.md`, Day 7 re-test b)
* memory leak → rollback 72 s (`day7_live.md`, fault c re-run)
* brute force → blocked 25 s (`day7_live.md`, Day 7 re-test f)

Live injection: `FAULT_LAB_LIVE=false` by default. Injecting a fault (bad image, leak, crash) is an
infrastructure change that `core/actions.py` does not offer, and new action types are not allowed, so the live
endpoints stay **disabled even when the flag is on** (they answer 501 with this reason). "Kill a machine" and
"Simulate an attack" are never offered from the UI.

## 6. Order

P1 backend (H1 H2 H3 H4 H5 H13 + tests) → P2 tokens/shell/store → P3 Overview → P4 exporter + Replay + Decisions
→ P5 Results + AI Activity → P6 the rest → P7 checks, screenshots, deploy.

## 7. As built (2026-11-23): where the UI shows "Not judged", MISSING_DATA or an empty state

| Where | What the user sees | Why |
|---|---|---|
| Hero chart, forecast | **full dashed curve** when the pass has one: recorded by the loop since 2026-11-24 (`summary.forecast_curve`, caption "forecast curve recorded by the loop"), or for **pilot1_c** recomputed offline (caption "forecast recomputed offline with the live forecaster"). Otherwise a dashed **peak** level + a dot at the peak time (caption "forecast: peak only"). Never a band | older passes stored only `rps_peak` / `peak_in_s`; no residual quantiles exist |
| Hero chart / Forecast "Coming up", crossing | with a curve: the **first** point above capacity; without one: the peak time ("peak only … not the first crossing") | the first crossing needs the curve |
| Day 7 replays (`day7_forecast_scaleup`, `day7r_bad_version`, `day7r_brute_force`) | the recomputed curve, caption "forecast recomputed offline (LSTM, within 0.59 / 0.08 / 0.02 req/s of the recorded value)" | acceptance rule (2026-11-24): every pass's peak TIME equal and peak VALUE within 1 % of the recorded one. Re-running their LSTM (`lstm_night3`) passed on 69/69, 18/18, 10/10 passes (largest difference 0.229 %, 0.095 %, 0.011 %); pilot1_c (seasonal naive) matched exactly. A run that fails the rule keeps "peak only" (`scripts/recompute_forecast_curves.py`) |
| Trust chip "No trust check recorded" / Decisions "no trust check" | Day 7 forecast run (11-19) | the forecast trust gate was added on 2026-11-20; that run's passes have `trusted = null` |
| Decision sentences | quote the rule line the policy wrote (e.g. "above the rule's limit of 60% of the server's planned 208 req/s (125 req/s)") | thresholds come from the recorded reasons (rules v2 params `ml/models/rules_v2.json`, planned 52 req/s per copy from config, not the dashboard's measured 52.7); no rule line → no "because …" |
| Audit Log actor "person (name not recorded)" | dashboard / CLI requests before 2026-11-24 | rows before then stored only `requested_by=human`; new dashboard rows store `actor` + `actor_role` |
| Trust chip "Learning — not enough history yet" | when `usable=false` | the forecaster needs one compressed day of history (e.g. Day 7 re-test runs, pilot early minutes) |
| Decision outcome **Not judged** | block_ip decisions | no per-address login-failure rate is recorded after a block (counters reset with pods; the app's log is the exact record) |
| Decision outcome **Recommended only** | every decision in recommend mode (the live loop today) | nothing was executed, so there is nothing to judge |
| Decision sentence without "because …" | any decision whose reasons have no recognised rule line | the template leaves the cause out instead of guessing (Day 4 `rules` lines are now parsed too: "needs N app copies at 36.4 req/s per app copy (70% of the measured 52)") |
| Machine CPU / Memory "—" | a worker that just joined | node-exporter has no sample for it yet |
| Machine strip "reconstructed from metrics (15 s)" | every replay exported tonight | these runs predate the infra watch; pods / nodes come from kube-state-metrics; instance types from the fixed cluster setup (kube_node_labels is empty) |
| Worker cost tile | "server $0.106/h always on" as a separate line | the server's disk size is not in the price table, so the server line is instance + public IPv4 only |
| Security "Scan details are not part of recorded runs" | Replay mode | Trivy reports are in agent_reports (Live), not in replay files |
| Audit Log "No audit rows match … this database may not hold that run" | Replay on the laptop backend | the laptop Postgres is separate from the cluster one |
| Fault Lab "Break something live" | text only, no buttons | FAULT_LAB_LIVE=false and fault injection has no path through core/actions.py |
| Overview "Not receiving live data" / "the AI loop has not checked in recently" | Live mode while the loop is idle (`loop_location=none` since the pilot) | true state: no pass in the last 2 minutes |
| `console.warn("MISSING_DATA: …")` | `traffic (req/s)`, `traffic series`, `config.sla_ms`, `cost.worker_usd_per_hour` | logged once per field when the store has no value |
