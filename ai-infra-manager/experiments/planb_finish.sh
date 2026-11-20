#!/usr/bin/env bash
# Plan (b) finish, run by the user (docs/plan_b_finish.md). From WSL in ai-infra-manager/. Every step is resumable
# and safe to re-run: it skips what is already done.
#   ./experiments/planb_finish.sh precheck     Docker, local Postgres, kubectl, Prometheus port-forward
#   ./experiments/planb_finish.sh status       finished or not (Job, final save, teardown Job)
#   ./experiments/planb_finish.sh collect      S3 files, Prometheus export, ASG activities, in-cluster DB rows
#   ./experiments/planb_finish.sh faultlog     append the fault labels to results/fault_log.csv (once)
#   ./experiments/planb_finish.sh report       data-quality report -> planb_quality.json
#   ./experiments/planb_finish.sh teardown     only if needed: night3.sh undo + audited worker removal -> ASG 0
#   ./experiments/planb_finish.sh verify       final state
#   ./experiments/planb_finish.sh all          everything above in order (stops if the run is not finished)
set -uo pipefail
cd "$(dirname "$0")/.."
R=experiments/results
PY=.venv/bin/python
RUN=${RUN:-$(awk -F, 'NR>1 && $2==0 {r=$1} END {print r}' $R/planb_runs.csv)}
D=$R/planb_$RUN
BUCKET=$($PY -c 'from core.config import settings; print(settings.audit_bucket)' 2>/dev/null)
kc() { kubectl --request-timeout=30s "$@"; }
asg() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
          --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text; }
field() { awk -F, -v r="$RUN" -v c="$1" 'NR==1 {for (i=1;i<=NF;i++) h[$i]=i} $1==r {print $h[c]}' $R/planb_runs.csv; }

precheck() {
  docker info >/dev/null 2>&1 && echo "ok   Docker Desktop" || { echo "FAIL Docker Desktop is not running: start it, then re-run"; return 1; }
  docker compose up -d >/dev/null 2>&1; sleep 2
  docker exec capstone-postgres pg_isready >/dev/null 2>&1 && echo "ok   local Postgres" || { echo "FAIL local Postgres (docker compose up -d)"; return 1; }
  if kc get --raw /readyz >/dev/null 2>&1; then echo "ok   kubectl reaches the cluster"
  else echo "FAIL kubectl cannot reach the cluster: your IP probably changed. Run:"
       echo "     (cd ../target-app && ./setup.sh network --range24 --add)   then re-run precheck"; return 1; fi
  ./scripts/prom-forward.sh --start >/dev/null; sleep 4
  ./scripts/prom-forward.sh --check >/dev/null 2>&1 && echo "ok   Prometheus port-forward (localhost:9090)" || { echo "FAIL Prometheus port-forward"; return 1; }
  [[ -n $RUN ]] && echo "ok   run: $RUN (planned end $(field planned_end_utc))" || { echo "FAIL no run in $R/planb_runs.csv"; return 1; }
}

finished() {   # 0 = finished
  local a; a=$(kc -n ai-manager get job "planb-$RUN" -o jsonpath='{.status.active}' 2>/dev/null)
  [[ -z $a || $a == 0 ]] || return 1
  kc -n ai-manager get configmap planb-status -o jsonpath='{.data.summary\.json}' | grep -q '"final": true'
}

status() {
  ./experiments/planb.sh status "$RUN"
  echo "  teardown job: $(kc -n ai-manager get job "planb-teardown-$RUN" -o jsonpath='succeeded={.status.succeeded} failed={.status.failed}' 2>/dev/null || echo 'not started')"
  if finished; then echo "FINISHED: the driver has ended and saved its final results"
  else echo "NOT FINISHED: the schedule ends at $(field planned_end_utc) (+ teardown ~5 min); come back later"; return 1; fi
}

collect() {
  mkdir -p "$D"
  aws s3 cp "s3://$BUCKET/experiments/planb/$RUN/" "$D/" --recursive --only-show-errors && echo "S3 -> $D: $(ls "$D" | tr '\n' ' ')"
  local t0 t1; t0=$(date -u -d "$(field trace_start_utc) - 10 minutes" +%FT%TZ); t1=$(date -u -d "$(field planned_end_utc) + 15 minutes" +%FT%TZ)
  [[ -s $D/planb_metrics.csv ]] || $PY -m core.metrics export --start "$t0" --end "$t1" --out "$D/planb_metrics.csv"
  [[ -s $D/asg_activities.json ]] || aws autoscaling describe-scaling-activities --auto-scaling-group-name capstone-workers \
      --region ap-south-1 --max-items 40 --output json > "$D/asg_activities.json"
  for q in "actions:select id, ts, action, params, requested_by, mode, status, verified, message, s3_key from actions where ts >= '$t0' order by id" \
           "loop_passes:select id, ts, policy, mode, pass_ms, decide_ms, summary from loop_passes where ts >= '$t0' order by id"; do
    local name=${q%%:*} sql=${q#*:}
    [[ -s $D/db_$name.csv ]] || kc -n ai-manager exec ai-manager-postgres-0 -- sh -c \
      "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"\\copy ($sql) to stdout with csv header\"" > "$D/db_$name.csv"
    echo "db_$name.csv: $(($(wc -l < "$D/db_$name.csv") - 1)) rows"
  done
}

faultlog() {
  $PY - "$D" "$R/fault_log.csv" "$RUN" <<'EOF'
import csv, json, sys
d, log, run = sys.argv[1:]
evs = [json.loads(l) for l in open(f"{d}/planb_events.jsonl")]
have = {(r["fault"], r["start_utc"]) for r in csv.DictReader(open(log))}
rows = []
for e in evs:
    if e["event"] != "fault_start":
        continue
    sid = e["segment"]
    get = lambda name: next((x for x in evs if x["event"] == name and x.get("segment") == sid), {})
    start = e["time"][:19] + "Z"
    if (e["fault"], start) in have:
        continue
    rows.append([e["fault"], start, get("fault_restore").get("time", "")[:19] + "Z", get("fault_end").get("time", "")[:19] + "Z",
                 f"planb_{run}/planb_samples.csv",
                 f"plan b {run} segment {sid}: load {e['load_rps']} req/s, repeat {e['repeat']}, web 4 pods on the server, "
                 f"agent loop RECOMMEND only; end_utc = restore started, reset_utc = healthy again "
                 f"({'healthy' if get('fault_end').get('healthy') else 'NOT healthy'})"])
with open(log, "a", newline="") as f:
    csv.writer(f).writerows(rows)
print(f"fault_log.csv: {len(rows)} rows appended ({len(have)} were there)")
EOF
}

report() { $PY -m experiments.planb report "$D"; }

teardown() {
  if [[ $(asg | awk '{print $1}') == 0 ]] && ! kc get nodes -l capstone/loadgen=true --no-headers 2>/dev/null | grep -q .; then
    echo "already torn down (ASG 0, no load-generator label): nothing to do"; return 0; fi
  kc -n loadgen scale deploy/locust --replicas=0; kc -n loadgen scale deploy/replica-cycler --replicas=0
  kc -n demo set image deploy/web web=shrinivas02/web:v1.1; kc -n demo scale deploy/web --replicas=3
  ./experiments/night3.sh undo
  local ids; ids=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
      --query 'AutoScalingGroups[0].Instances[].InstanceId' --output text)
  for i in $ids; do $PY -m core.actions scale_nodes delta=-1 instance_id="$i" --teardown | grep -E '"status"|"message"'; done
  echo "asg desired/instances: $(asg)"
}

verify() {
  echo "asg desired/instances: $(asg)   (expect 0 0)"
  echo "nodes: $(kc get nodes --no-headers | awk '{print $1, $2}' | tr '\n' ' ')  (expect only the server)"
  echo "web: $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas}/{.spec.replicas}')  (expect shrinivas02/web:v1.1 3/3)"
  echo "locust/cycler: $(kc -n loadgen get deploy locust replica-cycler -o jsonpath='{.items[*].spec.replicas}')  (expect 0 0)"
  echo "in-cluster loop: $(kc -n ai-manager get deploy ai-manager-loop -o jsonpath='{.spec.template.spec.containers[0].args}')  (expect recommend, no --allow-autonomous)"
  echo "pending actions (laptop): $($PY -m core.actions pending | tr -d '\n')  (expect [])"
  [[ -s $D/planb_quality.json ]] && echo "quality ok: $(python3 -c "import json; print(json.load(open('$D/planb_quality.json'))['ok'])")"
}

case "${1:-}" in
  precheck) precheck ;;
  status) status ;;
  collect) collect ;;
  faultlog) faultlog ;;
  report) report ;;
  teardown) teardown ;;
  verify) verify ;;
  all) precheck && status && collect && faultlog && report; teardown; verify ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
