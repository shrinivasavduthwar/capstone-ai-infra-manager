#!/usr/bin/env bash
# Fault c (memory leak) re-run with web at 3-4 pods, agent AUTONOMOUS. Cluster change only, NO AWS change:
# the loop runs with MAX_NODES=0 so core.actions rejects any scale_nodes +1 (guardrail), and the leak calls come
# from this laptop through the NodePort (no load-generator worker needed). Run from WSL in ai-infra-manager/:
#   ./experiments/day7_fault_c.sh run      (foreground, ~15 min)
# Ends with web shrinivas02/web:v1.1 x3 (restored through core.actions if the agent left another count).
cd "$(dirname "$0")/.."
R=experiments/results
EVENTS=$R/day7c_events.csv
PY=.venv/bin/python
LOOP_PID=/tmp/day7c_loop.pid
now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
event() { echo "$(now),$1,\"$2\"" >> "$EVENTS"; echo "$(now) $1: $2"; }
kc() { kubectl --request-timeout=20s "$@"; }
web_ok() {
  local s img av sp up
  s=$(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas} {.spec.replicas} {.status.updatedReplicas}' 2>/dev/null) || return 1
  read -r img av sp up <<< "$s"
  [[ $img == shrinivas02/web:v1.1 && ${av:-0} == "$sp" && ${up:-0} == "$sp" ]]
}
stop_loop() { [[ -f $LOOP_PID ]] && kill "$(cat $LOOP_PID)" 2>/dev/null && event loop "stopped pid $(cat $LOOP_PID)"; rm -f $LOOP_PID; }

[[ ${1:-} == run ]] || { sed -n '2,6p' "$0"; exit 2; }
trap stop_loop EXIT
kc get --raw /readyz >/dev/null || { echo "cluster unreachable"; exit 1; }
[[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 \
      --query 'AutoScalingGroups[0].DesiredCapacity' --output text) == 0 ]] || { echo "ASG is not 0: stop"; exit 1; }
web_ok || { echo "web is not v1.1 / all available: stop"; exit 1; }
$PY -c "
import sys; from core.db import get_session, known_good_images
with get_session() as s: sys.exit(0 if 'shrinivas02/web:v1.1' in known_good_images(s) else 1)" \
  || { echo "v1.1 is not recorded known-good (rollback would have no target): stop"; exit 1; }
./scripts/prom-forward.sh --start >/dev/null
event setup "web $(kc -n demo get deploy web -o jsonpath='{.spec.replicas}') pods on the server, ASG 0, loop autonomous with MAX_NODES=0"
MAX_NODES=0 setsid nohup $PY -m agents.loop --mode autonomous --allow-autonomous --policy hybrid_p1 --interval 30 \
  --minutes 20 --out "$R/day7c_loop.jsonl" >> "$R/day7c_loop.log" 2>&1 < /dev/null &
echo $! > $LOOP_PID
event loop "autonomous started pid $!"
sleep 120
t=$(date +%s)
event fault "memory-leak start"
(cd ../target-app && ./faults.sh memory-leak) >> "$R/day7c_faults_cmd.log" 2>&1
event fault "memory-leak command finished (exit $?)"
for _ in $(seq 1 96); do web_ok && break; sleep 5; done
web_ok && event fault "back on v1.1, all available, $(( $(date +%s) - t )) s after the fault start" \
       || event fault "NOT back on v1.1 within 8 min of the leak calls"
$PY -c "
from datetime import datetime, timezone; from core.db import Action, get_session
t = datetime.fromtimestamp($t, timezone.utc)
with get_session() as s:
    for a in s.query(Action).filter(Action.ts >= t).order_by(Action.id):
        print(a.id, a.ts.strftime('%H:%M:%S'), a.action, a.params, a.requested_by, a.status, (a.message or '')[:120])" \
  | while read -r line; do event action "$line"; done
sleep 90
stop_loop
spec=$(kc -n demo get deploy web -o jsonpath='{.spec.replicas}')
if ! web_ok || [[ $spec != 3 ]]; then
  [[ $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image}') == shrinivas02/web:v1.1 ]] \
    || { (cd ../target-app && ./faults.sh reset) >> "$R/day7c_faults_cmd.log" 2>&1; event end "faults.sh reset (image was not v1.1)"; }
  out=$($PY -m core.actions scale_pods replicas=3); event end "scale_pods 3: $(jq -c '{status, action_id}' <<< "$out" | tr '"' "'")"
  kc -n demo rollout status deploy/web --timeout=180s
fi
event end "web $(kc -n demo get deploy web -o jsonpath='{.spec.template.spec.containers[0].image} {.status.availableReplicas}/{.spec.replicas}'), ASG $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers --region ap-south-1 --query 'AutoScalingGroups[0].DesiredCapacity' --output text)"
