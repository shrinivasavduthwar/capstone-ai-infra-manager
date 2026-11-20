# Plan (a): run the manager inside the cluster (proposal, NOT applied)

Goal: long experiments run without the laptop. Everything below is a proposal for approval; nothing is deployed.

## What runs where

| component | where | requests / limits | storage | reachable |
|---|---|---|---|---|
| agent loop (`python -m agents.loop`, LOOP_LOCATION=cluster) | load-generator worker (toleration `capstone/loadgen`), preferred; server otherwise | 250m / 1 CPU, 768Mi / 1.5Gi (Trivy DB in memory) | emptyDir for the Trivy cache | nothing (no Service) |
| backend API + dashboard (static `frontend/dist` served by FastAPI) | server | 50m / 250m, 128Mi / 384Mi | none | NodePort **30800**, TLS (self-signed), JWT login |
| PostgreSQL 16 (StatefulSet, 1 replica) | server (never terminated) | 100m / 500m, 128Mi / 512Mi | **2 Gi PVC, `local-path`** on the server's root EBS (11.1 of 30.1 GB used today) | ClusterIP only |
| models (`ml/models/*`, git-ignored, ~19 MB) | 100 Mi PVC on the server, mounted read-only | - | copied once with `kubectl cp` | - |

Namespace `ai-manager`. Prometheus in-cluster (`mon-kube-prometheus-stack-prometheus.monitoring:9090`), no port-forward.

## Decisions needed from you

1. **Image registry (the code must stay private).** `shrinivas02/web` on Docker Hub is public; a manager image there
   would publish the code. Options:
   - **A (recommended): a PRIVATE Docker Hub repository** `shrinivas02/ai-manager`. You create it as private in
     the Docker Hub UI (a push to a new name creates a PUBLIC repo by default), and you create the pull secret
     yourself (I never handle the token):
     `kubectl -n ai-manager create secret docker-registry dockerhub-pull --docker-username=shrinivas02 --docker-password=<access token>`.
     Cost $0 (the free plan has private repositories with limits; please check your plan shows one available).
   - B: Amazon ECR private repo: AWS change (repository + pull permissions for the node role + a token refresh
     job, ECR tokens expire after 12 h), ~1.4 GB at $0.10/GB-month ~ $0.14/month.
2. **Instance metadata hop limit on workers (AWS change, $0).** The server allows pods to reach the instance role
   (IMDSv2 hop limit 2); the worker launch template `capstone-worker-lt` has no hop limit (default 1), so a pod on
   a worker cannot get AWS credentials. Proposed: a new launch template version with only this change, made default:
   `aws ec2 create-launch-template-version --launch-template-name capstone-worker-lt --source-version '$Latest' --launch-template-data '{"MetadataOptions":{"HttpTokens":"required","HttpEndpoint":"enabled","HttpPutResponseHopLimit":2}}'`
   `aws ec2 modify-launch-template --launch-template-name capstone-worker-lt --default-version <new>`
   Only instances launched afterwards get it (none are running now). Alternative without an AWS change: run the
   loop on the server only (it then shares the server's 2 vCPU with web during experiments, which changes the
   measured capacity), or `hostNetwork: true` for the loop (bypasses the hop count, weaker isolation). Not recommended.
3. **TLS on the NodePort:** a self-signed certificate (Kubernetes Secret, browser warning once) so the JWT and
   passwords never cross the internet in clear text. Recommended; plain HTTP is the alternative.

No other AWS change: the security group already allows the NodePort range 30000-32767 from your range only, and
the instance role policy `capstone-ec2-policy` already has everything the loop calls (ASG describe / set-desired /
terminate, EC2 / CloudWatch read, Pricing, the S3 security checks, the audit bucket objects, IAM read). The S3
audit stays exactly as it is (same bucket and keys, written by core/actions.py).

## Secrets (never in an image or in git)

`ai-manager/manager-secrets`, created on the laptop from `.env` with only the needed keys (DATABASE_URL pointing at
the in-cluster Postgres, POSTGRES_PASSWORD, JWT_SECRET, GEMINI_API_KEY, GROQ_API_KEY, AUDIT_BUCKET, DOCKERHUB_USER)
via `kubectl create secret generic --from-env-file=<temp file>` (file deleted afterwards, values never printed);
`ai-manager/backend-tls` (self-signed key + cert); the Docker Hub pull secret (you). The image gets no `.env`
(`.dockerignore`: .env, *.env, ml/models, .cache, experiments/results, frontend/node_modules, .venv).

## Least-privilege RBAC for the loop (ServiceAccount `ai-manager-loop`)

From what core/actions.py and the collectors call (and nothing else):

| scope | resources | verbs |
|---|---|---|
| demo | deployments | get, list, patch, update (scale, rollback) |
| demo | deployments/scale | get, patch |
| demo | replicasets, events | get, list |
| demo | pods | get, list, delete (restart_pod) |
| demo | pods/log | get (brute-force LoginWindow) |
| demo | pods/eviction | create (drain) |
| demo | configmaps `web-blocklist`, `ai-manager-control` | get, create, update |
| demo | leases `ai-manager-loop` (coordination.k8s.io) | get, create, update |
| loadgen, monitoring | pods | get, list (security posture) |
| cluster | nodes | get, list, patch (cordon), delete (stale Node objects) |
| cluster | nodes/proxy | get (kubelet stats: /data disk) |

The backend's ServiceAccount gets no Kubernetes permissions (it only reads Postgres). Pods run as non-root,
no privilege escalation, all capabilities dropped.

## Trivy without Docker

The manager image includes the `trivy` binary (copied from `aquasec/trivy:0.76.2` in a multi-stage build).
`ImageScanner` uses `trivy image --image-src remote` (pulls only the image metadata/layers from the registry, no
Docker daemon) when Docker is not available; it already runs in a background thread, time-boxed, and never blocks
a pass. Vulnerability DB cached in an emptyDir (re-downloaded after a pod restart).

## Never two loops at once (implemented and tested, `tests/test_loop_guard.py`)

- ConfigMap `demo/ai-manager-control`: `loop_location = laptop | cluster | none` (a missing ConfigMap means
  laptop, today's behaviour). Switch with `./scripts/manager.sh switch cluster|laptop|none`.
- Lease `demo/ai-manager-loop` (90 s, renewed every pass): a loop runs a pass only if `loop_location` names its own
  location AND it holds the lease; otherwise it logs `IDLE (not the active loop)` and does nothing.
- core/actions.py refuses every agent request from a process without a fresh lease (humans and teardown are not
  affected). A crashed loop's lease expires after 90 s.

## Postgres migration (the local data comes along)

1. Stop the laptop loop. `pg_dump` of the local `capstone-postgres` (all tables: actions, decisions, loop_passes,
   agent_reports, metrics, known_good, open_failures, users, experiments) to a file in the scratchpad.
2. Restore into the in-cluster Postgres (`kubectl exec -i ... psql`), compare row counts per table.
3. The laptop Postgres stays as it is (a backup) until you say otherwise. `manager.sh dump` writes a pg_dump to
   `s3://capstone-audit-<suffix>/db/<date>.sql.gz` at the end of a run (the existing bucket).

## Deploy and check (after your approval)

1. Build the image locally, push to the private repository (A) once you confirm it is private.
2. `manager.sh deploy`: namespace, secrets, RBAC, Postgres + PVC, migration, models PVC, backend + dashboard
   (NodePort 30800, TLS), loop Deployment with `--mode recommend` and `LOOP_LOCATION=cluster`.
3. `manager.sh switch cluster` (the laptop loop is stopped and, by the guard, could not act anyway).
4. 15-min recommend-mode check (ASG 0, web v1.1 x3: no workers needed): passes every 30 s, no errors, no overrun,
   dashboard login from your IP works, the laptop loop started on purpose stays `IDLE`, Trivy scans finish in the
   background.
5. Commit the manifests, Dockerfile, manager.sh and the results.

Cost: $0/h extra for instances (server and load-generator worker already exist during experiments); a 2 Gi +
0.1 Gi PVC on the existing EBS volume ($0); registry A $0. Work: about half a day.

---

# DEPLOYED 2026-11-20 (recommend mode)

## What was done

| step | result |
|---|---|
| image | built OFFLINE from the local venv's wheels (`scripts/venv_wheels.py`, `wheels/` git-ignored, BuildKit bind mount: no PyPI, never a layer), pushed to the **private** repo as `shrinivas02/ai-manager:1356f35` (digest `sha256:fb8c1c41...5452ddc41d`, upload 8 min 16 s). Before and after the push the anonymous Docker Hub API returned 404 and an anonymous pull token got no access. Inside: uid 10001, no .env / keys / kubeconfig / wheels; trivy 0.76.2; torch 2.15.0+cpu; dashboard built; 71 model files |
| AWS (approved) | launch template `capstone-worker-lt` **version 2** = default (only change: IMDSv2 hop limit 2); the ASG uses `$Default`. Nothing else changed on AWS |
| secrets | `ai-manager/manager-secrets` from .env (dashboard passwords and PROMETHEUS_URL left out; DATABASE_URL pointed at the in-cluster Postgres; values never shown); `ai-manager/backend-tls` self-signed for the server's public IP, SHA-256 fingerprint `35:30:31:49:EE:52:96:06:A1:65:67:85:EE:52:43:24:95:35:EB:BD:DC:76:5F:8D:94:E3:7B:50:BE:6B:BC:A0`; `ai-manager/dockerhub-pull` by the user |
| Postgres + migration | StatefulSet on the server, 2 Gi local-path PVC; **row counts identical** laptop vs cluster: actions 229, agent_reports 6075, decisions 1011, experiments 0, known_good 1, loop_passes 576, metrics 576, open_failures 0, users 2. The laptop Postgres is unchanged (backup) |
| first start | both pods crashed: `kubectl --from-env-file` keeps dotenv inline comments (`MODE=recommend   # ...`). Fixed in `manager.sh secrets` (strip ` # ...`, quotes), Secret re-applied, restarted |

## 15-min recommend-mode check (`scripts/manager_check.sh`, results in `experiments/results/manager_check/`)

ASG 0, web v1.1 x3, loop_location = cluster.

| check | result |
|---|---|
| dashboard over TLS from the laptop | `/api/health` 200, `/` serves the dashboard ("Infra Manager"), `/api/passes` without login **401**, plain HTTP on 30800 refused (000) |
| laptop loop started on purpose (3 min) | **IDLE**: "ai-manager-control.loop_location=cluster: the laptop loop stays idle", 0 passes |
| lease holder, sampled every minute for 15 min | always the same single holder `cluster/ai-manager-loop-76b68fcf58-x5ftv/1`; loop restarts 0 |
| in-cluster passes (DB, 20 min) | 40 passes, p50 **1.4 s** (laptop: 9-14 s; Prometheus is local now), max 5.6 s, 0 overruns, 0 passes with errors, mode recommend only |
| actions | 40 requests, all `recommended` (nothing executed in recommend mode) |
| Trivy without Docker | remote scans done in the background in the pod (running v1.1 by digest + the rollback-target image); vulnerability DB 1.7 GB -> cache volume raised 2 -> 4 Gi |
| loop pod replaced (that change) | new pod IDLE until the old pod's lease expired (90 s), then ACTIVE at 14:38:37: never two active loops |

## How to open the dashboard

From your machine (your IP range is the only one `capstone-sg` allows on 30000-32767):
`https://<server public IP>:30800` (the EIP in `target-app/.state`). The certificate is self-signed: accept it once
after checking the fingerprint above. Log in with `viewer` or `operator` (passwords in your `.env`). Plain HTTP is
refused.

## Switch the loop

- Back to the laptop: `./scripts/manager.sh switch laptop`, then start the laptop loop as before (e.g.
  `day7_live.sh` / `.venv/bin/python -m agents.loop ...`). The cluster loop goes IDLE at its next pass; the laptop
  loop takes the lease when the cluster's lease expires (<= 90 s). The laptop loop still needs the Prometheus
  port-forward and writes to the LAPTOP Postgres (the two databases are separate from now on: migrate again
  if the laptop should continue with the cluster's history).
- To the cluster: `./scripts/manager.sh switch cluster`.
- Nobody: `./scripts/manager.sh switch none`.
- Mode of the cluster loop: `./scripts/manager.sh mode recommend|autonomous` (autonomous adds --allow-autonomous;
  only after your go-ahead for an experiment). Status: `./scripts/manager.sh status`.
- Note: on the server the loop shares 2 vCPU with web; for experiments, start the load-generator worker first
  (`night3.sh setup`) and restart the loop (`kubectl -n ai-manager rollout restart deploy/ai-manager-loop`) so it
  moves next to Locust (preferred affinity).
