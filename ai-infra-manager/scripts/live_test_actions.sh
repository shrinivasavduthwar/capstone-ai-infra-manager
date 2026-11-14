#!/usr/bin/env bash
# Live test of core/actions.py against the cluster (Day 2). Pauses the replica cycler
# first and resumes it at the end (both logged in experiments/results/collection_log.csv).
set -uo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
act() { echo; echo "### $(date -u +%H:%M:%SZ) actions $*"; $PY -m core.actions "$@" | \
        jq -r '"status=\(.status) id=\(.action_id) | \(.message)\n  replicas before: \(.before.replicas_spec) after: \(.after.replicas_spec)"'; }
replicas() { kubectl -n demo get deploy web -o jsonpath='{.spec.replicas}/{.status.availableReplicas}'; }

./experiments/collection.sh pause "live test of core/actions.py"
trap './experiments/collection.sh resume "live test finished"' EXIT

echo "replicas (spec/available) at start: $(replicas)"
act scale_pods replicas=3
act scale_pods replicas=4                      # must be refused: cooldown
echo "waiting 125 s for cooldown"; sleep 125
act scale_pods replicas=4
kubectl -n demo rollout status deploy/web --timeout=120s >/dev/null; echo "replicas now: $(replicas)"
echo "waiting 125 s for cooldown"; sleep 125
act scale_pods replicas=3
kubectl -n demo rollout status deploy/web --timeout=120s >/dev/null; echo "replicas now: $(replicas)"
echo "waiting 125 s for cooldown"; sleep 125
before=$(kubectl -n demo get pods -l app=web -o name | sort)
act restart_pod
sleep 20; after=$(kubectl -n demo get pods -l app=web -o name | sort)
echo "pods removed: $(comm -23 <(echo "$before") <(echo "$after") | tr '\n' ' ')"
echo "pods added:   $(comm -13 <(echo "$before") <(echo "$after") | tr '\n' ' ')"
act scale_pods replicas=20                     # must be refused: guardrail
act scale_pods replicas=5 --as agent           # mode=recommend: stored, not run
act scale_nodes delta=1 --dry-run
act scale_nodes delta=-1 --dry-run             # refused: 0 workers already
echo; echo "replicas (spec/available) at end: $(replicas)"
