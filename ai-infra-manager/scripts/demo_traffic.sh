#!/usr/bin/env bash
# Gentle, steady TEST traffic so the dashboard's Live view shows real measured traffic (demo).
#
#   ./scripts/demo_traffic.sh start [RPS] [HOURS]   default 30 req/s, auto-stop after 4 h (max 13); RPS is capped at 60
#   ./scripts/demo_traffic.sh status
#   ./scripts/demo_traffic.sh stop
#
# Uses our existing load tool (Locust, locustio/locust:2.47.0, in the cluster like every run) with
# experiments/demo_traffic_locustfile.py: only /work, /io, /payload (the normal mix), NEVER /login (no brute-force
# pattern) and never /leak or any fault endpoint. Offered rate = RPS users x 1 request/s, max 60 req/s, well under
# the ~158 req/s that 3 app copies handle within the 300 ms target (capacity.csv).
#
# What it creates (namespace loadgen, already there): ConfigMap demo-traffic-locustfile + Deployment demo-traffic
# (1 pod, CPU limit 400m). `stop` deletes both. In the pod, STOP_AT drops to 0 users after HOURS even if nobody
# runs `stop`. Locally: a log follower (kubectl logs -f) whose PID is in $PIDFILE, log in $LOG.
# It never touches the loop, the experiments' Locust (deployment loadgen/locust), the app, AWS or the policy.
set -euo pipefail
cd "$(dirname "$0")/.."
NS=loadgen
NAME=demo-traffic
PIDFILE=${PIDFILE:-/tmp/demo_traffic.pid}
LOG=${LOG:-/tmp/demo_traffic.log}
MAX_RPS=60
kc() { kubectl --request-timeout=30s "$@"; }

running_pid() { [[ -f $PIDFILE ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null && cat "$PIDFILE"; }

start() {
  local rps=${1:-30} hours=${2:-4}
  [[ $rps =~ ^[0-9]+$ ]] && (( rps >= 1 && rps <= MAX_RPS )) || { echo "RPS must be 1..$MAX_RPS (got '$rps')" >&2; exit 2; }
  [[ $hours =~ ^[0-9]+$ ]] && (( hours >= 1 && hours <= 13 )) || { echo "HOURS must be 1..13 (got '$hours')" >&2; exit 2; }
  if kc -n $NS get deploy $NAME >/dev/null 2>&1; then
    echo "already running (deployment $NS/$NAME); use: $0 status | stop"; exit 0
  fi
  if [[ "$(kc -n $NS get deploy locust -o jsonpath='{.spec.replicas}' 2>/dev/null || echo 0)" != "0" ]]; then
    echo "the experiments' Locust (deployment $NS/locust) is running: not adding demo traffic on top" >&2; exit 3
  fi
  local stop_at=$(( $(date +%s) + hours * 3600 ))
  echo "starting test traffic: $rps req/s (Locust, /work /io /payload only) -> web.demo, auto-stop $(date -u -d @$stop_at +%H:%M) UTC"
  kc -n $NS create configmap $NAME-locustfile --from-file=locustfile.py=experiments/demo_traffic_locustfile.py \
     --dry-run=client -o yaml | kc apply -f - >/dev/null
  kc apply -f - >/dev/null <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: $NAME
  namespace: $NS
  labels: {app: $NAME, project: capstone}
  annotations: {capstone/demo-traffic-rps: "$rps", capstone/demo-traffic-stop-at: "$stop_at"}
spec:
  replicas: 1
  selector: {matchLabels: {app: $NAME}}
  template:
    metadata: {labels: {app: $NAME}}
    spec:
      # prefer the tainted load-generator worker when one exists, so test traffic never takes app CPU there
      tolerations: [{key: capstone/loadgen, operator: Equal, value: "true", effect: NoSchedule}]
      affinity:
        nodeAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              preference: {matchExpressions: [{key: capstone/loadgen, operator: In, values: ["true"]}]}
      containers:
        - name: locust
          image: locustio/locust:2.47.0
          args: ["-f", "/mnt/locust/locustfile.py", "--headless", "--only-summary", "--loglevel", "WARNING",
                 "--host", "http://web.demo.svc.cluster.local"]
          env:
            - {name: DEMO_RPS, value: "$rps"}
            - {name: STOP_AT, value: "$stop_at"}
          resources:
            requests: {cpu: 100m, memory: 128Mi}
            limits: {cpu: 400m, memory: 384Mi}
          securityContext: {allowPrivilegeEscalation: false}
          volumeMounts: [{name: locustfile, mountPath: /mnt/locust}]
      volumes: [{name: locustfile, configMap: {name: $NAME-locustfile}}]
EOF
  kc -n $NS rollout status deploy/$NAME --timeout=180s
  setsid nohup kubectl -n $NS logs -f deploy/$NAME >>"$LOG" 2>&1 < /dev/null &
  echo $! >"$PIDFILE"
  echo "running: pod $(kc -n $NS get pods -l app=$NAME -o jsonpath='{.items[0].metadata.name} on {.items[0].spec.nodeName}')"
  echo "log follower pid $(cat "$PIDFILE") -> $LOG (one line per minute: requests sent / failures)"
  echo "the dashboard shows measured traffic within ~1 minute (Prometheus rate over 1 min); stop with: $0 stop"
}

status() {
  if kc -n $NS get deploy $NAME >/dev/null 2>&1; then
    local rps stop_at ready
    rps=$(kc -n $NS get deploy $NAME -o jsonpath='{.metadata.annotations.capstone/demo-traffic-rps}')
    stop_at=$(kc -n $NS get deploy $NAME -o jsonpath='{.metadata.annotations.capstone/demo-traffic-stop-at}')
    ready=$(kc -n $NS get deploy $NAME -o jsonpath='{.status.readyReplicas}')
    echo "test traffic: RUNNING, $rps req/s offered, pod ready ${ready:-0}/1, auto-stop $(date -u -d @"$stop_at" +%H:%M) UTC"
    kc -n $NS logs deploy/$NAME --tail=2 2>/dev/null | sed 's/^/  last: /' || true
  else
    echo "test traffic: not running"
  fi
  local pid; pid=$(running_pid || true)
  [[ -n $pid ]] && echo "log follower: pid $pid ($LOG)" || echo "log follower: not running"
}

stop() {
  local pid; pid=$(running_pid || true)
  if [[ -n $pid ]]; then kill "$pid" && echo "stopped log follower (pid $pid)"; fi
  rm -f "$PIDFILE"
  if kc -n $NS get deploy $NAME >/dev/null 2>&1; then
    kc -n $NS delete deploy $NAME --wait=true >/dev/null && echo "deleted deployment $NS/$NAME (traffic stops now)"
  else
    echo "deployment $NS/$NAME: not running"
  fi
  kc -n $NS delete configmap $NAME-locustfile --ignore-not-found >/dev/null && echo "deleted configmap $NS/$NAME-locustfile"
}

case "${1:-}" in
  start) shift; start "$@" ;;
  stop) stop ;;
  status) status ;;
  *) echo "usage: $0 start [RPS<=$MAX_RPS] [HOURS] | status | stop" >&2; exit 2 ;;
esac
