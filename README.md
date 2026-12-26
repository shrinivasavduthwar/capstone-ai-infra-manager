# Autonomous Multi-Agent Cloud Infrastructure Manager

B.Tech CSE capstone. A multi-agent AI system that **monitors, predicts, decides, acts, verifies and explains** for a
web application running on AWS EC2 + k3s, compared on recorded real-world traffic with the standard autoscalers
(a CPU threshold rule and the Kubernetes HPA, both with AWS ASG target tracking for machines).
## My Contribution: Experiments, Fault Recovery and Testing (Kunal Naik) - 

I worked on the experiments, fault scenarios and testing for this project. I compared our multi-agent manager with plain Kubernetes under the same load in four fault scenarios, each observed over a 10-minute window. Our system blocked a password-guessing attack in 25 s, rolled back a bad deployment in 30 s and resolved a memory leak by rollback in 2 min 11 s, while plain Kubernetes recovered from none of these. When a worker machine stopped, our system replaced it in 2 min 11 s with no SLA-violation time, compared with 6 min 01 s and 300 SLA seconds for plain Kubernetes. My part also covered testing, deployment and security, including offline automated tests, in-cluster deployment and safeguards such as guardrails, role-based access and audit logging. We followed responsible practices by injecting faults only into our own test environment, keeping secrets out of the repository and reporting results from recorded data. The main limitations are the small number of trials, variable cost savings between repeats and more node changes than the baseline autoscalers, so we present our results as measured values rather than claims of statistical significance.

## Contribution: Architecture, Decision Policy, Dashboard and Results (Shrinivas Avduthwar) - 

I worked on the system architecture, agent modules and safety layer, the hybrid decision policy, the Skyward dashboard and the final experiment results. The system manages a web application on AWS EC2 with k3s through agents for monitoring, failure, cost, security, recovery and decision-making. I designed these around a single action layer that enforces guardrails, operating modes, cooldowns and audit logging before and after infrastructure changes. The hybrid decision policy combines rules, a live seasonal-naive forecast, a digital-twin safety override and a PPO policy that may only remove workers, while the ML components also include a forecast trust gate. The Skyward dashboard, built with React and Vite, presents system activity, forecasts, security findings, decisions, results and audit logs from recorded data. In the final experiments, our method's mean worker cost was 28% lower than that of HPA with AWS ASG target tracking ($0.0748 against $0.1037), and neither method spent time over the 300 ms p95 latency target. Our method made fewer pod changes but more node changes, and with only three repeats these are measured values rather than claims of statistical significance.


Two projects, which never import each other's code. They connect only through the cluster (Kubernetes API,
Prometheus) and AWS APIs:

| folder | what |
|---|---|
| `target-app/` | the managed workload: a FastAPI app (`web`) that produces CPU, memory, disk, network, login and failure signals, its fault images (`v2-broken`, `v1-leaky`, `v1-vulnerable`), cluster setup and fault scripts |
| `ai-infra-manager/` | the manager: agents, ML (forecasting, anomaly detection, digital twin, RL), the only action layer, the backend API, the dashboard ("Skyward"), the experiments and their results |

## Architecture

```
               AWS ap-south-1 (tag project=capstone)
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ server m7i-flex.large (k3s control plane)                                 │
 │   demo/web (FastAPI, v1.1)      monitoring/ Prometheus + kube-state-metrics│
 │   ai-manager/ loop  ── every 30 s ──┐   backend + dashboard (TLS, JWT)    │
 │   ai-manager/ Postgres (audit DB)   │                                     │
 │ ASG capstone-workers (0–2 × c7i-flex.large): web workers, load generator  │
 └─────────────────────────────────────┼────────────────────────────────────┘
                                       ▼
  collect → monitoring → failure / cost / security → recovery → decision → execute → verify → log
  (LangGraph)                                                      │
                                     core/actions.py  ← the ONLY code that changes infrastructure
                                     (guardrails, mode, cooldowns, write-ahead audit to Postgres + S3)
```

- **Agents** (`ai-infra-manager/agents/`): monitoring (metrics + forecast + anomaly score), failure (crash loops,
  OOM, NotReady nodes, evictions), recovery (restart, rollback to a known-good image, replace node), cost (real EC2
  prices from the Pricing API, idle workers), security (open security-group rules, IAM wildcards, public S3, root
  pods, Trivy image scans, brute-force logins → `block_ip`), decision (policy `hybrid_p1`: rules v2 + live
  seasonal-naive forecast + digital-twin safety override + a PPO policy that may only remove workers).
- **Actions** (7, nothing else): `scale_pods`, `restart_pod`, `rollback`, `scale_nodes`, `replace_node`,
  `block_ip`, `wait`.
- **ML** (`ml/`): forecasters (LSTM, seasonal naive, trust gate), Isolation Forest anomaly detection, a queueing
  digital twin, PPO / MaskablePPO trained in the twin.
- **Backend** (`backend/`): FastAPI, JWT roles (viewer / operator), read-only REST + WebSocket; the LLM (`llm.py`)
  only returns JSON matching a schema (explanations, proposals) and never executes anything.
- **Dashboard** (`frontend/`, React + Vite): Overview, AI Activity, Forecast, Security, Decisions, Ask the AI,
  What-If, Results, Fault Lab, Replay, Audit Log. Everything shown is recorded data (loop passes, audit log,
  Prometheus, result files); What-If is labelled as a twin estimate.

More detail: `ai-infra-manager/CLAUDE.md`, `target-app/CLAUDE.md`, `ai-infra-manager/docs/`.

## Results (final runs, `ai-infra-manager/experiments/results/pilot_final`)

Protocol: `ai-infra-manager/docs/final_protocol.md`. Recorded German-Wikipedia hourly pageviews (CC0) on **reserved
days** (2026-11-14..20, never used for training, tuning or tests), each day compressed to 60 minutes with a flash
sale; **3 repeats per method** in a balanced order; the same start state, machines and traffic for every method.
Ours was **frozen before the final runs** (candidate c1b, chosen on a separate validation run by a fixed rule).
Mean ± sd over 3 repeats, measured day + 20-min tail:

| | Threshold + ASG | HPA + ASG | Ours |
|---|---|---|---|
| time over the 300 ms p95 target | 0 s | 0 s | 0 s (every repeat) |
| worker cost | $0.1042 ± 0.0150 | $0.1037 ± 0.0141 | **$0.0748 ± 0.0160** (−28 % vs HPA, paired: −$0.027 / −$0.033 / −$0.027) |
| pod changes | 9.0 ± 0 | 18.3 ± 3.1 | **3.0 ± 1.0** |
| node changes | 1.0 ± 0 | 1.0 ± 0 | 3.3 ± 1.2 (more) |

In the measured hour alone the cost saving varied a lot between repeats (−$0.0004, −$0.0027, −$0.0269). n = 3:
these are measured values, not significance claims.

Fault phase (same load, one slot each, 10-minute window):

| fault | Ours | plain Kubernetes |
|---|---|---|
| password-guessing attack | blocked, 25 s | not recovered |
| bad version deployed | rolled back, 30 s | not recovered |
| memory leak (repeating OOMs) | rolled back, 2 min 11 s | not recovered |
| a worker machine stops | replaced, 2 min 11 s, 0 SLA s | 6 min 01 s, 300 SLA s |

Statistics: `experiments/final_stats.py` → `final_stats.json`; figures: `docs/analysis/figures/`; dashboard
screenshots: `ai-infra-manager/docs/screenshots/final/`.

## How to run

Prerequisites (Windows + WSL Ubuntu in this project; any Linux works): AWS CLI with credentials, kubectl, helm,
Docker, Python 3.12 (`uv`), Node 20+. Shared names (region `ap-south-1`, tag `project=capstone`, namespaces, ASG
`capstone-workers`, …) are in `CLAUDE.md`. Every script that creates, changes or deletes AWS resources prints what it
will do; review it before running.

1. **Cluster and app** (`target-app/`): `./setup.sh` (security group, IAM role, server, k3s, monitoring, `web`),
   `./faults.sh <fault>` for manual fault tests. Teardown: `./teardown.sh`.
2. **Manager environment** (`ai-infra-manager/`):
   `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt`,
   `cp .env.example .env` and fill it in (never commit it), `docker compose up -d` for a local Postgres,
   `.venv/bin/python -m pytest -q` (all tests run offline).
3. **In-cluster manager**: `scripts/manager.sh secrets | tls | base | apps <image> | switch cluster|none | status`
   (image built with `docker build --build-context wheels=wheels`, pushed to a private registry).
   The loop runs in **recommend** mode unless switched to autonomous for an experiment.
4. **Dashboard locally**: `.venv/bin/python -m backend.main` and `cd frontend && npx vite`; users:
   `NEW_PASSWORD=… .venv/bin/python -m backend.auth add-user <name> --role viewer|operator`.
5. **Experiments**: `experiments/pilot.sh setup | start | status | faults`, then `experiments/pilot_finish.sh
   collect | report | teardown | verify`; checklist: `docs/final_run_checklist.md`.
6. **Demo**: `ai-infra-manager/docs/guide_demo.md`.

## Safety design

- **One door to the infrastructure**: only `core/actions.py` calls Kubernetes / AWS write APIs. Agents, ML, the
  backend and the LLM cannot (tested); the dashboard has no path to inject faults.
- **Guardrails before anything else**: 7 allowed actions; pods 1–10, worker nodes 0–2; never the server or the
  load-generator worker; `block_ip` never for private, cluster, VPC, operator or own addresses, TTL 1–60 min,
  max 20 entries, auto-expiry; rollback only to a recorded known-good image; a security veto (e.g. no scale-up of
  an image with critical vulnerabilities).
- **Modes**: `manual | recommend | autonomous`; autonomous needs an explicit flag. Asymmetric cooldowns and a
  no-repeat rule stop flapping. Exactly one active loop (control ConfigMap + Lease).
- **Every action is audited and verified**: a write-ahead `pending` record goes to Postgres **and** S3 before the
  change (nothing happens if either write fails); the result overwrites it. After 60 s the verifier re-reads the
  metrics and reverts a scale-down that made things worse; other surprises are flagged for a human.
- **LLM boundaries**: JSON-only outputs validated by Pydantic, prompts redacted, answers grounded in recorded ids
  and numbers; a proposed change becomes a card that only an Operator can confirm, through the same guardrails.
- **Honest numbers**: results, prices and accuracy come from files and APIs (no invented values); result files are
  never edited by hand; the final runs used reserved data and a frozen system.
- **Secrets and cost**: `.env`, kubeconfig, keys and certificates are git-ignored and excluded from images;
  private image registry; no EKS, NAT Gateway or load balancer; workers scale to 0 when idle.
