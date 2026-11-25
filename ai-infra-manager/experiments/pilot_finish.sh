#!/usr/bin/env bash
# Pilot finish (docs/pilot_finish.md). From WSL in ai-infra-manager/. Every step is resumable and safe to re-run.
#   ./experiments/pilot_finish.sh precheck | status | collect | report | teardown | aws-cleanup | verify | all
set -uo pipefail
cd "$(dirname "$0")/.."
R=experiments/results
PY=.venv/bin/python
RUN=${RUN:-$(awk -F, 'NR>1 && $2==0 {r=$1} END {print r}' $R/pilot_runs.csv)}
D=$R/pilot_$RUN
BUCKET=$($PY -c 'from core.config import settings; print(settings.audit_bucket)' 2>/dev/null)
kc() { kubectl --request-timeout=30s "$@"; }
asg() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
          --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text; }
field() { awk -F, -v r="$RUN" -v c="$1" 'NR==1 {for (i=1;i<=NF;i++) h[$i]=i} $1==r {print $h[c]}' $R/pilot_runs.csv; }

case "${1:-}" in
  precheck) RUN=$RUN ./experiments/planb_finish.sh precheck ;;
  status)
    ./experiments/pilot.sh status "$RUN"
    echo "teardown job: $(kc -n ai-manager get job "planb-teardown-$RUN" -o jsonpath='succeeded={.status.succeeded} failed={.status.failed}' 2>/dev/null || echo 'not started')"
    a=$(kc -n ai-manager get job "pilot-$RUN" -o jsonpath='{.status.active}' 2>/dev/null)
    if [[ -z $a || $a == 0 ]] && kc -n ai-manager get configmap planb-status -o jsonpath='{.data.summary\.json}' | grep -q "\"run\": \"$RUN\".*\"final\": true"
    then echo "FINISHED"; else echo "NOT FINISHED: planned end $(field planned_end_utc) (+ teardown ~5 min)"; exit 1; fi ;;
  collect)
    mkdir -p "$D"
    aws s3 cp "s3://$BUCKET/experiments/pilot/$RUN/" "$D/" --recursive --only-show-errors; ls "$D"
    t0=$(date -u -d "$(field first_trace_start_utc) - 15 minutes" +%FT%TZ); t1=$(date -u -d "$(field planned_end_utc) + 20 minutes" +%FT%TZ)
    [[ -s $D/pilot_metrics.csv ]] || $PY -m core.metrics export --start "$t0" --end "$t1" --out "$D/pilot_metrics.csv"
    [[ -s $D/asg_activities.json ]] || aws autoscaling describe-scaling-activities --auto-scaling-group-name capstone-workers \
        --region ap-south-1 --max-items 300 --output json > "$D/asg_activities.json"
    [[ -s $D/db_actions.csv ]] || kc -n ai-manager exec ai-manager-postgres-0 -- sh -c \
      "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"\\copy (select id, ts, action, params, requested_by, mode, status, verified, message from actions where ts >= '$t0' order by id) to stdout with csv header\"" > "$D/db_actions.csv"
    [[ -s $D/db_loop_passes.csv ]] || kc -n ai-manager exec ai-manager-postgres-0 -- sh -c \
      "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"\\copy (select id, ts, policy, mode, pass_ms, decide_ms, summary from loop_passes where ts >= '$t0' order by id) to stdout with csv header\"" > "$D/db_loop_passes.csv"
    echo "db_actions $(($(wc -l < "$D/db_actions.csv") - 1)) rows, db_loop_passes $(($(wc -l < "$D/db_loop_passes.csv") - 1)) rows" ;;
  report) $PY -m experiments.pilot_report "$D" ;;
  teardown) RUN=$RUN ./experiments/planb_finish.sh teardown ;;
  aws-cleanup)
    aws autoscaling delete-policy --auto-scaling-group-name capstone-workers --policy-name pilot-target-tracking-server-cpu --region ap-south-1 2>/dev/null \
      && echo "deleted leftover target-tracking policy" || echo "no target-tracking policy left (ok)"
    ./scripts/pilot_aws.sh remove ;;
  verify)
    RUN=$RUN ./experiments/planb_finish.sh verify | grep -v 'quality ok'
    echo "pilot policies on the role: $(aws iam list-role-policies --role-name capstone-ec2-role --query PolicyNames --output text)  (expect only capstone-ec2-policy)"
    echo "ASG scaling policies: $(aws autoscaling describe-policies --auto-scaling-group-name capstone-workers --region ap-south-1 --query 'ScalingPolicies[].PolicyName' --output text)  (expect empty)"
    echo "HPA in demo: $(kc -n demo get hpa --no-headers 2>/dev/null | wc -l)  (expect 0)" ;;
  all) "$0" precheck && "$0" status && "$0" collect && "$0" report; "$0" teardown; "$0" aws-cleanup; "$0" verify ;;
  *) sed -n '2,3p' "$0"; exit 2 ;;
esac
