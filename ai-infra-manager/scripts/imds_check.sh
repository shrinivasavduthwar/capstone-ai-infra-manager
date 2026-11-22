#!/usr/bin/env bash
# Which pods can reach the instance metadata endpoint? ./scripts/imds_check.sh  (expect: only the loop REACHABLE)
cd "$(dirname "$0")/.."
check() { printf '%-42s %-18s ' "$1/$2" "$(kubectl -n "$1" get "$2" -o jsonpath='{.spec.template.spec.nodeName}' 2>/dev/null)"
          kubectl -n "$1" exec -i "$2" -- python - < scripts/imds_check.py 2>&1 | tail -n 1; }
check demo deploy/web
check loadgen deploy/replica-cycler
check ai-manager deploy/ai-manager-backend
check ai-manager deploy/ai-manager-loop
for p in $(kubectl -n loadgen get pods -l app=locust -o name 2>/dev/null); do check loadgen "$p"; done
echo "hostNetwork pods (not covered by NetworkPolicies):"
kubectl get pods -A -o jsonpath='{range .items[?(@.spec.hostNetwork==true)]}{.metadata.namespace}/{.metadata.name} on {.spec.nodeName}{"\n"}{end}' | sed 's/^/  /'
