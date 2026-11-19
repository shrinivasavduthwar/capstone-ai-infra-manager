# Day 7 step 4: plans for approval (nothing here is built yet)

Prices: AWS Pricing API cache of 2026-11-19 18:17 UTC (`.cache/prices.json`), ap-south-1.
- c7i-flex.large worker: $0.08479/h + public IPv4 $0.005/h + 20 GB gp3 ($0.0912/GB-month) = **$0.0923/h**
- m7i-flex.large server: $0.10075/h; it runs all the time already, so it is not counted as extra cost below.

Measured on the laptop (2026-11-19/20):
- one agent-loop pass (hybrid_p1, live read-only): peak RSS **585 MB** (torch + SB3 + LSTM + twin)
- backend API: **80 MB**
- local Postgres: 45 MiB RAM, database **11 MB**
- live pass time: 16-20 s, almost all of it in collect; the decision itself takes 15-29 ms
- Locust used at most 0.25 cores (overload1)

## a. Run the manager inside the cluster (unattended long experiments)

**Why.** Today the loop, Postgres and the backend run on the laptop. A night-long autonomous experiment
would stop when the laptop sleeps or the Wi-Fi changes.

**Design (no new instance):**

| component | where | requests / limits | storage |
|---|---|---|---|
| agent loop (`python -m agents.loop`) | the load-generator worker (tolerates its taint `capstone/loadgen`), next to Locust | 250m / 1 CPU, 768Mi / 1Gi | none |
| backend API | same worker | 50m / 250m, 128Mi / 256Mi | none |
| PostgreSQL 16 | the server node (never terminated) | 100m / 500m, 128Mi / 512Mi | 2 Gi local-path PVC on the server's root EBS |
| dashboard (static) | served by the backend (or a 10m nginx) | - | - |

- **Image:** one manager image (`<DOCKERHUB_USER>/manager:<git-sha>`) built from requirements.txt with the
  CPU torch wheel, so roughly the size of the 1.4 GB venv.
  - The models in `ml/models/` are git-ignored and the Docker Hub repo is public, so they are not baked in.
    They are copied at deploy time (`kubectl cp`; the whole `ml/models/` folder is 19 MB, the live set is a part of it) into a small PVC that the loop mounts read-only.
- **Kubernetes access:** a dedicated ServiceAccount with a Role/ClusterRole limited to exactly what
  `core/actions.py` does:
  - demo: deployments/scale get/patch, deployments patch (rollback), pods get/list/delete, pods/eviction
    create, configmaps get/create/update (blocklist only), events list
  - cluster: nodes get/list/patch (cordon)/delete
  - read access for collectors
- **AWS access:** the EC2 instance role `capstone-ec2-role` gets one extra inline policy, scoped to:
  - `capstone-workers`: autoscaling Describe*, TerminateInstanceInAutoScalingGroup, SetDesiredCapacity
  - ec2 Describe*
  - pricing GetProducts
  - s3 PutObject on `capstone-audit-<suffix>/actions/*` and `/experiments/*`
  - cloudwatch GetMetricData
  - **I would show this policy JSON before applying it.**
- **Secrets:** a Kubernetes Secret created from `.env` on the laptop (`kubectl create secret generic
  manager-env --from-env-file=.env`). It holds the DB password, JWT_SECRET (new, >= 32 chars), GEMINI/GROQ
  keys and the audit bucket. It is never committed or printed.
- **Prometheus:** in-cluster URL `http://mon-kube-prometheus-stack-prometheus.monitoring:9090`, so no
  port-forward is needed.
- **Safety:** unchanged.
  - Every write still goes through `core/actions.py` (write-ahead audit, guardrails, cooldowns).
  - The loop's own worker is the load-generator worker, which `actions.py` already refuses to remove or replace.
  - `--allow-autonomous` stays explicit in the Deployment args.
  - A ConfigMap flag `manager-control: paused` (like the cycler) lets you stop it without kubectl delete.
- **Durability:** Postgres lives on the server's disk.
  - At the end of a run: `pg_dump` to `s3://capstone-audit-<suffix>/db/<run>.sql.gz`.
  - The S3 audit objects are written per action anyway.
- **Access from the laptop:** `kubectl port-forward svc/manager-api 8000`. No LoadBalancer and no Ingress
  (cost rule).
- **Extra cost:** **$0/h for instances.** It uses the server and the load-generator worker that experiments
  already run.
  - A 24/7 manager without experiments would need its own worker: $0.0923/h = **$2.22/day**. Not proposed.
  - S3: one dump per run (MB), negligible; not priced here.
- **Work:** about 0.5 day.
  - Dockerfile, manifests (Deployment ×2, StatefulSet, Service ×2, RBAC, PVC), IAM policy (shown first),
    and a `manager.sh deploy|pause|resume|dump|undo` script.
  - Then a 30-min recommend-mode soak, then autonomous.

## b. Targeted data for twin v3

**Why.** Twin v2 still predicted 0 of a2's 5 SLA breaches (fast ramps). Its uniform 1 SLA minute per
day on Night 4 contradicts the measured 0 s, so the transient terms need data from exactly those
situations.

| campaign | design | runs | duration |
|---|---|---|---|
| ramp-speed sweep | offered load 50 -> 300 req/s in 1, 2, 5, 10 min; hold 5 min; down 5 min. Web 3 -> 8 pods by a FIXED schedule (no agent), server + 1 web worker, Locust reconnecting (as Day 4 a2) | 4 speeds × 3 repetitions = 12 | 12 × ~16 min ≈ 3.2 h |
| node add under load | demand rises to 1.3× server capacity; the worker is requested at -5, -2, 0, +2 min relative to saturation (fixed, no agent); measure per-node traffic split, p95 and Ready times per pod | 4 timings × 2 = 8 | 8 × ~20 min ≈ 2.7 h |
| labelled fault campaign | faults b (broken deploy), c (memory leak), d (disk fill), e (stop node), f (brute force), kill-pod; at 2 load levels (60 / 150 req/s); every window labelled in `fault_log.csv`; agent in RECOMMEND mode so faults run their natural course | 6 × 2 loads × 3 = 36 | 36 × ~8 min ≈ 4.8 h |

- Total: **≈ 10.7 h**, one in-cluster night with the orchestrator (pause/resume points between campaigns).
  Much easier with plan (a).
- **Cost:**
  - load-generator worker 10.7 h + web worker ≤ 10.7 h ≤ 21.4 worker-hours × $0.0923 = **≤ $1.98**
  - e: the stop-node runs cost one replacement launch each (inside the same hours)
  - no cross-AZ transfer (ASG pinned to 1a)
- Trace days: none needed (synthetic ramps, constant loads). It never touches the reserved days.
- Use: fit twin v3 (ramp/lag/connection terms per ramp speed and node-add timing) on ramp runs 1-2 and node
  runs 1; validate on repetition 3 and node runs 2; test once on Day 4 a/a2 + Night 4 (as before). Faults ->
  failure / anomaly evaluation with labels.

## c. Offline forecasting on months of real Wikipedia traffic (laptop only)

**Why.** Night 3 / Night 4 give 12 + 12 compressed days. A longer real series tests whether the LSTM's
edge (Night 4 MAE 8.95 vs 10.36) holds over seasons, weekdays and holidays.

- **Data:** de.wikipedia hourly pageviews, the same REST API and licence (CC0) as the traces, with a generic
  User-Agent.
  - 2025-11-01 .. 2026-10-11, ~11 months, ~8,000 hourly points. It downloads in minutes.
- **Excluded (never downloaded for training or testing here):**
  - Night 4 days 2026-10-13..24 and the day before (10-12, Night 4 warm-up)
  - DST 10-25..11-01
  - Night 3 days 2026-11-02..13
  - the reserved final-experiment days 2026-11-14..21
- **Splits (fixed before training, whole weeks):**
  - train 2025-11-03 .. 2026-08-16
  - validation 2026-08-17 .. 2026-09-13 (4 weeks)
  - **fresh test 2026-09-14 .. 2026-10-11 (4 weeks)**, run once
  - The DST change on 2026-03-29 is handled by using local (Europe/Berlin) hours.
- **Two views:**
  - (1) real time: hourly series, horizons 1-24 h
  - (2) the same compressed-day transform as `build_trace.py` (60 min per day, 15-s steps, flash sale
    added), so the numbers are comparable with Night 3 / Night 4
- **Models:** last value, moving average, seasonal naive (daily and weekly), the current LSTM (time of day +
  seasonal input), and the LSTM retrained on the long train split.
  - Metrics: MAE / RMSE and early-warning P/R/lead on view 2, as in day5_ml.md.
  - Choice on validation, test once (a script guard like `forecast_night3.py test`).
- **Cost:** $0 (no cluster, no AWS).
- **Duration:** ~2-3 h CPU (download minutes; 3 seeds × 2 LSTMs).
- **Does not change the live forecaster** unless the fresh test supports it and you approve.

## Order I would suggest

c first (laptop only, no cost), then a (manager in the cluster), then b (a night that needs a).
