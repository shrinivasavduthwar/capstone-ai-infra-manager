#!/usr/bin/env bash
# Night 3 setup (trace replay without saturation). Run from WSL.
#   ./experiments/night3.sh plan     print every change (no changes)
#   ./experiments/night3.sh setup    ASG -> 2, one worker = load generator (label + NoSchedule taint,
#                                    Locust pinned there), web spread over server + the other worker,
#                                    cycler 0
#   ./experiments/night3.sh undo     remove the spread, Locust pin, taint and label (finish_overload.sh
#                                    calls this before the workers are removed; ASG -> 0 is done there)
# Web pods: 8 fixed during the run (set by the orchestrator), about 4 per node.
set -euo pipefail
cd "$(dirname "$0")"
LOG=results/collection_log.csv
record() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ),$1,${2:-}" | tee -a "$LOG"; }

GEN_PIN='{"spec":{"template":{"spec":{"nodeSelector":{"capstone/loadgen":"true"},"tolerations":[{"key":"capstone/loadgen","operator":"Equal","value":"true","effect":"NoSchedule"}],"containers":[{"name":"locust","resources":{"requests":{"cpu":"500m","memory":"256Mi"},"limits":{"cpu":"1800m","memory":"1Gi"}}}]}}}}'
SPREAD='{"spec":{"template":{"spec":{"topologySpreadConstraints":[{"maxSkew":1,"topologyKey":"kubernetes.io/hostname","whenUnsatisfiable":"ScheduleAnyway","nodeTaintsPolicy":"Honor","labelSelector":{"matchLabels":{"app":"web"}}}]}}}}'
UNSPREAD='[{"op":"remove","path":"/spec/template/spec/topologySpreadConstraints"}]'
UNPIN='[{"op":"remove","path":"/spec/template/spec/nodeSelector"},{"op":"remove","path":"/spec/template/spec/tolerations"}]'
ASG_UP="aws autoscaling set-desired-capacity --auto-scaling-group-name capstone-workers --desired-capacity 2 --region ap-south-1"

case "${1:-}" in
  plan)
    cat <<EOF
# AWS (the only AWS change of the setup)
  $ASG_UP
# Kubernetes (after both workers are Ready; GEN = the first Ready worker)
  kubectl label node GEN capstone/loadgen=true && kubectl taint node GEN capstone/loadgen=true:NoSchedule
  kubectl -n loadgen patch deploy locust --type strategic -p '<nodeSelector capstone/loadgen + toleration + cpu 500m/1800m>'
  kubectl -n demo patch deploy web --type strategic -p '<topologySpread maxSkew 1 per node, taints honoured>'
  kubectl -n loadgen scale deploy/replica-cycler --replicas=0
# The run: RUN=night3test ./experiments/run_incluster.sh start trace --test, then RUN=night3 ... start trace
# Morning: RUN=night3 ./experiments/finish_overload.sh   (undo + workers removed via core/actions.py -> ASG 0)
EOF
    ;;
  setup)
    echo "+ $ASG_UP"; $ASG_UP
    record night3_setup "ASG desired -> 2 (load generator + web worker)"
    echo "waiting for 2 Ready workers"
    for _ in $(seq 1 90); do
      n=$(kubectl get nodes -l capstone/role=worker --no-headers 2>/dev/null | awk '$2=="Ready"' | wc -l)
      [[ $n -ge 2 ]] && break; sleep 5
    done
    workers=($(kubectl get nodes -l capstone/role=worker --no-headers | awk '$2=="Ready"{print $1}' | sort))
    [[ ${#workers[@]} -ge 2 ]] || { echo "only ${#workers[@]} Ready worker(s)"; exit 1; }
    gen=${workers[0]}; web=${workers[1]}
    kubectl label node "$gen" capstone/loadgen=true --overwrite
    kubectl taint node "$gen" capstone/loadgen=true:NoSchedule --overwrite
    kubectl -n loadgen patch deploy locust --type strategic -p "$GEN_PIN"
    kubectl -n demo patch deploy web --type strategic -p "$SPREAD"
    kubectl -n loadgen scale deploy/replica-cycler --replicas=0
    kubectl -n demo rollout status deploy/web --timeout=180s
    kubectl get nodes -L capstone/role,capstone/loadgen
    for i in $(aws ec2 describe-instances --region ap-south-1 --instance-ids "$gen" "$web" \
                 --query 'Reservations[].Instances[].[InstanceId,Placement.AvailabilityZone]' --output text | tr '\t' ':'); do
      echo "  $i"; done
    record night3_setup "load generator $gen (tainted), web worker $web, web spread per node, cycler 0" ;;
  undo)
    kubectl -n demo patch deploy web --type json -p "$UNSPREAD" 2>/dev/null || true
    kubectl -n loadgen patch deploy locust --type json -p "$UNPIN" 2>/dev/null || true
    for n in $(kubectl get nodes -l capstone/loadgen=true -o name); do
      kubectl taint "$n" capstone/loadgen=true:NoSchedule- 2>/dev/null || true
      kubectl label "$n" capstone/loadgen- || true
    done
    record night3_undo "web spread, Locust pin, load-generator taint and label removed" ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac
