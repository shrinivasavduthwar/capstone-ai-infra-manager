# target-app — the workload managed by the AI system

A small FastAPI service deployed on AWS EC2 running k3s. Its only job is to produce
realistic signals (CPU, memory, disk, network, logins, failures) for the
ai-infra-manager to observe and control. Keep it simple. Shared names are in
`../CLAUDE.md`.

## Files

```
main.py           All endpoints + /metrics + CRASH_ON_START flag
requirements.txt  Pinned deps (Python 3.12 image)
requirements-old.txt  Old deps for v1-vulnerable only (Python 3.8 base)
Dockerfile        One file; ARGs BASE_IMAGE, REQS, APP_VERSION, CRASH_ON_START
build.sh          Builds (+ pushes) only the tags named: ./build.sh [--no-push] v1.1 (old tags came from v1 code)
web-v1.1-patch.yaml  v1.1 rollout patch (image + blocklist ConfigMap mount); NOT applied yet
tests/           Local Docker tests: blocklist_test.sh, health_load.sh
web.yaml          Namespace demo + Deployment + NodePort Service + ServiceMonitor
monitoring-values.yaml  Helm values for kube-prometheus-stack on k3s
lib.sh            Shared names + helpers (.state, run-with-echo, ssh) for the scripts
setup.sh          AWS + k3s + Prometheus + worker ASG + S3 + deploy, run in stages
                  (DRY_RUN=1 prints changing commands only)
teardown.sh       Deletes every AWS resource tagged project=capstone
faults.sh         Failure scenarios for demos and recovery-time tests
```

## Endpoints (main.py)

| Endpoint | Behaviour |
|---|---|
| `GET /` | Returns app name, version (env `APP_VERSION`), pod name (env `POD_NAME`) |
| `GET /work?ms=50` | Busy-loop CPU for `ms` milliseconds (cap 2000) |
| `GET /io?kb=500` | Write a temp file of `kb` KB to `/data`, read it back, delete it (cap 5000) |
| `GET /payload?kb=200` | Return `kb` KB of bytes (cap 5000) to generate network traffic |
| `POST /login` | JSON `{username, password}`; 3 hardcoded demo users; logs one JSON line per attempt (time, username, source_ip, success); increments `login_failures_total{source_ip}` or `login_success_total`; source_ip from `X-Forwarded-For` if present, else client host |
| `GET /leak?mb=10` | Allocates `mb` MB and keeps it in a global list (never freed) → OOMKilled |
| `GET /health` | 200 OK (`async` since v1.1) |
| any path (v1.1) | 403 if the source IP (X-Forwarded-For, else client) is in `/etc/blocklist/blocked.json` (ConfigMap `web-blocklist`, re-read every 5 s, expired entries ignored); never for `/health`, `/metrics` |
| `GET /metrics` | Prometheus metrics via prometheus-fastapi-instrumentator + custom counters |
| env `CRASH_ON_START=true` | Process exits with error at startup → CrashLoopBackOff |

## Images (build.sh)

| Tag | How |
|---|---|
| `v1` | Normal: current slim Python base, runs as non-root user |
| `v2-broken` | Same image with `CRASH_ON_START=true` baked in |
| `v1-leaky` | Same as v1 (leak triggered via `/leak`); separate tag for the demo |
| `v1-vulnerable` | Old end-of-life Python base image so Trivy reports real CVEs |

Always build with `--platform linux/amd64`. Docker Hub user comes from env `DOCKERHUB_USER`.

## web.yaml

- Namespace `demo`; Deployment `web`, 3 replicas, image `v1`
- CPU request 200m / limit 500m; memory request 128Mi / limit 256Mi
- `emptyDir` volume at `/data` with `sizeLimit: 200Mi` (disk-full → eviction)
- Liveness + readiness probes on `/health`
- `runAsNonRoot: true`
- env `POD_NAME` from the downward API, `APP_VERSION`
- Service `web`, type NodePort, port 30080
- ServiceMonitor scraping `/metrics` every 15 s

## setup.sh (run from WSL with AWS CLI configured)

Run in stages so each step can be checked: `./setup.sh <stage>`

1. `budget`     AWS Budget with email alerts at $40, $70, $100
2. `network`    Key pair `capstone-key`, security group `capstone-sg`
                (SSH 22, 6443, 30000-32767 from my IP only; all traffic from the SG itself)
3. `iam`        Role + instance profile `capstone-ec2-role` with least-privilege policy:
                autoscaling describe/set-desired/terminate-in-ASG, ec2 describe,
                cloudwatch get-metric-data/list-metrics, s3 on the audit bucket only,
                iam read-only (get/list)
4. `server`     EC2 m7i-flex.large, Ubuntu 24.04 (AMI from SSM parameter), 30 GB gp3,
                Elastic IP; install k3s with `--tls-san <elastic-ip>`
5. `kubeconfig` Copy k3s kubeconfig to `~/.kube/config`, replace 127.0.0.1 with the Elastic IP
6. `monitoring` Helm kube-prometheus-stack, release `mon`, namespace `monitoring`,
                `serviceMonitorSelectorNilUsesHelmValues=false`
7. `workers`    Launch template (c7i-flex.large, user-data joins k3s with server private IP + token),
                ASG `capstone-workers` min 0 / max 2 / desired 0
8. `s3`         Audit bucket with public access blocked
9. `app`        `kubectl apply -f web.yaml`, wait for rollout, print app URL

Every AWS resource gets tag `project=capstone`. Save created IDs to `.state` (gitignored)
so later stages and `teardown.sh` can find them. Script must be safe to re-run.

## faults.sh

`./faults.sh <scenario>`, each prints a UTC timestamp at start:

| Scenario | Action |
|---|---|
| `kill-pod` | Delete one random `web` pod |
| `broken-deploy` | Set image to `v2-broken` |
| `memory-leak` | Set image to `v1-leaky`, then call `/leak` repeatedly |
| `fill-disk` | `kubectl exec` into one pod and write files to `/data` beyond 200Mi |
| `brute-force` | ~300 failed `/login` calls with one fake IP in `X-Forwarded-For` |
| `stop-node` | Stop one worker EC2 instance in `capstone-workers` |
| `reset` | Restore image `v1`, 3 replicas |

## Decisions (agreed before Day 1)

- Docker Hub user `shrinivas02`; repos are public (no pull secret needed).
- `v1-vulnerable`: old base image, **pip only, no apt** (EOL apt repos break builds).
- Budget alerts go to the email in `.env` (`BUDGET_EMAIL`).
- `setup.sh` also has `stop` / `start` stages: stop the server (and set the worker ASG
  to 0) when idle; keep it on for data-collection nights and experiment days.
- `network` stage is re-runnable: it replaces the SG rules for my old IP with my current IP.
  Default is my exact IP (/32). `./setup.sh network --range24` allows my whole /24
  instead (e.g. 49.36.32.0/24), for when the ISP changes the last number often; this is
  less strict (anyone in that /24 can reach ports 22, 6443, 30000-32767).
- `iam` policy also includes `pricing:GetProducts` and read-only permissions for the cost
  and security agents (EC2 volumes/SGs, S3 bucket policy / public-access block, IAM get/list).
- k3s join token is stored in the launch-template user-data. **Known limitation**, noted in
  the report (anyone with `ec2:DescribeLaunchTemplateVersions` can read it).
- Prometheus: persistent volume via k3s `local-path`, limited retention, resource limits.
  k3s-irrelevant targets/alerts (kube-controller-manager, kube-scheduler, kube-proxy,
  etcd) are disabled in the Helm values.
- **Instance types (AWS Free plan):** the account is on the Free plan, which rejected
  t3.large (`InvalidParameterCombination: not eligible for Free Tier`). Only
  free-tier-eligible types can launch, so: server **m7i-flex.large** (2 vCPU / 8 GB),
  workers **c7i-flex.large** (2 vCPU / 4 GB). Set in `lib.sh` (`SERVER_TYPE`, `WORKER_TYPE`).
  Note: `--dry-run` does NOT detect the Free plan restriction; only real launches do.
- Prices (EC2, EBS, public IPv4) are fetched from the AWS Pricing API, never guessed
  (`./setup.sh prices`). On-demand ap-south-1, fetched 2026-11-14: m7i-flex.large
  $0.10075/hr, c7i-flex.large $0.08479/hr, gp3 $0.0912/GB-month, public IPv4 $0.005/hr.
  Usage is paid from the $120 Free-plan credit; the plan cannot spend beyond it.
- **Workers run only in the server's AZ (ap-south-1a, subnet of the server)** for the rest of
  the project; `setup.sh workers` creates/pins the ASG to that one subnet. Reason: web sends
  ≈ 29 KB per request and traffic between AZs costs $0.010/GB each way (Pricing API,
  `APS3-DataTransfer-Regional-Bytes`); overload1 moved 37 GB with its worker in 1c ≈ $0.76.
  Trade-off: no AZ redundancy for workers (acceptable for a capstone). The 3-subnet setting
  is only restored if the ASG is recreated multi-AZ at teardown/handover.
- **Probes (changed 2026-11-15 after overload1):** readiness strict (1 s timeout, 5 s × 3),
  liveness tolerant (5 s timeout, 10 s × 6). With the old default 1 s liveness timeout, busy
  pods were killed under overload (58 restarts, CrashLoopBackOff). Details:
  `../ai-infra-manager/experiments/results/overload1_restarts.md`.
- **Readiness timeout 1 s → 3 s (2026-11-17, before the Day 4 live tests)**, still 5 s × 3.
  With 1 s, a saturated server failed the probe on ALL pods at once and the Service had no
  endpoints (night2: 960 s with 0 ready pods, longest 165 s, 0 restarts). **overload1 and
  night2 data were collected with the old 1 s readiness timeout.**
- **v1.1 (built Day 4, NOT deployed until the user confirms; rollout = `web-v1.1-patch.yaml`):**
  IP blocklist (ConfigMap `web-blocklist`, 403, `blocked_requests_total`) + `async def /health`.
  Measured locally (`../ai-infra-manager/experiments/results/v1.1_local_tests.md`): async alone
  does NOT keep `/health` fast under CPU overload. 40 busy `/work` threads starve the event loop of
  the GIL (1.2–1.7 s → 0.9–1.2 s at 0.5 CPU). A smaller pool (`WORKER_THREADS`, default 40 = v1)
  makes it fast (4 threads: 0.2–0.5 s) but cuts `/work` throughput, so the default stays 40.
  Pushed 2026-11-15: `shrinivas02/web:v1.1` = `sha256:eee53af7…dee7f1a5`.
- Flex instances are not burstable (no CPU-credit charges): they give a 40% CPU baseline
  and can burst to full CPU most of the time.
- Pinned versions: k3s `v1.37.2+k3s1` (server and workers must match),
  kube-prometheus-stack chart `93.3.0`.
- Worker nodes join with `--node-name <EC2 instance id>` and label `capstone/role=worker`,
  so the manager maps node ↔ instance directly. Workers get no IAM instance profile.
- Budget uses `IncludeCredit=false` so alerts fire on real spend, not spend after credits.
- Trivy on `v1` still lists many Debian CVEs (mostly unfixed upstream); `v1-vulnerable`
  differs by CRITICAL findings, EOSL OS and old Python packages. The security agent should
  judge on CRITICAL / EOSL / fix-available, not raw totals.

## Rules

- Show every AWS create/delete command before running it.
- Test locally with Docker before pushing images.
- Keep main.py under ~200 lines; no database, no extra services.
