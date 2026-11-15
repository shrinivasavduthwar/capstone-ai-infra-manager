#!/usr/bin/env bash
# stop-node test: record a timeline every 10 s until the failure agent has proposed
# something AND we know whether the ASG replaced the instance by itself (or 10 min pass).
#   ./scripts/stop_node_timeline.sh <worker-instance-id>
cd "$(dirname "$0")/.."
W=${1:?instance id}
OUT=experiments/results/stop_node_timeline.log
WATCH=$(ls -t experiments/results/watch_stop-node*.jsonl | head -1)
echo "worker $W, watcher log $WATCH" | tee $OUT
../target-app/faults.sh stop-node 2>&1 | tee -a $OUT
for i in $(seq 1 60); do
  sleep 10
  ready=$(kubectl get node "$W" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || echo gone)
  asg=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names capstone-workers \
        --query 'AutoScalingGroups[0].Instances[].[InstanceId,LifecycleState,HealthStatus]' --output text | tr '\t\n' ' ,')
  ec2=$(aws ec2 describe-instances --instance-ids "$W" --query 'Reservations[0].Instances[0].State.Name' --output text)
  pods=$(kubectl -n demo get pods -l app=web -o wide --no-headers | awk -v w="$W" '$7==w {print $1":"$3}' | tr '\n' ' ')
  avail=$(kubectl -n demo get deploy web -o jsonpath='{.status.availableReplicas}/{.spec.replicas}')
  last=$(tail -n 1 "$WATCH" | jq -c '{open, prop: .proposal}' 2>/dev/null)
  echo "$(date -u +%H:%M:%SZ) node=$ready ec2=$ec2 asg=[$asg] web_avail=$avail pods_on_worker=[$pods] agents=$last" | tee -a $OUT
  replaced=$(echo "$asg" | grep -o 'i-[0-9a-f]*' | grep -v "$W" | head -1)
  proposed=$(echo "$last" | grep -c replace_node)
  if [[ -n "$replaced" ]]; then echo "ASG LAUNCHED REPLACEMENT $replaced" | tee -a $OUT; break; fi
  if [[ "$proposed" -ge 1 && "$i" -ge 6 ]]; then echo "AGENT PROPOSED replace_node; ASG has not replaced yet" | tee -a $OUT; break; fi
done
