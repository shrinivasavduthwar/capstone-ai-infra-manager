#!/usr/bin/env bash
# 15-min recommend-mode check of the in-cluster manager (ASG 0, web v1.1 x3). Run from WSL in ai-infra-manager/:
#   ./scripts/manager_check.sh <image>
# 1. loop_location -> cluster, apps deployed (loop in RECOMMEND mode), rollouts complete
# 2. dashboard over TLS from this laptop: /api/health 200, / = the dashboard, /api/passes 401 without a login
# 3. a laptop loop started on purpose for 3 min must stay IDLE (the lease is held by the cluster loop)
# 4. every minute for 15 min: the lease holder (must always be the one cluster loop), loop pod restarts
# 5. from the in-cluster Postgres: passes in the window, pass time, errors, overruns
set -uo pipefail
cd "$(dirname "$0")/.."
IMAGE=${1:?image}
OUT=experiments/results/manager_check
mkdir -p "$OUT"
log() { echo "$(date -u +%H:%M:%SZ) $*" | tee -a "$OUT/check.log"; }
kc() { kubectl --request-timeout=30s "$@"; }
: > "$OUT/check.log"

[[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
      --query 'AutoScalingGroups[0].DesiredCapacity' --output text) == 0 ]] || { log "ASG is not 0: stop"; exit 1; }
log "switch: $(./scripts/manager.sh switch cluster)"
./scripts/manager.sh apps "$IMAGE" | tee -a "$OUT/check.log"
kc -n ai-manager rollout status deploy/ai-manager-backend --timeout=300s
kc -n ai-manager rollout status deploy/ai-manager-loop --timeout=300s
T0=$(date -u +%Y-%m-%dT%H:%M:%SZ)
log "rollouts complete; loop pod on $(kc -n ai-manager get pod -l app=ai-manager-loop -o jsonpath='{.items[0].spec.nodeName}')"

EIP=$(cd ../target-app && bash -c 'source ./lib.sh >/dev/null 2>&1; state_get EIP')
URL="https://$EIP:30800"
for i in $(seq 1 12); do curl -sk -m 10 -o /dev/null "$URL/api/health" && break; sleep 5; done
log "dashboard: /api/health $(curl -sk -m 10 -o /dev/null -w '%{http_code}' "$URL/api/health"), / $(curl -sk -m 10 "$URL/" | grep -o '<title>[^<]*</title>' | head -1), /api/passes without login $(curl -sk -m 10 -o /dev/null -w '%{http_code}' "$URL/api/passes"), plain http $(curl -s -m 10 -o /dev/null -w '%{http_code}' "http://$EIP:30800/api/health")"

sleep 90
log "starting a LAPTOP loop on purpose (recommend, 3 min): it must stay IDLE"
./scripts/prom-forward.sh --start >/dev/null
timeout 200 .venv/bin/python -m agents.loop --mode recommend --interval 30 --minutes 3 > "$OUT/laptop_loop.log" 2>&1
log "laptop loop: $(grep -c 'IDLE' "$OUT/laptop_loop.log") IDLE line(s), $(grep -cE ' -> ' "$OUT/laptop_loop.log") pass(es); first line: $(grep -m1 IDLE "$OUT/laptop_loop.log" | cut -c1-200)"

holders=()
for m in $(seq 1 15); do
  h=$(kc -n demo get lease ai-manager-loop -o jsonpath='{.spec.holderIdentity}')
  holders+=("$h")
  log "minute $m: lease holder $h, renewed $(kc -n demo get lease ai-manager-loop -o jsonpath='{.spec.renewTime}'), loop restarts $(kc -n ai-manager get pod -l app=ai-manager-loop -o jsonpath='{.items[0].status.containerStatuses[0].restartCount}')"
  sleep 60
done
log "distinct lease holders in 15 min: $(printf '%s\n' "${holders[@]}" | sort -u | tr '\n' ' ')"

kc -n ai-manager exec ai-manager-postgres-0 -- sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"
select count(*) as passes, round(percentile_cont(0.5) within group (order by pass_ms)::numeric/1000, 1) as p50_s,
       round(max(pass_ms)::numeric/1000, 1) as max_s,
       sum(case when summary->>'overrun' is not null and summary->>'overrun' <> 'null' then 1 else 0 end) as overruns,
       sum(case when summary->'errors' is not null and summary->>'errors' not in ('{}', 'null') then 1 else 0 end) as passes_with_errors,
       count(distinct mode) as modes, min(mode) as mode
from loop_passes where ts >= '$T0'\"" | tee "$OUT/db_summary.txt" | sed 's/^/db: passes|p50 s|max s|overruns|passes with errors|modes|mode: /' | tee -a "$OUT/check.log"
kc -n ai-manager exec ai-manager-postgres-0 -- sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"
select summary->'errors' from loop_passes where ts >= '$T0' and summary->>'errors' not in ('{}', 'null') limit 3\"" \
  | cut -c1-300 | sed 's/^/errors sample: /' | tee -a "$OUT/check.log"
kc -n ai-manager logs deploy/ai-manager-loop --tail=400 > "$OUT/cluster_loop.log"
log "cluster loop log: $(grep -cE ' -> ' "$OUT/cluster_loop.log") passes in the last 400 lines, $(grep -c 'PASS OVERRUN' "$OUT/cluster_loop.log") overruns, $(grep -ciE 'traceback|error' "$OUT/cluster_loop.log") error lines"
log "actions requested by the cluster loop since $T0: $(kc -n ai-manager exec ai-manager-postgres-0 -- sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"select count(*) || ' (' || coalesce(string_agg(distinct status, ','), '-') || ')' from actions where ts >= '$T0' and requested_by = 'agent'\"")"
log "web: $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas}/{.spec.replicas}'), ASG $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 --query 'AutoScalingGroups[0].DesiredCapacity' --output text)"
