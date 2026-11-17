#!/usr/bin/env bash
# Day 4 live tests: helpers to run the agent loop in AUTONOMOUS mode against one scenario at a time.
#   ./experiments/day4_live.sh loop <label> <minutes>    start the loop detached (JSONL + log in results/)
#   ./experiments/day4_live.sh loop-stop                  stop the running loop
#   ./experiments/day4_live.sh locust <shape> <base> <peak> <minutes>   (re)start Locust with a shape
#   ./experiments/day4_live.sh locust-stop
#   ./experiments/day4_live.sh event <label> <text>       append a UTC event line to results/day4_events.csv
#   ./experiments/day4_live.sh status
# The loop's start line has its PID; the PID file is /tmp/day4_loop.pid.
cd "$(dirname "$0")/.."
R=experiments/results
PIDFILE=/tmp/day4_loop.pid
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
event() { echo "$(now),$1,$2" >> "$R/day4_events.csv"; echo "$(now) $1: $2"; }

case "${1:-}" in
  loop)
    label=${2:?label}; minutes=${3:?minutes}
    if [[ -f $PIDFILE ]] && kill -0 "$(cat $PIDFILE)" 2>/dev/null; then echo "loop already running (pid $(cat $PIDFILE))"; exit 1; fi
    ./scripts/prom-forward.sh --start >/dev/null
    setsid nohup .venv/bin/python -m agents.loop --mode autonomous --allow-autonomous --interval 30 \
      --minutes "$minutes" --out "$R/day4_${label}.jsonl" > "$R/day4_${label}.log" 2>&1 < /dev/null &
    echo $! > $PIDFILE
    event "$label" "loop autonomous started pid $! for $minutes min" ;;
  loop-stop)
    [[ -f $PIDFILE ]] && kill "$(cat $PIDFILE)" 2>/dev/null && event loop "stopped pid $(cat $PIDFILE)"
    rm -f $PIDFILE ;;
  locust)
    shape=${2:?shape}; base=${3:?base}; peak=${4:?peak}; minutes=${5:?minutes}
    kubectl -n loadgen set env deploy/locust LOAD_SHAPE="$shape" BASE_USERS="$base" PEAK_USERS="$peak" \
      SHAPE_MINUTES="$minutes" SPAWN_RATE=5 >/dev/null
    kubectl -n loadgen scale deploy/locust --replicas=1 >/dev/null
    event locust "$shape $base->$peak users for $minutes min" ;;
  locust-stop)
    kubectl -n loadgen scale deploy/locust --replicas=0 >/dev/null; event locust "stopped" ;;
  event) event "${2:?label}" "${3:?text}" ;;
  status)
    [[ -f $PIDFILE ]] && kill -0 "$(cat $PIDFILE)" 2>/dev/null && echo "loop running (pid $(cat $PIDFILE))" || echo "loop not running"
    kubectl -n demo get deploy web --no-headers
    kubectl -n demo get pods -l app=web -o wide --no-headers | awk '{print "  ", $1, $2, $3, $4, $7}'
    kubectl get nodes --no-headers | awk '{print "  node", $1, $2}'
    aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
      --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text | awk '{print "  asg desired", $1, "instances", $2}'
    kubectl -n loadgen get pods -o wide --no-headers | awk '{print "  ", $1, $3, $7}' ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac
