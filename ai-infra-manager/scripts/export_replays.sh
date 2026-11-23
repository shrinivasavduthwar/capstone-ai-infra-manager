#!/usr/bin/env bash
# Export the demo replay files (read-only): port-forward the cluster Postgres, take DATABASE_URL from the
# Kubernetes Secret into an environment variable (never printed), point it at the forward, run the exporter.
#   ./scripts/export_replays.sh all | <run> ...
# Needs Prometheus on localhost:9090 (scripts/prom-forward.sh --start).
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=15432
kubectl -n ai-manager port-forward svc/ai-manager-postgres ${PORT}:5432 >/tmp/export_pg_forward.log 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT
sleep 3
URL=$(kubectl -n ai-manager get secret manager-secrets -o jsonpath='{.data.DATABASE_URL}' | base64 -d)
# host:port of the in-cluster service -> the local forward (the value itself is never echoed)
REPLAY_DATABASE_URL=$(printf '%s' "$URL" | sed -E "s#@[^/]+/#@127.0.0.1:${PORT}/#")
export REPLAY_DATABASE_URL PROMETHEUS_URL=${PROMETHEUS_URL:-http://localhost:9090}
.venv/bin/python scripts/export_replay.py "${@:-all}"
