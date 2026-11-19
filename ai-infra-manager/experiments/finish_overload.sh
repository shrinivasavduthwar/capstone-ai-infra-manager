#!/usr/bin/env bash
# Finish an in-cluster run (overload or night; run from WSL when the laptop is back online).
#   RUN=night2 ./experiments/finish_overload.sh   (default RUN=overload1)
#   ./experiments/finish_overload.sh            refuses if the Job is still running
#   ./experiments/finish_overload.sh --force    finish even if the Job is not done (stops it)
# Steps: check Postgres -> collect results -> export the overload window -> data-quality report ->
#        remove temporary pins -> ASG to 0 via core/actions.py -> web v1.1 x3 -> verify.
# Resumable: a re-run skips what is already done (Job gone + logs collected, CSV exported, report
# written, no workers left) instead of failing or overwriting collected data.
set -euo pipefail
cd "$(dirname "$0")/.."                        # ai-infra-manager/
RUN=${RUN:-overload1}
R=experiments/results
CSV="ml/data/collection_${RUN}.csv"
OLOG="$R/orchestrator_${RUN}.log"
log() { echo -e "\n==> $*"; }

log "0. Postgres (audit DB) reachable? Checked before anything is changed"
# Every action is audited in Postgres first; night4: with Postgres down, step 6 removed a worker
# without an audit row (core/actions.py now refuses to act without the DB, this check stops earlier).
if ! .venv/bin/python -c "from sqlalchemy import text; from core.db import engine; engine.connect().execute(text('SELECT 1'))" 2>/dev/null; then
  echo "Postgres is not reachable: start it (docker compose up -d) and re-run. Nothing was changed."; exit 1
fi
echo "ok"

./scripts/prom-forward.sh --start >/dev/null

log "1. Job status"
job=$(kubectl -n loadgen get job load-orchestrator -o name 2>/dev/null || echo "")
active=$(kubectl -n loadgen get job load-orchestrator -o jsonpath='{.status.active}' 2>/dev/null || echo "")
if [[ -n "$active" && "${1:-}" != "--force" ]]; then
  RUN=$RUN ./experiments/run_incluster.sh status
  echo "Job still running. Wait, or use --force to stop it (it then saves results and stops the load)."; exit 1
fi
if [[ -n "$active" ]]; then
  kubectl -n loadgen delete job load-orchestrator --wait=true      # SIGTERM -> safe_state + save
fi
[[ -n "$job" ]] && echo "Job present (finished)" || echo "Job already deleted"

log "2. Collect results (ConfigMap capacity-results + Job log)"
if [[ -z "$job" && -s "$OLOG" ]]; then
  echo "skipped: Job already deleted and $OLOG already collected ($(wc -l < "$OLOG") lines)"
else
  RUN=$RUN ./experiments/run_incluster.sh collect      # falls back to the S3 copy when the Job is gone
  if [[ -f "$R/capacity_${RUN}.csv" && $(wc -l < "$R/capacity_${RUN}.csv") -gt 1 ]]; then   # night runs have no capacity phase (file = one empty line)
    cp "$R/capacity_${RUN}.csv" "$R/capacity.csv"
    column -s, -t < "$R/capacity.csv" | cut -c1-200
  else
    rm -f "$R/capacity_${RUN}.csv" "$R/capacity_samples_${RUN}.csv"
  fi
fi

log "3. Export the overload window from Prometheus"
if [[ -s "$CSV" ]]; then
  echo "skipped: $CSV already exported ($(wc -l < "$CSV") lines)"
else
  start=$(jq -r 'select(.event=="overload_start" or .event=="night_start" or .event=="trace_start") | .time' "$OLOG" | head -1)
  end=$(jq -r 'select(.event=="overload_end" or .event=="night_end" or .event=="trace_end" or .event=="safe_state") | .time' "$OLOG" | head -1)
  [[ -n "$start" && -n "$end" ]] || { echo "no overload window in the log"; exit 1; }
  echo "${end%%.*}Z,halt,overload run $RUN ended (from orchestrator log)" | sed 's/+00:00//' >> "$R/collection_log.csv"
  .venv/bin/python -m core.metrics export --start "$start" --end "$end" --out "$CSV"
fi

log "4. Data-quality report"
if [[ -s "$R/collection_${RUN}_report.md" ]]; then
  echo "skipped: $R/collection_${RUN}_report.md already written"
else
  .venv/bin/python -m experiments.data_report "$CSV" "$R/locust_${RUN}.log" \
    "$R/collection_log.csv" > "$R/collection_${RUN}_report.md"
  sed -n '/## Value ranges/,$p' "$R/collection_${RUN}_report.md"
fi

log "5. Remove temporary scheduling pins, restore loadgen and web v1.1 x3 (idempotent)"
kubectl -n loadgen delete job load-orchestrator --ignore-not-found
# Clear the fail-safe stop time (the orchestrator does this too) so the next run starts normally.
kubectl -n loadgen set env deploy/locust STOP_AT- >/dev/null
kubectl -n loadgen set env deploy/replica-cycler STOP_AT- >/dev/null
./experiments/night3.sh undo          # Night 3 setup (spread, Locust pin, load-generator label); no-op otherwise
./experiments/overload.sh unisolate

log "6. Scale the worker ASG to 0 (drain + terminate + audit via core/actions.py)"
# --teardown: audited like every action, but the scale-down cooldown (anti-flapping under live
# load) is not applied, so the second worker is not refused 15 s after the first (night3).
# No raw AWS fallback: night3's `update-auto-scaling-group --desired-capacity 0` terminated a
# worker without drain or audit and left its Node object behind.
asg_ids=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers \
  --query 'AutoScalingGroups[0].Instances[].InstanceId' --output text)
workers=$(kubectl get nodes -l capstone/role=worker -o jsonpath='{.items[*].metadata.name}')
[[ -z "$workers" ]] && echo "no worker Node objects left"
for w in $workers; do
  if grep -qw "$w" <<< "$asg_ids"; then
    out=$(.venv/bin/python -m core.actions scale_nodes delta=-1 instance_id="$w" --teardown)
  else   # already gone from the ASG: only the stale Node object is left
    out=$(.venv/bin/python -m core.actions replace_node instance_id="$w")
  fi
  jq -c '{status, action_id, message}' <<< "$out"
  [[ $(jq -r .status <<< "$out") == "success" ]] || { echo "action for $w did not succeed: stopping (no fallback)"; exit 1; }
done
desired=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers \
  --query 'AutoScalingGroups[0].DesiredCapacity' --output text)
[[ "$desired" == "0" ]] || echo "WARNING: ASG desired is $desired, not 0: check the actions above (no automatic fallback)"

log "7. Verify"
for _ in $(seq 1 24); do         # terminating instances still count as ASG members for a while
  n=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers \
      --query 'length(AutoScalingGroups[0].Instances)' --output text)
  [[ "$n" == "0" ]] && break; sleep 10
done
aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers \
  --query 'AutoScalingGroups[0].{desired:DesiredCapacity,instances:length(Instances)}' --output json
echo "worker volumes left: $(aws ec2 describe-volumes --filters Name=tag:Name,Values=capstone-worker --query 'length(Volumes)' --output text)"
kubectl get nodes
kubectl -n demo get deploy web -o jsonpath='web image={.spec.template.spec.containers[0].image} replicas={.status.availableReplicas}/{.spec.replicas} nodeSelector={.spec.template.spec.nodeSelector}{"\n"}'
kubectl -n loadgen get deploy
echo "Done. Next: record per-pod capacity in CLAUDE.md and commit."
