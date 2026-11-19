#!/usr/bin/env bash
# Day 7 step 3: live autonomous test (laptop-driven). Run from WSL in ai-infra-manager/.
#   ./experiments/day7_live.sh plan       print every change (no changes)
#   ./experiments/day7_live.sh setup      night3.sh setup: ASG -> 2 (load generator + web worker), Locust pinned
#                                         to the tainted worker, web spread per node, cycler 0
#   ./experiments/day7_live.sh run        DETACHED driver (setsid): warm-up day (web 8 fixed), at the day
#                                         boundary web -> 3 and the web worker removed via core/actions.py,
#                                         then the agent loop AUTONOMOUS (hybrid_p1) for the 3 measured days,
#                                         with a watchdog: 3 failed checks in a row -> safe-stop
#   ./experiments/day7_live.sh status          (after the run: ./experiments/day7_finish.sh)
#   ./experiments/day7_live.sh event <label> <text>
#   ./experiments/day7_live.sh safe-stop <reason>   loop off, Locust/cycler 0, web v1.1 x3, pins undone,
#                                         workers removed via core.actions --teardown -> ASG 0
#   ./experiments/day7_live.sh collect    Locust log, Prometheus export, DB rows, ASG activities -> results/
# Trace: experiments/traces/day7_trace.json (Night 4 days 8-11, never a reserved day).
cd "$(dirname "$0")/.."
R=experiments/results
STATE=$R/day7_state.env
EVENTS=$R/day7_events.csv
DRIVER_PID=/tmp/day7_driver.pid
LOOP_PID=/tmp/day7_loop.pid
PY=.venv/bin/python
DAY_S=3600
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
event() { echo "$(now),$1,\"$2\"" >> "$EVENTS"; echo "$(now) $1: $2"; }
kc() { kubectl --request-timeout=20s "$@"; }
[[ -f $STATE ]] && source "$STATE"

check_once() {   # cluster, Postgres, Prometheus; prints the first problem
  kc get --raw /readyz >/dev/null 2>&1 || { echo "cluster API unreachable"; return 1; }
  $PY -c "from sqlalchemy import text; from core.db import get_session
with get_session() as s: s.execute(text('select 1'))" >/dev/null 2>&1 || { echo "Postgres unreachable"; return 1; }
  curl -s -m 10 localhost:9090/-/ready >/dev/null || { echo "Prometheus (port-forward) unreachable"; return 1; }
  return 0
}

loop_start() {   # loop_start <minutes> [out name, default day7_live]
  local out=${2:-day7_live}
  ./scripts/prom-forward.sh --start >/dev/null
  FORECAST_DAY_ORIGIN_EPOCH=$TRACE_START FORECAST_DAY_SECONDS=$DAY_S setsid nohup $PY -m agents.loop \
    --mode autonomous --allow-autonomous --policy hybrid_p1 --interval 30 --minutes "$1" \
    --out "$R/$out.jsonl" >> "$R/$out.log" 2>&1 < /dev/null &
  echo $! > $LOOP_PID
  event loop "autonomous hybrid_p1 started pid $! for $1 min (forecast origin $TRACE_START)"
}
loop_stop() {
  if [[ -f $LOOP_PID ]] && kill -0 "$(cat $LOOP_PID)" 2>/dev/null; then
    kill "$(cat $LOOP_PID)"; event loop "stopped pid $(cat $LOOP_PID)"
    for _ in $(seq 1 60); do kill -0 "$(cat $LOOP_PID)" 2>/dev/null || break; sleep 2; done
  fi
  rm -f $LOOP_PID
}

safe_stop() {   # SS_LABEL=teardown for the planned end-of-test teardown (same steps)
  local L=${SS_LABEL:-safe_stop}
  event "$L" "begin: $1"
  loop_stop
  for _ in $(seq 1 20); do kc get --raw /readyz >/dev/null 2>&1 && break; event safe_stop "cluster unreachable, retry in 30 s"; sleep 30; done
  kc -n loadgen scale deploy/locust --replicas=0
  kc -n loadgen scale deploy/replica-cycler --replicas=0
  kc -n loadgen set env deploy/locust STOP_AT- >/dev/null
  kc -n demo set image deploy/web web=shrinivas02/web:v1.1
  kc -n demo scale deploy/web --replicas=3
  ./experiments/night3.sh undo
  kc -n demo rollout status deploy/web --timeout=240s
  asg_ids=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
    --query 'AutoScalingGroups[0].Instances[].InstanceId' --output text)
  for w in $(kc get nodes -l capstone/role=worker -o jsonpath='{.items[*].metadata.name}'); do
    if grep -qw "$w" <<< "$asg_ids"; then
      out=$($PY -m core.actions scale_nodes delta=-1 instance_id="$w" --teardown)
    else
      out=$($PY -m core.actions replace_node instance_id="$w")
    fi
    event "$L" "$w: $(jq -c '{status, action_id, message}' <<< "$out" | tr '"' "'")"
  done
  desired=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
    --query 'AutoScalingGroups[0].DesiredCapacity' --output text)
  event "$L" "end: ASG desired $desired, web $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas}/{.spec.replicas}')"
}

watch_until() {   # watch_until <epoch> [loop]: checks every 60 s; 3 failures in a row -> safe-stop
  local fails=0 why
  while (( $(date +%s) < $1 )); do
    if why=$(check_once); then fails=0; else
      fails=$((fails + 1)); event watchdog "check failed ($fails/3): $why"
      (( fails >= 3 )) && { safe_stop "watchdog: $why"; echo "SAFE_STOPPED" > /tmp/day7_result; exit 1; }
    fi
    if [[ ${2:-} == loop ]] && ! kill -0 "$(cat $LOOP_PID 2>/dev/null)" 2>/dev/null; then
      tail -n 20 "$R/day7_live.log" | sed 's/^/    /'
      safe_stop "agent loop exited before the end"; echo "SAFE_STOPPED" > /tmp/day7_result; exit 1
    fi
    sleep 60
  done
}

driver() {
  set -o pipefail
  event driver "start pid $$"
  why=$(check_once) || { event driver "pre-check failed: $why"; exit 1; }
  kc -n loadgen create configmap locustfile --from-file=locustfile.py=experiments/locustfile.py \
    --from-file=trace.json=experiments/traces/day7_trace.json --dry-run=client -o yaml | kc apply -f - >/dev/null
  kc -n demo scale deploy/web --replicas=8
  kc -n demo rollout status deploy/web --timeout=300s || { safe_stop "web 8 not Ready"; exit 1; }
  TRACE_START=$(( $(date +%s) + 90 )); STOP_AT=$(( TRACE_START + 4 * DAY_S + 600 ))
  printf 'TRACE_START=%s\nSTOP_AT=%s\nLOADGEN=%s\nWEBW=%s\n' "$TRACE_START" "$STOP_AT" \
    "$(kc get nodes -l capstone/loadgen=true -o jsonpath='{.items[0].metadata.name}')" \
    "$(kc get nodes -l capstone/role=worker,'!capstone/loadgen' -o jsonpath='{.items[0].metadata.name}')" > "$STATE"
  source "$STATE"
  kc -n loadgen set env deploy/locust LOAD_SHAPE=trace WAIT_MODE=throughput TRACE_FILE=/mnt/locust/trace.json \
    TRACE_START="$TRACE_START" SPAWN_RATE=20 RECONNECT_EVERY=20 STOP_AT="$STOP_AT" >/dev/null
  kc -n loadgen scale deploy/locust --replicas=1
  event warmup "web 8 fixed, Locust trace day7 from $(date -u -d @"$TRACE_START" +%H:%M:%SZ), STOP_AT $(date -u -d @"$STOP_AT" +%H:%M:%SZ), loadgen $LOADGEN, web worker $WEBW"
  kc -n demo get pods -l app=web -o wide --no-headers | awk '{print "    ", $1, $7}'
  watch_until $(( TRACE_START + DAY_S ))
  # day boundary (low demand): web -> 3 pods, then the web worker removed (both audited through core/actions.py)
  out=$($PY -m core.actions scale_pods replicas=3); event boundary "scale_pods 3: $(jq -c '{status, action_id}' <<< "$out" | tr '"' "'")"
  [[ $(jq -r .status <<< "$out") == success ]] || { safe_stop "scale_pods 3 failed"; exit 1; }
  watch_until $(( $(date +%s) + 250 ))                         # node -1 cooldown (240 s since a capacity change)
  out=$($PY -m core.actions scale_nodes delta=-1 instance_id="$WEBW"); event boundary "scale_nodes -1 $WEBW: $(jq -c '{status, action_id, message}' <<< "$out" | tr '"' "'")"
  [[ $(jq -r .status <<< "$out") == success ]] || { safe_stop "web worker removal failed"; exit 1; }
  end=$(( TRACE_START + 4 * DAY_S ))
  loop_start $(( (end - $(date +%s)) / 60 + 1 ))
  event measured "agent autonomous until $(date -u -d @"$end" +%H:%M:%SZ)"
  watch_until "$end" loop
  sleep 90; loop_stop
  event measured "end of the 3 measured days (Locust idles at STOP_AT $(date -u -d @"$STOP_AT" +%H:%M:%SZ))"
  echo "DONE" > /tmp/day7_result
}

case "${1:-}" in
  plan) sed -n '2,15p' "$0" ;;
  setup) ./experiments/night3.sh setup && event setup "night3.sh setup done (ASG 2)" ;;
  run)
    if [[ -f $DRIVER_PID ]] && kill -0 "$(cat $DRIVER_PID)" 2>/dev/null; then echo "driver already running"; exit 1; fi
    rm -f /tmp/day7_result
    setsid nohup "$0" _driver >> "$R/day7_driver.log" 2>&1 < /dev/null &
    echo $! > $DRIVER_PID; echo "driver pid $!" ;;
  _driver) driver ;;
  loop-start) loop_start "${2:?minutes}" "${3:-}" ;;
  loop-stop) loop_stop ;;
  event) event "${2:?label}" "${3:?text}" ;;
  safe-stop) safe_stop "${2:-manual}" ;;
  status)
    for p in $DRIVER_PID $LOOP_PID; do
      [[ -f $p ]] && kill -0 "$(cat $p)" 2>/dev/null && echo "$(basename $p .pid) running ($(cat $p))" || echo "$(basename $p .pid) not running"; done
    [[ -f /tmp/day7_result ]] && echo "result: $(cat /tmp/day7_result)"
    [[ -n ${TRACE_START:-} ]] && echo "trace min $(( ($(date +%s) - TRACE_START) / 60 )) of 240"
    kc -n demo get deploy web --no-headers
    kc get nodes --no-headers | awk '{print "  node", $1, $2}'
    aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
      --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text | awk '{print "  asg desired", $1, "instances", $2}'
    tail -n 5 "$EVENTS" ;;
  collect)
    kc -n loadgen logs deploy/locust > "$R/locust_day7.log" 2>/dev/null && echo "locust log $(wc -l < "$R/locust_day7.log") lines"
    $PY -m core.metrics export --start "$(date -u -d @"$TRACE_START" +%Y-%m-%dT%H:%M:%SZ)" \
      --end "$(date -u -d @$(( TRACE_START + 4 * DAY_S + 300 )) +%Y-%m-%dT%H:%M:%SZ)" --out "$R/day7_metrics.csv"
    aws autoscaling describe-scaling-activities --auto-scaling-group-name capstone-workers --region ap-south-1 \
      --max-items 30 --output json > "$R/day7_asg_activities.json"
    $PY -m experiments.day7_export "$TRACE_START" ;;
  *) sed -n '2,16p' "$0"; exit 2 ;;
esac
