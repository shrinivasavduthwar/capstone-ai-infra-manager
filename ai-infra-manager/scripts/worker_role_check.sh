#!/usr/bin/env bash
# Verify the worker instance role (launch template v3): move the in-cluster loop onto a worker, read the ASG
# through core.actions, request an audited DRY_RUN scale_nodes, check IMDS reachability, then move it back.
#   ./scripts/worker_role_check.sh            (a Ready worker must exist; no AWS change except the dry run's audit)
set -uo pipefail
cd "$(dirname "$0")/.."
n=""
for _ in $(seq 1 40); do
  n=$(kubectl get nodes -l capstone/role=worker --no-headers 2>/dev/null | awk '$2=="Ready" {print $1; exit}')
  [[ -n $n ]] && break; sleep 10
done
[[ -n $n ]] || { echo "no Ready worker"; exit 1; }
echo "worker $n"
kubectl -n ai-manager patch deploy ai-manager-loop --type merge \
  -p "{\"spec\":{\"template\":{\"spec\":{\"nodeSelector\":{\"kubernetes.io/hostname\":\"$n\"}}}}}" >/dev/null
kubectl -n ai-manager rollout status deploy/ai-manager-loop --timeout=300s >/dev/null
echo "loop pod on: $(kubectl -n ai-manager get pod -l app=ai-manager-loop -o jsonpath='{.items[0].spec.nodeName}')"
echo -n "IMDS from the loop on the worker: "
kubectl -n ai-manager exec -i deploy/ai-manager-loop -- python - < scripts/imds_check.py
echo "ASG read through core.actions.get_state on the worker:"
kubectl -n ai-manager exec deploy/ai-manager-loop -- python -c "
from core.actions import get_state
s = get_state(); print('  asg_desired', s['asg_desired'], 'instances', s['asg_instances'], 'image', s['image'])"
echo "audited DRY_RUN scale_nodes from the worker:"
kubectl -n ai-manager exec deploy/ai-manager-loop -- python -m core.actions scale_nodes delta=-1 instance_id="$n" --dry-run \
  | grep -E '"(action_id|status|message)"' | sed 's/^/  /'
echo "web pod scheduled on the worker (if any) -> IMDS:"
p=$(kubectl -n demo get pods -l app=web -o jsonpath="{.items[?(@.spec.nodeName=='$n')].metadata.name}" | awk '{print $1}')
if [[ -n $p ]]; then kubectl -n demo exec -i "$p" -- python - < scripts/imds_check.py; else echo "  (no web pod there)"; fi
kubectl -n ai-manager patch deploy ai-manager-loop --type json -p '[{"op":"remove","path":"/spec/template/spec/nodeSelector"}]' >/dev/null
echo "loop nodeSelector removed (back to its normal placement)"
