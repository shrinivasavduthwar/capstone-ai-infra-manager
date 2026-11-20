#!/usr/bin/env bash
# Day 7 fixes: LIVE RE-TEST of faults b, c, f (+ the forecast trust gate). PREPARED, NOT RUN: needs the user's
# go-ahead (it changes AWS: ASG 0 -> 2 -> 0). Run from WSL in ai-infra-manager/.
#   ./experiments/day7_retest.sh plan                 print every change and the timeline (no changes)
#   ./experiments/day7_retest.sh run [--faults-only]  DETACHED driver (setsid), see the timeline below
#   ./experiments/day7_retest.sh status
#   ./experiments/day7_retest.sh teardown <reason>    loop off, Locust/cycler 0, web v1.1 x3, pins undone,
#                                                     workers removed via core.actions --teardown -> ASG 0
# Timeline (full run, ~1 h 50 min):
#   0:00  night3.sh setup (ASG 0 -> 2: load-generator worker + web worker), web 8 spread, Locust trace day 0
#         of day7_trace.json (Night 4 day 8, as in the Day 7 warm-up); agent loop in RECOMMEND mode (changes
#         nothing; records the known-good image and builds the forecaster's one-day history)
#   1:00  Locust -> steady 60 req/s (off the daily pattern). Loop still RECOMMEND for 12 min: the trust gate
#         must mark the forecast untrusted and no proactive scale-up may be recommended (fix 4)
#   1:12  loop AUTONOMOUS (hybrid_p1). b broken-deploy (expect rollback TO the known-good v1.1), c memory-leak
#         (expect rollback), f brute-force (expect block_ip within ~2 passes). No timeout-reset in between: a
#         fault not recovered in 8 min is only logged (and the next fault still runs)
#   1:45  teardown -> web v1.1 x3, Locust/cycler 0, workers removed (audited), ASG 0; collect + report
# --faults-only (~55 min): no trace day; 10 min of steady load in RECOMMEND (known-good recorded), then the
#   faults. The forecaster has < 1 day of history there (reactive only), so fix 4 is checked offline only.
# Watchdog every 30 s: cluster / Postgres / Prometheus / loop alive; 3 failures in a row -> teardown.
cd "$(dirname "$0")/.."
R=experiments/results
STATE=$R/day7r_state.txt
EVENTS=$R/day7r_events.csv
DRIVER_PID=/tmp/day7r_driver.pid
LOOP_PID=/tmp/day7r_loop.pid
PY=.venv/bin/python
DAY_S=3600
WEB_IMAGE=shrinivas02/web:v1.1
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
event() { echo "$(now),$1,\"$2\"" >> "$EVENTS"; echo "$(now) $1: $2"; }
kc() { kubectl --request-timeout=20s "$@"; }
[[ -f $STATE ]] && source "$STATE"

check_once() {
  kc get --raw /readyz >/dev/null 2>&1 || { echo "cluster API unreachable"; return 1; }
  $PY -c "from sqlalchemy import text; from core.db import get_session
with get_session() as s: s.execute(text('select 1'))" >/dev/null 2>&1 || { echo "Postgres unreachable"; return 1; }
  curl -s -m 10 localhost:9090/-/ready >/dev/null || { echo "Prometheus (port-forward) unreachable"; return 1; }
}
loop_start() {   # loop_start <mode> <minutes>
  ./scripts/prom-forward.sh --start >/dev/null
  local extra=(); [[ $1 == autonomous ]] && extra=(--allow-autonomous)
  FORECAST_DAY_ORIGIN_EPOCH=$TRACE_START FORECAST_DAY_SECONDS=$DAY_S setsid nohup $PY -m agents.loop \
    --mode "$1" "${extra[@]}" --policy hybrid_p1 --interval 30 --minutes "$2" \
    --out "$R/day7r_loop.jsonl" >> "$R/day7r_loop.log" 2>&1 < /dev/null &
  echo $! > $LOOP_PID
  event loop "$1 hybrid_p1 started pid $! for $2 min (forecast origin $TRACE_START)"
}
loop_stop() {
  if [[ -f $LOOP_PID ]] && kill -0 "$(cat $LOOP_PID)" 2>/dev/null; then
    kill "$(cat $LOOP_PID)"; event loop "stopped pid $(cat $LOOP_PID)"
    for _ in $(seq 1 60); do kill -0 "$(cat $LOOP_PID)" 2>/dev/null || break; sleep 2; done
  fi
  rm -f $LOOP_PID
}
teardown() {
  event teardown "begin: $1"
  loop_stop
  for _ in $(seq 1 20); do kc get --raw /readyz >/dev/null 2>&1 && break; event teardown "cluster unreachable, retry in 30 s"; sleep 30; done
  kc -n loadgen scale deploy/locust --replicas=0
  kc -n loadgen scale deploy/replica-cycler --replicas=0
  kc -n loadgen set env deploy/locust STOP_AT- >/dev/null
  kc -n demo set image deploy/web web=$WEB_IMAGE
  kc -n demo scale deploy/web --replicas=3
  ./experiments/night3.sh undo
  kc -n demo rollout status deploy/web --timeout=240s
  asg_ids=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
    --query 'AutoScalingGroups[0].Instances[].InstanceId' --output text)
  for w in $(kc get nodes -l capstone/role=worker -o jsonpath='{.items[*].metadata.name}'); do
    if grep -qw "$w" <<< "$asg_ids"; then out=$($PY -m core.actions scale_nodes delta=-1 instance_id="$w" --teardown)
    else out=$($PY -m core.actions replace_node instance_id="$w"); fi
    event teardown "$w: $(jq -c '{status, action_id, message}' <<< "$out" | tr '"' "'")"
  done
  desired=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
    --query 'AutoScalingGroups[0].DesiredCapacity' --output text)
  event teardown "end: ASG desired $desired, web $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas}/{.spec.replicas}')"
}
abort() { event driver "ABORT: $1"; teardown "abort: $1"; echo SAFE_STOPPED > /tmp/day7r_result; exit 1; }
watch_for() {   # watch_for <seconds>
  local end=$(( $(date +%s) + $1 )) fails=0 why
  while (( $(date +%s) < end )); do
    if why=$(check_once); then fails=0; else
      fails=$((fails + 1)); event watchdog "check failed ($fails/3): $why"; (( fails >= 3 )) && abort "watchdog: $why"
    fi
    kill -0 "$(cat $LOOP_PID 2>/dev/null)" 2>/dev/null || abort "agent loop exited"
    sleep 30
  done
}
web_ok() {
  local s img av sp up
  s=$(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas} {.spec.replicas} {.status.updatedReplicas}' 2>/dev/null) || return 1
  read -r img av sp up <<< "$s"
  [[ $img == "$WEB_IMAGE" && ${av:-0} == "$sp" && ${up:-0} == "$sp" ]]
}
since_ok() {   # since_ok <epoch> <action>: a successful agent action of that kind since epoch
  $PY -c "
import sys; from datetime import datetime, timezone; from core.db import Action, get_session
t = datetime.fromtimestamp($1, timezone.utc)
with get_session() as s:
    sys.exit(0 if s.query(Action).filter(Action.ts >= t, Action.action == '$2', Action.status == 'success').count() else 1)"
}
known_good_has() {
  $PY -c "
import sys; from core.db import get_session, known_good_images
with get_session() as s: sys.exit(0 if '$1' in known_good_images(s) else 1)"
}
wait_for() {   # wait_for <label> <timeout s> <command...>; never resets anything
  local label=$1 t=$2 t0; t0=$(date +%s); shift 2
  while (( $(date +%s) - t0 < t )); do
    "$@" && { event fault "$label: yes after $(( $(date +%s) - t0 )) s"; return 0; }
    check_once >/dev/null || event watchdog "check failed during $label"
    sleep 5
  done
  event fault "$label: NOT within $t s"; return 1
}
fault() {
  event fault "$1 start"
  (cd ../target-app && ./faults.sh "$1") >> "$R/day7r_faults_cmd.log" 2>&1
  event fault "$1 command finished (exit $?)"
}
steady() {   # Locust steady N req/s with a fail-safe STOP_AT
  kc -n loadgen set env deploy/locust LOAD_SHAPE=steady BASE_USERS="$1" PEAK_USERS="$1" WAIT_MODE=throughput \
    SPAWN_RATE=10 RECONNECT_EVERY=20 STOP_AT=$(( $(date +%s) + 5400 )) >/dev/null
  kc -n loadgen scale deploy/locust --replicas=1 >/dev/null
  event locust "steady $1 users (~$1 req/s), STOP_AT +90 min"
}

driver() {
  set -o pipefail
  event driver "start pid $$ (${1:-full})"
  why=$(check_once) || { event driver "pre-check failed: $why"; exit 1; }
  curl -s -m 5 -o /dev/null -w '%{http_code}' "http://$(cd ../target-app && bash -c 'source ./lib.sh; state_get EIP'):30080/health" \
    | grep -q 200 || { event driver "pre-check failed: the app is not reachable from this laptop (faults need it)"; exit 1; }
  ./experiments/night3.sh setup || abort "night3.sh setup failed"
  event setup "night3.sh setup done (ASG 2)"
  kc -n loadgen create configmap locustfile --from-file=locustfile.py=experiments/locustfile.py \
    --from-file=trace.json=experiments/traces/day7_trace.json --dry-run=client -o yaml | kc apply -f - >/dev/null
  kc -n demo scale deploy/web --replicas=8
  kc -n demo rollout status deploy/web --timeout=300s || abort "web 8 not Ready"
  TRACE_START=$(( $(date +%s) + 90 ))
  printf 'TRACE_START=%s\n' "$TRACE_START" > "$STATE"
  if [[ ${1:-} == --faults-only ]]; then
    steady 60
    loop_start recommend 15
    watch_for 600
    known_good_has "$WEB_IMAGE" || abort "v1.1 not recorded as known-good after 10 min (rollback would have no target)"
    event phase "known-good recorded; no trace day (fix 4 not checked live)"
  else
    kc -n loadgen set env deploy/locust LOAD_SHAPE=trace WAIT_MODE=throughput TRACE_FILE=/mnt/locust/trace.json \
      TRACE_START="$TRACE_START" SPAWN_RATE=20 RECONNECT_EVERY=20 STOP_AT=$(( TRACE_START + DAY_S + 600 )) >/dev/null
    kc -n loadgen scale deploy/locust --replicas=1 >/dev/null
    event phase "trace day 0 from $(date -u -d @"$TRACE_START" +%H:%M:%SZ), web 8 fixed, loop RECOMMEND"
    loop_start recommend 75
    watch_for $(( TRACE_START + DAY_S - $(date +%s) ))
    known_good_has "$WEB_IMAGE" || abort "v1.1 not recorded as known-good during the trace day"
    steady 60
    event phase "steady 60 req/s off the daily pattern: trust gate check (loop still RECOMMEND)"
    watch_for 720
    $PY -c "
import json
rows = [json.loads(l) for l in open('$R/day7r_loop.jsonl')][-22:]
fc = [((r.get('monitoring') or {}).get('forecast') or {}) for r in rows]
untrusted = sum(1 for f in fc if f.get('usable') and f.get('trusted') is False)
proactive = sum(1 for r in rows if (r.get('scaling') or {}).get('proactive'))
print(f'trust gate (last 22 passes): {untrusted} untrusted, {proactive} proactive recommendations')" \
      | while read -r line; do event phase "$line"; done
  fi
  loop_stop
  loop_start autonomous 45
  watch_for 90
  t=$(date +%s); fault broken-deploy
  wait_for "b broken-deploy: back on v1.1, all available" 480 web_ok
  since_ok "$t" rollback && event fault "b: agent rollback executed" || event fault "b: NO agent rollback"
  watch_for 150
  t=$(date +%s); fault memory-leak
  wait_for "c memory-leak: back on v1.1, all available" 480 web_ok
  since_ok "$t" rollback && event fault "c: agent rollback executed" || event fault "c: NO agent rollback"
  watch_for 150
  t=$(date +%s); fault brute-force
  wait_for "f brute-force: block_ip executed" 300 since_ok "$t" block_ip
  watch_for 120
  loop_stop
  teardown "planned end of the re-test"
  echo FINISHED > /tmp/day7r_result
}

case "${1:-}" in
  plan)
    sed -n '2,21p' "$0"
    cat <<'EOF'

# AWS changes (and nothing else on AWS):
  aws autoscaling set-desired-capacity --auto-scaling-group-name capstone-workers --desired-capacity 2 --region ap-south-1
      (night3.sh setup: one load-generator worker + one web worker, c7i-flex.large, ap-south-1a)
  agent, AUTONOMOUS phase only: scale_nodes -1 of the web worker (cost / PPO) and, only if demand needs it,
      scale_nodes +1 (guardrail: at most 2 workers incl. the load generator, so no 3rd instance can start)
  teardown: core.actions scale_nodes delta=-1 instance_id=<each worker> --teardown  -> ASG desired 0
# Kubernetes changes: web 8 spread (night3.sh setup), Locust trace/steady (loadgen ns), faults.sh broken-deploy /
  memory-leak (image changes), agent rollbacks, block_ip ConfigMap entry (198.51.100.77, TTL 30 min),
  teardown: web v1.1 x3, Locust/cycler 0, night3.sh undo
# No new Docker image (the brute-force fix needs no app change; v1.2 was not built)
EOF
    ;;
  run)
    if [[ -f $DRIVER_PID ]] && kill -0 "$(cat $DRIVER_PID)" 2>/dev/null; then echo "driver already running"; exit 1; fi
    rm -f /tmp/day7r_result
    setsid nohup "$0" _driver "${2:-}" >> "$R/day7r_driver.log" 2>&1 < /dev/null &
    echo $! > $DRIVER_PID; echo "driver pid $!" ;;
  _driver) driver "${2:-}" ;;
  teardown) teardown "${2:-manual}" ;;
  status)
    for p in $DRIVER_PID $LOOP_PID; do
      [[ -f $p ]] && kill -0 "$(cat $p)" 2>/dev/null && echo "$(basename $p .pid) running ($(cat $p))" || echo "$(basename $p .pid) not running"; done
    [[ -f /tmp/day7r_result ]] && echo "result: $(cat /tmp/day7r_result)"
    kc -n demo get deploy web --no-headers
    kc get nodes --no-headers | awk '{print "  node", $1, $2}'
    aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
      --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text | awk '{print "  asg desired", $1, "instances", $2}'
    tail -n 8 "$EVENTS" 2>/dev/null ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
