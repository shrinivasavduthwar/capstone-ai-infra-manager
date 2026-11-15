#!/usr/bin/env bash
# Start/stop the detection watcher in the background (survives the shell).
#   ./scripts/watch.sh start <label>   -> experiments/results/watch_<label>.jsonl
#   ./scripts/watch.sh stop
#   ./scripts/watch.sh tail            last NEW / RESOLVED events
cd "$(dirname "$0")/.."
PID=/tmp/capstone-watch.pid
case "${1:-}" in
  start)
    [[ -f $PID ]] && kill -0 "$(cat $PID)" 2>/dev/null && { echo "already running (pid $(cat $PID))"; exit 1; }
    ./scripts/prom-forward.sh --check >/dev/null 2>&1 || { nohup ./scripts/prom-forward.sh >/tmp/prom-forward.log 2>&1 & sleep 5; }
    out="experiments/results/watch_${2:?label}.jsonl"
    # setsid: own session, so it is not killed when this WSL shell exits
    setsid nohup .venv/bin/python -m agents.watch --out "$out" --interval 15 > /tmp/capstone-watch.log 2>&1 < /dev/null &
    sleep 1; pgrep -f "agents.watch --out $out" | head -1 > $PID
    echo "watcher pid $(cat $PID) -> $out" ;;
  stop)
    pkill -f "agents.watch --out" && echo "watcher stopped" || echo "no watcher running"; rm -f $PID ;;
  tail)
    tail -n "${2:-20}" /tmp/capstone-watch.log ;;
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac
