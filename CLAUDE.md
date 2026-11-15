# Capstone: Autonomous Multi-Agent Cloud Infrastructure Manager

B.Tech CSE capstone. Two projects in this folder:

- `target-app/` — the workload being managed: a FastAPI app on AWS EC2 + k3s that
  produces CPU, memory, disk, network, login and failure signals.
- `ai-infra-manager/` — the main system: multi-agent AI that monitors, predicts,
  decides, acts, verifies and explains for the target app.

The two projects never import each other's code. They connect only through the
cluster (Kubernetes API, Prometheus) and AWS APIs.

## Shared names (use exactly these everywhere)

| Thing | Value |
|---|---|
| AWS region | `ap-south-1` |
| Resource tag | `project=capstone` |
| Kubernetes namespace (app) | `demo` |
| Deployment / Service name | `web` |
| App NodePort | `30080` |
| Monitoring namespace / Helm release | `monitoring` / `mon` |
| Worker Auto Scaling Group | `capstone-workers` |
| Security group | `capstone-sg` |
| EC2 IAM role | `capstone-ec2-role` |
| S3 audit bucket | `capstone-audit-<suffix>` (suffix set in .env) |
| Docker images | `<DOCKERHUB_USER>/web:v1`, `:v2-broken`, `:v1-leaky`, `:v1-vulnerable` |

## Metrics exposed by the target app (Prometheus)

- `http_requests_total` (labels: handler, method, status)
- `http_request_duration_seconds` histogram (labels: handler, method)
- `login_failures_total` (label: source_ip)
- `login_success_total`
- `blocked_requests_total` (label: source_ip) — v1.1+, requests refused by the IP blocklist
- `app_info` (label: version)

## Global rules

- See "Environment" below for how to run commands.
- Never commit secrets: `.env`, kubeconfig, `*.pem`, AWS keys.
- Never invent metrics, results, prices or accuracy numbers.
- Any command that creates, changes or deletes AWS resources must be shown to the
  user before it runs. Keep AWS cost low: no EKS, no NAT Gateway, no Load Balancer.

## Environment (IMPORTANT)

- I use the Claude Code desktop app on Windows. Project folder: `D:\capstone`.
- All CLI tools (aws, kubectl, helm, python3, node, git) and my AWS credentials are
  installed INSIDE WSL Ubuntu, not on Windows.
- Run EVERY shell command through WSL, like this:
  `wsl bash -lc "cd /mnt/d/capstone/target-app && <command>"`
- Inside WSL the project path is `/mnt/d/capstone` (`D:\capstone` on Windows).
- Docker works from both Windows and WSL (Docker Desktop with WSL integration).
- Bash scripts (`.sh`) must use Unix (LF) line endings and be run through WSL.
- Never print or read `~/.aws/credentials`.
