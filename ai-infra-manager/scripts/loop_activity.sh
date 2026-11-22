#!/usr/bin/env bash
# Agent actions in the in-cluster audit DB since N minutes ago, and the loop's IDLE/ACTIVE lines.
#   ./scripts/loop_activity.sh [minutes]
m=${1:-60}
kubectl -n ai-manager exec ai-manager-postgres-0 -- sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"
select to_char(ts,'HH24:MI:SS'), action, params::text, requested_by, mode, status from actions
where ts > now() - interval '$m minutes' and requested_by = 'agent' order by id\""
kubectl -n ai-manager exec ai-manager-postgres-0 -- sh -c "psql -tA -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"
select to_char(min(ts),'HH24:MI:SS'), to_char(max(ts),'HH24:MI:SS'), mode, count(*) from loop_passes
where ts > now() - interval '$m minutes' group by mode\""
for p in $(kubectl -n ai-manager get pods -l app=ai-manager-loop -o name); do
  kubectl -n ai-manager logs "$p" --previous 2>/dev/null | grep -E 'IDLE|ACTIVE|loop start' | cut -c1-150 | tail -4
  kubectl -n ai-manager logs "$p" 2>/dev/null | grep -E 'IDLE|ACTIVE|loop start' | cut -c1-150 | tail -4
done
