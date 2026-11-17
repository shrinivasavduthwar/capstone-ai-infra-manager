#!/usr/bin/env bash
# Forward Prometheus to http://localhost:9090 and restart the forward if it drops.
#   ./scripts/prom-forward.sh --start   start ONE detached forward loop (no-op if one runs)
#   ./scripts/prom-forward.sh --stop    stop every forward loop and its kubectl
#   ./scripts/prom-forward.sh --status  show the loop(s), the kubectl and the port owner
#   ./scripts/prom-forward.sh --check   exit 0 if Prometheus answers on localhost:9090
#   ./scripts/prom-forward.sh           run the loop in the foreground (Ctrl+C to stop)
# The loop restarts kubectl 3 s after it exits, so `pkill kubectl` alone does NOT stop it:
# use --stop. Log: /tmp/prom-forward.log, PID file: /tmp/prom-forward.pid.
PORT=${PROM_PORT:-9090}
SVC=svc/mon-kube-prometheus-stack-prometheus
PIDFILE=/tmp/prom-forward.pid
LOG=/tmp/prom-forward.log
cd "$(dirname "$0")/.."

loops() { pgrep -f 'scripts/prom-forward.sh( --loop)?$' | grep -vx "$$"; }
forwards() { pgrep -f "port-forward $SVC $PORT:9090"; }

case "${1:-}" in
  --check)
    curl -sf -m 3 "http://localhost:$PORT/-/ready" >/dev/null && echo "Prometheus OK on :$PORT" && exit 0
    echo "Prometheus not reachable on :$PORT" >&2; exit 1 ;;
  --status)
    echo "loops:   $(loops | tr '\n' ' ')"
    echo "kubectl: $(forwards | tr '\n' ' ')"
    ss -ltnp 2>/dev/null | grep ":$PORT " || echo "nothing listens on :$PORT"
    exit 0 ;;
  --stop)
    p=$(loops); [[ -n "$p" ]] && kill $p      # loops first, so nothing restarts kubectl
    sleep 1
    k=$(forwards); [[ -n "$k" ]] && kill $k
    rm -f "$PIDFILE"
    echo "stopped loops: ${p:-none}; kubectl: ${k:-none}" | tr '\n' ' '; echo
    exit 0 ;;
  --start)
    if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
      echo "already running (pid $(cat "$PIDFILE"))"
    else
      [[ -n "$(loops)" ]] && { echo "untracked forward loop(s) running: $(loops | tr '\n' ' ') - run --stop first" >&2; exit 1; }
      setsid nohup "$0" --loop >"$LOG" 2>&1 < /dev/null &
      echo $! > "$PIDFILE"; echo "started (pid $!)"
    fi
    for _ in $(seq 10); do "$0" --check >/dev/null 2>&1 && break; sleep 1; done
    exec "$0" --check ;;
  ""|--loop) ;;
  *) echo "usage: $0 [--start|--stop|--status|--check]" >&2; exit 2 ;;
esac

while true; do
  echo "$(date -u +%H:%M:%SZ) port-forward $SVC -> localhost:$PORT"
  kubectl -n monitoring port-forward "$SVC" "$PORT:9090" >/dev/null
  echo "$(date -u +%H:%M:%SZ) port-forward ended, restarting in 3 s" >&2
  sleep 3
done
