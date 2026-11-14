#!/usr/bin/env bash
# Shared helpers for setup.sh, teardown.sh and faults.sh. Sourced, not run.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Settings from ../.env (gitignored): DOCKERHUB_USER, BUDGET_EMAIL, AWS_REGION, S3_SUFFIX
set -a; source ../.env; set +a
export AWS_DEFAULT_REGION="${AWS_REGION:-ap-south-1}"
export AWS_PAGER=""

# Shared names (see ../CLAUDE.md)
PROJECT_TAG_KEY=project
PROJECT_TAG_VALUE=capstone
KEY_NAME=capstone-key
KEY_FILE="$HOME/.ssh/capstone-key.pem"   # private key lives in WSL ~/.ssh, never in the repo
SG_NAME=capstone-sg
ROLE_NAME=capstone-ec2-role
ASG_NAME=capstone-workers
LT_NAME=capstone-worker-lt
BUDGET_NAME=capstone-budget
BUCKET="capstone-audit-${S3_SUFFIX:?set S3_SUFFIX in .env}"
IMAGE_REPO="${DOCKERHUB_USER:?set DOCKERHUB_USER in .env}/web"
K3S_VERSION="v1.37.2+k3s1"        # pinned so server and workers always match
CHART_VERSION="93.3.0"            # kube-prometheus-stack
UBUNTU_AMI_PARAM=/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id
APP_PORT=30080
# The account is on the AWS Free plan, which only allows "free-tier-eligible" types.
SERVER_TYPE=m7i-flex.large        # 2 vCPU / 8 GB (instead of t3.large)
WORKER_TYPE=c7i-flex.large        # 2 vCPU / 4 GB (instead of t3.medium)

# ---------- .state file: KEY=value lines with created IDs (gitignored) ----------
STATE_FILE=.state
state_get() { grep -E "^$1=" "$STATE_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }
state_set() {
  [[ "${DRY_RUN:-0}" == 1 ]] && return 0
  touch "$STATE_FILE"
  grep -vE "^$1=" "$STATE_FILE" > "$STATE_FILE.tmp" || true
  echo "$1=$2" >> "$STATE_FILE.tmp"
  mv "$STATE_FILE.tmp" "$STATE_FILE"
}

# ---------- run: print every command that CHANGES something, then run it ----------
# DRY_RUN=1 prints the commands without running them (prints "DRYRUN" as output).
run() {
  echo "+ $*" >&2
  if [[ "${DRY_RUN:-0}" == 1 ]]; then echo "DRYRUN"; return 0; fi
  "$@"
}

log()  { echo -e "\n==> $*" >&2; }
die()  { echo "ERROR: $*" >&2; exit 1; }
need() { [[ -n "$(state_get "$1")" ]] || die "$1 not in .state — run the '$2' stage first"; }

tag_spec() {  # tag_spec <resource-type> [Name]
  local tags="{Key=$PROJECT_TAG_KEY,Value=$PROJECT_TAG_VALUE}"
  [[ -n "${2:-}" ]] && tags="$tags,{Key=Name,Value=$2}"
  echo "ResourceType=$1,Tags=[$tags]"
}

ssh_server() {  # ssh_server <command>  (runs on the k3s server as ubuntu)
  ssh -i "$KEY_FILE" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 \
      -o LogLevel=ERROR "ubuntu@$(state_get EIP)" "$@"
}

app_url() { echo "http://$(state_get EIP):$APP_PORT"; }
