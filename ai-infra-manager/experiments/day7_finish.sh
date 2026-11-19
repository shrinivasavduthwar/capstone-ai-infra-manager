#!/usr/bin/env bash
# Day 7 step 3, after the 3 measured days. Run from WSL in ai-infra-manager/:
#   ./experiments/day7_finish.sh          DETACHED: waits for the day7 driver to end, then
#     1. day7_live.sh collect (Locust log FIRST: changing Locust's env restarts its pod and loses the log)
#     2. fault regression with the agent AUTONOMOUS (hybrid_p1) at a low steady load (Locust 60 req/s):
#        b broken-deploy -> expect rollback, c memory-leak -> expect rollback, f brute-force -> expect block_ip
#        (target-app/faults.sh, foreground; a fault not recovered in time -> faults.sh reset, logged)
#     3. teardown = day7_live.sh safe-stop steps (loop off, Locust/cycler 0, web v1.1 x3, pins undone,
#        workers removed via core.actions --teardown, ASG 0), labelled "teardown"
#     4. day7_export + day7_report
#   Watchdog as in the driver: 3 failed checks in a row (cluster / Postgres / Prometheus) -> teardown.
#   Events: results/day7_events.csv, log: results/day7_driver.log, result: /tmp/day7_result = FINISHED.
cd "$(dirname "$0")/.."
R=experiments/results
EVENTS=$R/day7_events.csv
PY=.venv/bin/python
LIVE=./experiments/day7_live.sh
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
event() { echo "$(now),$1,\"$2\"" >> "$EVENTS"; echo "$(now) $1: $2"; }
kc() { kubectl --request-timeout=20s "$@"; }
source $R/day7_state.env

check_once() {
  kc get --raw /readyz >/dev/null 2>&1 || { echo "cluster API unreachable"; return 1; }
  $PY -c "from sqlalchemy import text; from core.db import get_session
with get_session() as s: s.execute(text('select 1'))" >/dev/null 2>&1 || { echo "Postgres unreachable"; return 1; }
  curl -s -m 10 localhost:9090/-/ready >/dev/null || { echo "Prometheus (port-forward) unreachable"; return 1; }
}
teardown() { SS_LABEL=teardown $LIVE safe-stop "$1"; }
abort() { event finish "ABORT: $1"; $LIVE loop-stop; teardown "abort: $1"; echo SAFE_STOPPED > /tmp/day7_result; exit 1; }
watch_for() {   # watch_for <seconds>: checks every 30 s, 3 failures in a row or a dead loop -> abort
  local end=$(( $(date +%s) + $1 )) fails=0 why
  while (( $(date +%s) < end )); do
    if why=$(check_once); then fails=0; else
      fails=$((fails + 1)); event watchdog "check failed ($fails/3): $why"; (( fails >= 3 )) && abort "watchdog: $why"
    fi
    kill -0 "$(cat /tmp/day7_loop.pid 2>/dev/null)" 2>/dev/null || abort "agent loop exited during the faults"
    sleep 30
  done
}
web_ok() {   # image v1.1 and every replica updated + available
  local s img av sp up
  s=$(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas} {.spec.replicas} {.status.updatedReplicas}' 2>/dev/null) || return 1
  read -r img av sp up <<< "$s"
  [[ $img == shrinivas02/web:v1.1 && ${av:-0} == "$sp" && ${up:-0} == "$sp" ]]
}
block_ip_since() {   # a successful block_ip action since epoch $1
  $PY -c "
import sys; from datetime import datetime, timezone; from core.db import Action, get_session
t = datetime.fromtimestamp($1, timezone.utc)
with get_session() as s:
    sys.exit(0 if s.query(Action).filter(Action.ts >= t, Action.action == 'block_ip', Action.status == 'success').count() else 1)"
}
wait_for() {   # wait_for <label> <timeout s> <command...>: polls every 5 s
  local label=$1 t=$2 t0; t0=$(date +%s); shift 2
  while (( $(date +%s) - t0 < t )); do
    "$@" && { event fault "$label: yes after $(( $(date +%s) - t0 )) s"; return 0; }
    sleep 5
  done
  event fault "$label: NOT within $t s"; return 1
}
fault() {   # foreground (a background job inside wsl bash -c dies with the shell)
  event fault "$1 start"
  (cd ../target-app && ./faults.sh "$1") >> "$R/day7_faults_cmd.log" 2>&1
  event fault "$1 command finished (exit $?)"
}
reset_web() { event fault "faults.sh reset"; (cd ../target-app && ./faults.sh reset) >> "$R/day7_faults_cmd.log" 2>&1; }

main() {
  event finish "start pid $$, waiting for the driver"
  while [[ -f /tmp/day7_driver.pid ]] && kill -0 "$(cat /tmp/day7_driver.pid)" 2>/dev/null; do sleep 20; done
  result=$(cat /tmp/day7_result 2>/dev/null || echo none)
  $LIVE collect; event finish "collected (driver result $result)"
  [[ $result == DONE ]] || { event finish "no fault regression: the measured run did not end normally"; exit 1; }
  why=$(check_once) || abort "pre-check: $why"
  kc -n loadgen set env deploy/locust LOAD_SHAPE=steady BASE_USERS=60 PEAK_USERS=60 WAIT_MODE=throughput \
    SPAWN_RATE=10 RECONNECT_EVERY=20 STOP_AT=$(( $(date +%s) + 5400 )) >/dev/null
  event faults "Locust steady 60 users (~60 req/s), fail-safe STOP_AT +90 min"
  $LIVE loop-start 75 day7_faults
  watch_for 180
  fault broken-deploy; wait_for "b broken-deploy: back on v1.1, all available" 360 web_ok || reset_web
  watch_for 150
  fault memory-leak;   wait_for "c memory-leak: back on v1.1, all available" 420 web_ok || reset_web
  watch_for 150
  t_f=$(date +%s)
  fault brute-force;   wait_for "f brute-force: block_ip executed" 300 block_ip_since "$t_f"
  watch_for 120
  $LIVE loop-stop
  teardown "planned end of test"
  $PY -m experiments.day7_export "$TRACE_START"
  if $PY -m experiments.day7_report; then event finish "report written"; else event finish "report FAILED"; fi
  echo FINISHED > /tmp/day7_result
}

case "${1:-}" in
  _main) main ;;
  "") setsid nohup "$0" _main >> "$R/day7_driver.log" 2>&1 < /dev/null & echo "finish pid $!" ;;
  *) sed -n '2,13p' "$0"; exit 2 ;;
esac
