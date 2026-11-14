#!/usr/bin/env bash
# Forward Prometheus to http://localhost:9090 and restart the forward if it drops.
#   ./scripts/prom-forward.sh          run in the foreground (Ctrl+C to stop)
#   ./scripts/prom-forward.sh --check  exit 0 if Prometheus answers on localhost:9090
PORT=${PROM_PORT:-9090}
SVC=svc/mon-kube-prometheus-stack-prometheus

if [[ "${1:-}" == "--check" ]]; then
  curl -sf -m 3 "http://localhost:$PORT/-/ready" >/dev/null && echo "Prometheus OK on :$PORT" && exit 0
  echo "Prometheus not reachable on :$PORT" >&2; exit 1
fi

while true; do
  echo "$(date -u +%H:%M:%SZ) port-forward $SVC -> localhost:$PORT"
  kubectl -n monitoring port-forward "$SVC" "$PORT:9090" >/dev/null
  echo "$(date -u +%H:%M:%SZ) port-forward ended, restarting in 3 s" >&2
  sleep 3
done
