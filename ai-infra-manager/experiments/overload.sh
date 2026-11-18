#!/usr/bin/env bash
# High-load run setup: Locust on its own worker, the app only on the k3s server.
#   ./experiments/overload.sh plan        print the commands (no changes)
#   ./experiments/overload.sh isolate     ASG -> 1, wait for the worker, pin web/Locust/cycler
#   ./experiments/overload.sh collect PEAK BASE   start mixed_overload + cycler (2-6, 10-20 min)
#   ./experiments/overload.sh unisolate   remove the temporary nodeSelectors, restore loadgen.yaml
# The ASG goes back to 0 through core/actions.py (scale_nodes -1, drain + terminate + audit).
set -euo pipefail
cd "$(dirname "$0")"
LOG=results/collection_log.csv
record() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ),$1,${2:-}" | tee -a "$LOG"; }

PIN_WEB='{"spec":{"template":{"spec":{"nodeSelector":{"capstone/role":"server"}}}}}'
PIN_WORKER='{"spec":{"template":{"spec":{"nodeSelector":{"capstone/role":"worker"}}}}}'
LOCUST_RES='{"spec":{"template":{"spec":{"containers":[{"name":"locust","resources":{"requests":{"cpu":"500m","memory":"256Mi"},"limits":{"cpu":"1800m","memory":"1Gi"}}}]}}}}'
UNPIN='[{"op":"remove","path":"/spec/template/spec/nodeSelector"}]'

COMMANDS_ISOLATE=(
  "aws autoscaling set-desired-capacity --auto-scaling-group-name capstone-workers --desired-capacity 1"
  "kubectl -n demo patch deploy web --type merge -p '$PIN_WEB'"
  "kubectl -n loadgen create configmap locustfile --from-file=locustfile.py --dry-run=client -o yaml | kubectl apply -f -"
  "kubectl -n loadgen patch deploy locust --type merge -p '$PIN_WORKER'"
  "kubectl -n loadgen patch deploy locust --type strategic -p '$LOCUST_RES'"
  "kubectl -n loadgen patch deploy replica-cycler --type merge -p '$PIN_WORKER'"
)
# Remove a nodeSelector only if there is one: a missing one counts as already removed
# (the json "remove" op fails on a missing path).
unpin() { [[ -n "$(kubectl -n "$1" get deploy "$2" -o jsonpath='{.spec.template.spec.nodeSelector}')" ]] \
            && kubectl -n "$1" patch deploy "$2" --type json -p "$UNPIN" || echo "$1/$2: no nodeSelector (already removed)"; }
COMMANDS_UNISOLATE=(
  "kubectl -n loadgen scale deploy/locust deploy/replica-cycler --replicas=0"
  "unpin demo web"
  "unpin loadgen locust"
  "unpin loadgen replica-cycler"
  "kubectl apply -f loadgen.yaml   # resets Locust env/resources and the cycler settings"
  "kubectl -n loadgen scale deploy/locust deploy/replica-cycler --replicas=0"
  "../../target-app/faults.sh reset   # web v1.1 x3"
)

case "${1:-}" in
  plan)
    echo "# isolate"; printf '  %s\n' "${COMMANDS_ISOLATE[@]}"
    echo "# unisolate"; printf '  %s\n' "${COMMANDS_UNISOLATE[@]}" ;;
  isolate)
    for c in "${COMMANDS_ISOLATE[@]}"; do echo "+ $c"; eval "$c"; done
    echo "waiting for a Ready worker"
    for _ in $(seq 1 60); do
      kubectl get nodes -l capstone/role=worker --no-headers 2>/dev/null | grep -q ' Ready' && break; sleep 5
    done
    kubectl get nodes -L capstone/role
    kubectl -n demo rollout status deploy/web --timeout=180s
    record isolate "web pinned to server; Locust + cycler pinned to worker" ;;
  collect)
    peak=${2:?peak users}; base=${3:?base users}
    kubectl -n loadgen set env deploy/locust LOAD_SHAPE=mixed_overload PEAK_USERS="$peak" BASE_USERS="$base" SPAWN_RATE=10 SEED=7
    kubectl -n loadgen set env deploy/replica-cycler MIN_WAIT_MINUTES=10 MAX_WAIT_MINUTES=20 INITIAL_DELAY_SECONDS=60
    kubectl -n loadgen patch configmap cycler-control --type merge -p '{"data":{"paused":"false"}}'
    kubectl -n loadgen scale deploy/locust deploy/replica-cycler --replicas=1
    kubectl -n loadgen rollout status deploy/locust --timeout=180s
    kubectl -n loadgen rollout status deploy/replica-cycler --timeout=180s
    kubectl -n loadgen get pods -o wide
    record start "mixed_overload seed=7 base=$base peak=$peak replicas=2-6 wait=10-20min (overload run 1)" ;;
  unisolate)
    for c in "${COMMANDS_UNISOLATE[@]}"; do echo "+ $c"; eval "${c%%#*}" || true; done
    record unisolate "temporary nodeSelectors removed" ;;
  *) sed -n '2,8p' "$0"; exit 1 ;;
esac
