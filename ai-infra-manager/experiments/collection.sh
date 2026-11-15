#!/usr/bin/env bash
# Control the in-cluster data collection (Locust + replica cycler).
#   ./collection.sh start    create ConfigMaps from locustfile.py/cycler.py, apply loadgen.yaml
#   ./collection.sh pause    stop the cycler changing replicas (Locust keeps running)
#   ./collection.sh resume   let the cycler change replicas again
#   ./collection.sh halt     scale Locust and the cycler to 0 (keeps the objects; `start` resumes)
#   ./collection.sh stop     delete the loadgen namespace (Locust + cycler)
#   ./collection.sh status   pods, current replicas, recent cycler/Locust events
# Every start/pause/resume/stop is appended to results/collection_log.csv (UTC), so
# paused windows can be excluded from training data.
set -euo pipefail
cd "$(dirname "$0")"
LOG=results/collection_log.csv
mkdir -p results
[[ -f $LOG ]] || echo "time_utc,event,note" > "$LOG"
record() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ),$1,${2:-}" | tee -a "$LOG"; }

case "${1:-}" in
  start)
    kubectl apply -f loadgen.yaml
    kubectl -n loadgen create configmap locustfile --from-file=locustfile.py --dry-run=client -o yaml | kubectl apply -f -
    kubectl -n loadgen create configmap cycler --from-file=cycler.py --dry-run=client -o yaml | kubectl apply -f -
    kubectl -n loadgen rollout restart deploy/locust deploy/replica-cycler   # pick up file changes
    kubectl -n loadgen rollout status deploy/locust --timeout=180s
    kubectl -n loadgen rollout status deploy/replica-cycler --timeout=180s
    record start "mixed_night seed=42 base=5 peak=60 replicas=2-6"
    ;;
  pause)
    kubectl -n loadgen patch configmap cycler-control --type merge -p '{"data":{"paused":"true"}}' >/dev/null
    record pause "${2:-}"
    ;;
  resume)
    kubectl -n loadgen patch configmap cycler-control --type merge -p '{"data":{"paused":"false"}}' >/dev/null
    record resume "${2:-}"
    ;;
  halt)            # end a run but keep everything: scale Locust and the cycler to 0
    kubectl -n loadgen scale deploy/locust deploy/replica-cycler --replicas=0
    kubectl -n loadgen wait --for=delete pod --all --timeout=120s >/dev/null 2>&1 || true
    record halt "${2:-}"
    ;;
  stop)
    kubectl delete namespace loadgen --ignore-not-found
    kubectl -n demo delete rolebinding replica-cycler-web-scaler --ignore-not-found
    kubectl -n demo delete role web-scaler --ignore-not-found
    record stop "${2:-}"
    ;;
  status)
    kubectl -n loadgen get pods -o wide
    echo "paused=$(kubectl -n loadgen get configmap cycler-control -o jsonpath='{.data.paused}')"
    kubectl -n demo get deploy web -o jsonpath='web replicas: spec={.spec.replicas} available={.status.availableReplicas}{"\n"}'
    echo "--- cycler events"; kubectl -n loadgen logs deploy/replica-cycler --tail=200 | grep -v '"paused"' | tail -n 5
    echo "--- locust segments"; kubectl -n loadgen logs deploy/locust --tail=500 | grep '"segment"' | tail -n 5
    ;;
  *) sed -n '2,9p' "$0"; exit 1 ;;
esac
