#!/usr/bin/env bash
# Pilot launcher (docs/pilot_protocol.md). From WSL in ai-infra-manager/. The run is in-cluster (Job pilot-<run>).
#   ./experiments/pilot.sh setup                 night3.sh setup (ASG -> 2: tainted load generator + web worker)
#   ./experiments/pilot.sh start <run> [--test]  pilot code + trace, driver Job (first TRACE_START = now + 10 min)
#     env (final protocol): METHODS=b,c0,c1,c1b SKIP_W=b TAIL_S=1200 TRACE_FILE=experiments/traces/validation_trace.json
#     final runs: METHODS=$(./experiments/pilot.sh final-methods) SKIP_W=a,b TAIL_S=1200 TRACE_FILE=.../final_trace.json
#     FAULTS=1 FAULT_END_UTC=<ISO time> also runs the fault comparison after the last run; METHODS=none: faults only
#     TEARDOWN=1 also tears down after a --test run (default: only after a full run)
#   ./experiments/pilot.sh faults <run> [--test] the fault phase alone, its own Job (no scaling runs; also the backup if
#     the final's fault phase fails); FAULT_SLOTS=fault/cond,... FAULT_OBSERVE_S=<s>; ends with teardown (ASG 0)
#   ./experiments/pilot.sh final-methods         METHODS of the 9 final runs (frozen choice in final_selection.json)
#   ./experiments/pilot.sh status [<run>]
#   ./experiments/pilot.sh safe-stop <run>       delete the Job (SIGTERM -> the driver's cleanup + safe state)
# Finish: docs/pilot_finish.md (experiments/pilot_finish.sh). Final runs: docs/final_run_checklist.md.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-shrinivas02/ai-manager:c369348}   # frozen 2026-11-26 (docs/final_protocol.md section 14)
R=experiments/results
PY=.venv/bin/python
kc() { kubectl --request-timeout=30s "$@"; }
asg() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
          --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text; }
# total seconds of the run entries (pure; tests/test_final_dryrun.py checks it against pilot.schedule)
runs_total() {   # runs_total <methods> <skip_w> <W> <D> <T>
  local total=0 m w
  for m in ${1//,/ }; do w=$3; [[ ",$2," == *",${m%@*},"* ]] && w=0; total=$(( total + w + $4 + $5 + 300 )); done
  echo $total
}
case "${1:-}" in
  setup)
    ./experiments/night3.sh setup
    kc -n ai-manager rollout restart deploy/ai-manager-loop >/dev/null
    kc -n ai-manager rollout status deploy/ai-manager-loop --timeout=300s >/dev/null
    echo "loop on $(kc -n ai-manager get pod -l app=ai-manager-loop -o jsonpath='{.items[0].spec.nodeName}'), asg $(asg)" ;;
  runs-total) runs_total "$2" "$3" "$4" "$5" "$6" ;;
  faults)
    run=${2:?run}; t=(); [[ ${3:-} == --test ]] && t=(--test)
    active=$(kc -n ai-manager get jobs -l app=ai-manager-planb -o jsonpath='{range .items[?(@.status.active)]}{.metadata.name} {end}')
    [[ -z $active ]] || { echo "pilot Job still active: $active (one driver at a time)"; exit 1; }
    c=${FAULT_C:-$($PY -c 'import json; print(json.load(open("experiments/results/final_selection.json"))["choice"])')}
    typ=$(FAULT_SLOTS=${FAULT_SLOTS:-} FAULT_OBSERVE_S=${FAULT_OBSERVE_S:-} $PY experiments/faultcmp.py typical "${t[@]}")
    fe=$(date -u -d @$(( $(date +%s) + typ + 1500 )) +%FT%TZ)
    echo "fault phase alone: Ours = $c, expected $(( typ / 60 )) min, deadline $fe"
    METHODS=none FAULTS=1 FAULT_C=$c FAULT_END_UTC=$fe TEARDOWN=${TEARDOWN:-1} exec "$0" start "$run" "${t[@]}" ;;
  final-methods)
    choice=$($PY -c 'import json; print(json.load(open("experiments/results/final_selection.json"))["choice"])')
    $PY experiments/pilot.py final-methods "$choice" ;;
  start)
    run=${2:?run}; test=0; [[ ${3:-} == --test ]] && test=1
    kc get nodes -l capstone/loadgen=true --no-headers | grep -q ' Ready' || { echo "no load-generator worker: run setup"; exit 1; }
    # final protocol (opt-in): METHODS (default a,b,c; none = faults only), SKIP_W, TAIL_S, TRACE_FILE, FAULTS
    METHODS=${METHODS:-a,b,c}; [[ $METHODS == none ]] && METHODS=""
    SKIP_W=${SKIP_W:-}; TAIL_S=${TAIL_S:-0}; TRACE_FILE=${TRACE_FILE:-experiments/traces/pilot_trace.json}
    FAULTS=${FAULTS:-0}; FAULT_END=0
    if (( test == 1 )); then W=240; D=480; T=$(( TAIL_S < 120 ? TAIL_S : 120 )); else W=3600; D=3600; T=$TAIL_S; fi
    total=$(runs_total "$METHODS" "$SKIP_W" $W $D $T)
    now=$(date +%s); ts=$(( now + 600 )); end=$(( total > 0 ? ts + total - 300 : now )); deadline=$(( total + 600 + 2700 ))
    if (( FAULTS == 1 )); then
      if [[ -n ${FAULT_END_UTC:-} ]]; then FAULT_END=$(date -u -d "$FAULT_END_UTC" +%s)
      else   # expected phase length (faultcmp.typical_s, same slots/window as the driver) + 20 min
        tf=(); (( test == 1 )) && tf=(--test)
        FAULT_END=$(( end + $(FAULT_SLOTS=${FAULT_SLOTS:-} FAULT_OBSERVE_S=${FAULT_OBSERVE_S:-} $PY experiments/faultcmp.py typical "${tf[@]}") + 1200 ))
      fi
      (( FAULT_END > end + 1200 )) || { echo "FAULT_END_UTC leaves < 20 min after the runs end ($(date -u -d @$end +%FT%TZ))"; exit 1; }
      deadline=$(( FAULT_END - now + 2700 )); end=$FAULT_END
    fi
    [[ -n $METHODS || $FAULTS == 1 ]] || { echo "nothing to run"; exit 1; }
    kc -n loadgen create configmap locustfile --from-file=locustfile.py=experiments/locustfile.py \
      --from-file=trace.json=$TRACE_FILE --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc -n ai-manager create configmap pilot-code --from-file=pilot.py=experiments/pilot.py --from-file=planb.py=experiments/planb.py \
      --from-file=faultcmp.py=experiments/faultcmp.py --from-file=pilot_trace.json=$TRACE_FILE --dry-run=client -o yaml | kc apply -f - >/dev/null
    kc apply -f deploy/manager/ai-manager.yaml >/dev/null; kc apply -f deploy/manager/imds-policy.yaml >/dev/null
    IMAGE=$IMAGE RUN=$run TRACE_START=$ts TEST=$test TEARDOWN=${TEARDOWN:-$(( 1 - test ))} DEADLINE=$deadline \
      METHODS=$METHODS SKIP_W=$SKIP_W TAIL_S=$TAIL_S FAULTS=$FAULTS FAULT_END=$FAULT_END FAULT_C=${FAULT_C:-} \
      FAULT_SLOTS=${FAULT_SLOTS:-} FAULT_OBSERVE_S=${FAULT_OBSERVE_S:-} \
      envsubst '${IMAGE} ${RUN} ${TRACE_START} ${TEST} ${TEARDOWN} ${DEADLINE} ${METHODS} ${SKIP_W} ${TAIL_S} ${FAULTS} ${FAULT_END} ${FAULT_C} ${FAULT_SLOTS} ${FAULT_OBSERVE_S}' \
      < deploy/pilot/pilot-job.yaml | kc apply -f - >/dev/null
    echo "methods ${METHODS:-none} (no warm-up: ${SKIP_W:-none}), tail $T s, trace $TRACE_FILE, faults $FAULTS"
    [[ -f $R/pilot_runs.csv ]] || echo "run,test,first_trace_start_utc,planned_end_utc,deadline_s,image" > $R/pilot_runs.csv
    echo "$run,$test,$(date -u -d @$ts +%FT%TZ),$(date -u -d @$end +%FT%TZ),$deadline,$IMAGE" >> $R/pilot_runs.csv
    echo "pilot $run: first trace start $(date -u -d @$ts +%H:%M:%SZ), planned end $(date -u -d @$end +%H:%M:%SZ) ($(TZ=Asia/Kolkata date -d @$end '+%H:%M IST %a %d %b')), then teardown" ;;
  status)
    run=${2:-$(tail -n 1 $R/pilot_runs.csv | cut -d, -f1)}
    kc -n ai-manager get job "pilot-$run" -o jsonpath='job: active={.status.active} succeeded={.status.succeeded} failed={.status.failed}{"\n"}' 2>/dev/null || echo "job not found"
    kc -n ai-manager logs "job/pilot-$run" --tail=300 2>/dev/null | grep -E '"event": "(phase|phase_end|start_state|tt_on|hpa_on|loop_location|threshold_scale|action|fault_slot_start|fault_recovered|fault_not_recovered|fault_slot_skipped|fault_slot_error|fault_contaminated|driver_end|safe_state_end)"' | tail -n 6 | cut -c1-200
    echo "web $(kc -n demo get deploy web -o jsonpath='{.status.availableReplicas}/{.spec.replicas}'), asg $(asg), loop $(kc -n demo get configmap ai-manager-control -o jsonpath='{.data.loop_location}')" ;;
  safe-stop)
    kc -n ai-manager delete job "pilot-${2:?run}" --wait=false; echo "Job deleted: the driver cleans up (TT policy, HPA, loop off) and runs its safe state" ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
