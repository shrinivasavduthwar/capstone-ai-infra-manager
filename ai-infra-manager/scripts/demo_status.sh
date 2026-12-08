#!/usr/bin/env bash
# One-shot health check for a live demo (read-only): test traffic, loop mode + lease, pass cadence,
# forecast trust, measured req/s and p95, workers, server disk.
#   ./scripts/demo_status.sh
set -uo pipefail
cd "$(dirname "$0")/.."
kc() { kubectl --request-timeout=30s "$@"; }
PROM=/api/v1/namespaces/monitoring/services/mon-kube-prometheus-stack-prometheus:9090/proxy/api/v1/query
pq() { kc get --raw "$PROM?query=$(python3 -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))' "$1")" \
       | python3 -c 'import json,sys;r=json.load(sys.stdin)["data"]["result"];print(r[0]["value"][1] if r else "nan")'; }
psql_q() { kc -n ai-manager exec -i ai-manager-postgres-0 -- sh -c 'psql -tA -F"|" -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; }

echo "time:     $(date -u +%H:%MZ) ($(TZ=Asia/Kolkata date +%H:%M) IST)"
./scripts/demo_traffic.sh status 2>/dev/null | head -2 | sed 's/^/traffic:  /'
args=$(kc -n ai-manager get deploy ai-manager-loop -o jsonpath='{.spec.template.spec.containers[0].args}')
mode=$(grep -oE '"--mode","[a-z]+"' <<<"$args" | cut -d'"' -f4)
echo "loop:     mode=$mode control=$(kc -n demo get configmap ai-manager-control -o jsonpath='{.data.loop_location}') pod=$(kc -n ai-manager get pods -l app=ai-manager-loop -o jsonpath='{.items[0].status.phase} restarts={.items[0].status.containerStatuses[0].restartCount}' 2>/dev/null)"
renew=$(kc -n demo get lease ai-manager-loop -o jsonpath='{.spec.renewTime}')
holder=$(kc -n demo get lease ai-manager-loop -o jsonpath='{.spec.holderIdentity}')
age=$(( $(date +%s) - $(date -d "$renew" +%s) ))
echo "lease:    $holder renewed ${age}s ago ($( ((age < 90)) && echo HELD || echo EXPIRED ))"
psql_q <<'SQL' | sed 's/^/passes:   /'
select count(*) || ' passes in the last 10 min (expect ~20), last ' || coalesce(round(extract(epoch from now() - max(ts)))::text, '?') || 's ago, mode ' || coalesce(max(mode), '?')
from loop_passes where ts > now() - interval '10 minutes';
SQL
psql_q <<'SQL' | sed 's/^/forecast: /'
select case when (summary->'monitoring'->'forecast'->>'usable') = 'false' then 'NOT USABLE (warming up): ' || (summary->'monitoring'->'forecast'->>'why')
            when (summary->'monitoring'->'forecast'->>'trusted') = 'true' then 'TRUSTED (error ratio ' || (summary->'monitoring'->'forecast'->>'error_ratio') || ' <= 2.7, pattern dev ' || (summary->'monitoring'->'forecast'->>'pattern_dev') || ' <= 0.19)'
            else 'UNTRUSTED: ' || coalesce(summary->'monitoring'->'forecast'->>'why_untrusted', '?') end
from loop_passes order by id desc limit 1;
SQL
psql_q <<'SQL' | sed 's/^/actions:  /'
select count(*) || ' agent actions in the last 12 h; last: ' || coalesce((select action || ' ' || params::text || ' ' || status || ' at ' || to_char(ts at time zone 'UTC', 'HH24:MI') || 'Z' from actions where requested_by = 'agent' order by id desc limit 1), 'none')
from actions where requested_by = 'agent' and ts > now() - interval '12 hours';
SQL
rps=$(pq 'sum(rate(http_requests_total{namespace="demo"}[1m]))')
p95=$(pq 'histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[1m])) by (le))')
p95max=$(pq 'max_over_time(histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket{namespace="demo"}[1m])) by (le))[30m:30s])')
printf 'measured: %.1f req/s, p95 %.0f ms now, max %.0f ms in 30 min (SLA 300 ms), web %s\n' "$rps" "$(python3 -c "print(float('$p95')*1000)")" \
  "$(python3 -c "print(float('$p95max')*1000)")" "$(kc -n demo get deploy web -o jsonpath='{.status.readyReplicas}/{.spec.replicas}')"
echo "workers:  ASG $(aws autoscaling describe-auto-scaling-groups --region ap-south-1 --auto-scaling-group-names capstone-workers --query 'AutoScalingGroups[0].[DesiredCapacity,length(Instances)]' --output text | awk '{print "desired "$1", instances "$2}')"
printf 'disk:     server root %.1f%% used, %.2f GiB free\n' \
  "$(python3 -c "print(100*float('$(pq '1 - node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"} / node_filesystem_size_bytes{mountpoint="/",fstype!="rootfs"}')'))")" \
  "$(python3 -c "print(float('$(pq 'node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"}')')/2**30)")"
