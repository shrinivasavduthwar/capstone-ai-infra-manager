#!/usr/bin/env bash
# Plan (b) launcher (run from WSL in ai-infra-manager/). The run itself is in-cluster (Job planb-<run>).
#   ./experiments/planb.sh setup                 night3.sh setup (ASG 0 -> 2: tainted load generator + web worker; the
#                                                driver removes the web worker at its start), loop moved next to Locust
#   ./experiments/planb.sh start <run> [--test]  Locust plan + driver Job (TRACE_START = now + 5 min)
#   ./experiments/planb.sh status [<run>]        Job, planb-status summary, last events, Locust, ASG
#   ./experiments/planb.sh safe-stop <run>       delete the Job (SIGTERM -> the driver's safe state) + direct fallback
# Finish (collect, report, teardown): experiments/planb_finish.sh (docs/plan_b_finish.md).
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-shrinivas02/ai-manager:1356f35}
R=experiments/results
kc() { kubectl --request-timeout=30s "$@"; }
asg() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
          --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text; }

guard_recommend() {
  kc -n ai-manager get deploy ai-manager-loop -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q '"recommend"' \
    || { echo "the in-cluster loop is not in recommend mode: stop"; exit 1; }
  ! kc -n ai-manager get deploy ai-manager-loop -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q allow-autonomous \
    || { echo "the in-cluster loop has --allow-autonomous: stop"; exit 1; }
}

case "${1:-}" in
  setup)
    guard_recommend
    ./experiments/night3.sh setup
    kc -n ai-manager rollout restart deploy/ai-manager-loop              # preferred affinity: next to Locust
    kc -n ai-manager rollout status deploy/ai-manager-loop --timeout=300s
    echo "loop pod on: $(kc -n ai-manager get pod -l app=ai-manager-loop -o jsonpath='{.items[0].spec.nodeName}')"
    echo "asg desired/instances: $(asg)" ;;
  start)
    run=${2:?run name}; test=0; [[ ${3:-} == --test ]] && test=1
    guard_recommend
    kc get nodes -l capstone/loadgen=true --no-headers | grep -q ' Ready' || { echo "no Ready load-generator worker: run setup"; exit 1; }
    flag=(); [[ $test == 1 ]] && flag=(--test)
    .venv/bin/python -m experiments.planb plan "${flag[@]}" --json /tmp/planb_plan.json > /tmp/planb_plan.summary
    secs=$(python3 -c 'import json; print(json.load(open("/tmp/planb_plan.json"))["seconds"])')
    ts=$(( $(date +%s) + 300 )); stop_at=$(( ts + secs + 600 )); deadline=$(( secs + 300 + 2700 ))
    kc -n loadgen create configmap locustfile --from-file=locustfile.py=experiments/locustfile.py \
      --from-file=trace.json=/tmp/planb_plan.json --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc -n loadgen set env deploy/locust LOAD_SHAPE=trace WAIT_MODE=throughput TRACE_FILE=/mnt/locust/trace.json \
      TRACE_START="$ts" SPAWN_RATE=50 RECONNECT_EVERY=20 STOP_AT="$stop_at" >/dev/null
    kc -n loadgen rollout restart deploy/locust >/dev/null; kc -n loadgen scale deploy/locust --replicas=1 >/dev/null
    kc -n ai-manager create configmap planb-code --from-file=planb.py=experiments/planb.py --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc apply -f deploy/manager/ai-manager.yaml >/dev/null                # NetworkPolicy admits the driver
    IMAGE=$IMAGE RUN=$run TRACE_START=$ts TEST=$test TEARDOWN=$(( 1 - test )) DEADLINE=$deadline envsubst '${IMAGE} ${RUN} ${TRACE_START} ${TEST} ${TEARDOWN} ${DEADLINE}' \
      < deploy/planb/planb-job.yaml | kc apply -f -
    [[ -f $R/planb_runs.csv ]] || echo "run,test,trace_start_utc,planned_end_utc,stop_at_utc,deadline_s,image,plan_sha256,plan_summary" > $R/planb_runs.csv
    echo "$run,$test,$(date -u -d @$ts +%FT%TZ),$(date -u -d @$(( ts + secs )) +%FT%TZ),$(date -u -d @$stop_at +%FT%TZ),$deadline,$IMAGE,$(sha256sum /tmp/planb_plan.json | cut -c1-16),\"$(cat /tmp/planb_plan.summary | tr '"' "'")\"" >> $R/planb_runs.csv
    echo "run $run: schedule starts $(date -u -d @$ts +%H:%M:%SZ), ends $(date -u -d @$(( ts + secs )) +%H:%M:%SZ) ($(TZ=Asia/Kolkata date -d @$(( ts + secs )) '+%H:%M IST %d %b')), Locust STOP_AT $(date -u -d @$stop_at +%H:%M:%SZ)" ;;
  status)
    run=${2:-$(tail -n 1 $R/planb_runs.csv | cut -d, -f1)}
    echo "run $run"
    kc -n ai-manager get job "planb-$run" -o jsonpath='  job: active={.status.active} succeeded={.status.succeeded} failed={.status.failed}{"\n"}' 2>/dev/null || echo "  job: not found"
    echo "  status: $(kc -n ai-manager get configmap planb-status -o jsonpath='{.data.summary\.json}' 2>/dev/null)"
    kc -n ai-manager logs "job/planb-$run" --tail=200 2>/dev/null | grep -vE '"event": "saved"' | tail -n 4 | cut -c1-220 | sed 's/^/  /' || true
    echo "  locust replicas: $(kc -n loadgen get deploy locust -o jsonpath='{.spec.replicas}'), web: $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas}/{.spec.replicas}'), asg: $(asg)" ;;
  safe-stop)
    run=${2:?run name}
    kc -n ai-manager delete job "planb-$run" --wait=false || true
    echo "Job deleted: the driver gets SIGTERM and runs its safe state (up to 5 min). Direct fallback now:"
    kc -n loadgen scale deploy/locust --replicas=0; kc -n loadgen scale deploy/replica-cycler --replicas=0
    kc -n demo set image deploy/web web=shrinivas02/web:v1.1; kc -n demo scale deploy/web --replicas=3 ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
