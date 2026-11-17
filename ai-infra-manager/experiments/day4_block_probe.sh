#!/usr/bin/env bash
# Day 4 scenario f probe: when do requests from the blocked IP get 403, and when does the
# blocklist file appear in each pod (ConfigMap propagation), and when does the block expire?
#   ./experiments/day4_block_probe.sh <minutes> [ip]     (writes results/day4_f_probe.csv, day4_f_files.csv)
# Read-only: HTTP GETs to the app and `cat` of the mounted file in each web pod.
cd "$(dirname "$0")/.."
minutes=${1:?minutes}; ip=${2:-198.51.100.77}
url=$(source ../target-app/lib.sh && app_url)      # lib.sh cd's into target-app: keep it in a subshell
end=$(( $(date +%s) + minutes * 60 ))
P=experiments/results/day4_f_probe.csv; F=experiments/results/day4_f_files.csv
echo "time,attacker_code,other_code" > "$P"; echo "time,pod,has_ip,expiry" > "$F"
n=0
while [ "$(date +%s)" -lt "$end" ]; do
  t=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  a=$(curl -s -o /dev/null -m 4 -w '%{http_code}' -H "X-Forwarded-For: $ip" "$url/work?ms=1")
  o=$(curl -s -o /dev/null -m 4 -w '%{http_code}' "$url/work?ms=1")
  echo "$t,$a,$o" >> "$P"
  if [ $((n % 5)) -eq 0 ]; then
    for pod in $(kubectl -n demo get pods -l app=web --field-selector=status.phase=Running -o name); do
      body=$(kubectl -n demo exec "$pod" -- cat /etc/blocklist/blocked.json 2>/dev/null)
      exp=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1] or "{}"); print(d.get("entries",{}).get(sys.argv[2],""))' "$body" "$ip" 2>/dev/null)
      echo "$t,${pod#pod/},$([ -n "$exp" ] && echo yes || echo no),$exp" >> "$F"
    done
  fi
  n=$((n + 1)); sleep 2
done
