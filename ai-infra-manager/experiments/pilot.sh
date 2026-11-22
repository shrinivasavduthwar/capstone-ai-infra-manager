#!/usr/bin/env bash
# Pilot launcher (docs/pilot_protocol.md). From WSL in ai-infra-manager/. The run is in-cluster (Job pilot-<run>).
#   ./experiments/pilot.sh setup                 night3.sh setup (ASG -> 2: tainted load generator + web worker)
#   ./experiments/pilot.sh start <run> [--test]  pilot code + trace, driver Job (first TRACE_START = now + 10 min)
#   ./experiments/pilot.sh status [<run>]
#   ./experiments/pilot.sh safe-stop <run>       delete the Job (SIGTERM -> the driver's cleanup + safe state)
# Finish: docs/pilot_finish.md (experiments/pilot_finish.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-shrinivas02/ai-manager:1356f35}
R=experiments/results
kc() { kubectl --request-timeout=30s "$@"; }
asg() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
          --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text; }
case "${1:-}" in
  setup)
    ./experiments/night3.sh setup
    kc -n ai-manager rollout restart deploy/ai-manager-loop >/dev/null
    kc -n ai-manager rollout status deploy/ai-manager-loop --timeout=300s >/dev/null
    echo "loop on $(kc -n ai-manager get pod -l app=ai-manager-loop -o jsonpath='{.items[0].spec.nodeName}'), asg $(asg)" ;;
  start)
    run=${2:?run}; test=0; [[ ${3:-} == --test ]] && test=1
    kc get nodes -l capstone/loadgen=true --no-headers | grep -q ' Ready' || { echo "no load-generator worker: run setup"; exit 1; }
    per=$(( test == 1 ? 180 + 360 + 300 : 7200 + 300 )); n=3
    ts=$(( $(date +%s) + 600 )); end=$(( ts + n * per - 300 )); deadline=$(( n * per + 600 + 2700 ))
    kc -n loadgen create configmap locustfile --from-file=locustfile.py=experiments/locustfile.py \
      --from-file=trace.json=experiments/traces/pilot_trace.json --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc -n ai-manager create configmap pilot-code --from-file=pilot.py=experiments/pilot.py --from-file=planb.py=experiments/planb.py \
      --from-file=pilot_trace.json=experiments/traces/pilot_trace.json --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc apply -f deploy/manager/ai-manager.yaml >/dev/null; kc apply -f deploy/manager/imds-policy.yaml >/dev/null
    IMAGE=$IMAGE RUN=$run TRACE_START=$ts TEST=$test TEARDOWN=$(( 1 - test )) DEADLINE=$deadline \
      envsubst '${IMAGE} ${RUN} ${TRACE_START} ${TEST} ${TEARDOWN} ${DEADLINE}' < deploy/pilot/pilot-job.yaml | kc apply -f - >/dev/null
    [[ -f $R/pilot_runs.csv ]] || echo "run,test,first_trace_start_utc,planned_end_utc,deadline_s,image" > $R/pilot_runs.csv
    echo "$run,$test,$(date -u -d @$ts +%FT%TZ),$(date -u -d @$end +%FT%TZ),$deadline,$IMAGE" >> $R/pilot_runs.csv
    echo "pilot $run: first trace start $(date -u -d @$ts +%H:%M:%SZ), planned end $(date -u -d @$end +%H:%M:%SZ) ($(TZ=Asia/Kolkata date -d @$end '+%H:%M IST %a %d %b')), then teardown" ;;
  status)
    run=${2:-$(tail -n 1 $R/pilot_runs.csv | cut -d, -f1)}
    kc -n ai-manager get job "pilot-$run" -o jsonpath='job: active={.status.active} succeeded={.status.succeeded} failed={.status.failed}{"\n"}' 2>/dev/null || echo "job not found"
    kc -n ai-manager logs "job/pilot-$run" --tail=300 2>/dev/null | grep -E '"event": "(phase|phase_end|tt_on|hpa_on|loop_location|threshold_scale|action|driver_end|safe_state_end)"' | tail -n 6 | cut -c1-200
    echo "web $(kc -n demo get deploy web -o jsonpath='{.status.availableReplicas}/{.spec.replicas}'), asg $(asg), loop $(kc -n demo get configmap ai-manager-control -o jsonpath='{.data.loop_location}')" ;;
  safe-stop)
    kc -n ai-manager delete job "pilot-${2:?run}" --wait=false; echo "Job deleted: the driver cleans up (TT policy, HPA, loop off) and runs its safe state" ;;
  *) sed -n '2,7p' "$0"; exit 2 ;;
esac
