#!/usr/bin/env bash
# One fault test with the detection watcher running. Agents only observe and propose.
#   ./scripts/fault_test.sh <fault> <observe_seconds> [--no-reset]
# Steps: watcher on -> 30 s normal -> faults.sh <fault> -> observe -> end time ->
#        faults.sh reset -> 180 s recovery -> watcher off -> append fault_log.csv
set -uo pipefail
cd "$(dirname "$0")/.."
FAULT=${1:?fault}; OBSERVE=${2:?seconds}; RESET=true; [[ "${3:-}" == "--no-reset" ]] && RESET=false
FAULTS=../target-app/faults.sh
LOG=experiments/results/fault_log.csv
[[ -f $LOG ]] || echo "fault,start_utc,end_utc,reset_utc,notes" > $LOG
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

./scripts/watch.sh stop >/dev/null 2>&1
rm -f "experiments/results/watch_${FAULT}.jsonl"
./scripts/watch.sh start "$FAULT"
echo "$(now) baseline 30 s"; sleep 30

out=$($FAULTS "$FAULT" 2>&1); echo "$out" | tail -n 15
start=$(echo "$out" | sed -n "s/^FAULT $FAULT START \(.*\)$/\1/p")
[[ -n "$start" ]] || { echo "could not read START from faults.sh"; ./scripts/watch.sh stop; exit 1; }
echo "$(now) fault started at $start; observing ${OBSERVE} s"; sleep "$OBSERVE"
end=$(now); echo "$end fault window ends"
kubectl -n demo get pods -l app=web -o wide --no-headers | awk '{print "  ", $1, $2, $3, "restarts="$4, $7}'

reset_at=""
if $RESET; then
  reset_at=$(now); echo "$reset_at reset"; $FAULTS reset 2>&1 | tail -n 5
fi
echo "$(now) watching recovery 180 s"; sleep 180
./scripts/watch.sh stop
echo "$FAULT,$start,$end,$reset_at," >> $LOG
echo "--- watcher events"; grep -E 'NEW|RESOLVED' /tmp/capstone-watch.log
