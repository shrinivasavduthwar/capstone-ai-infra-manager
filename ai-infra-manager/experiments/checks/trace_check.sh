#!/usr/bin/env bash
# Local check (no cluster): does LOAD_SHAPE=trace + WAIT_MODE=throughput send the scheduled req/s?
# Runs Locust 2.47.0 for 60 s, starting OFFSET seconds into the Night 3 schedule, against
# conn_counter.py in the same container; prints served req/s vs the scheduled mean.
#   ./experiments/checks/trace_check.sh [OFFSET_SECONDS]
cd "$(dirname "$0")/.."
offset=${1:-2988}                      # day 0, ~83 % into the day: evening, ~200 req/s
start=$(( $(date +%s) - offset ))
out=$(docker run --rm -v "$PWD":/mnt/exp:ro -e LOAD_SHAPE=trace -e WAIT_MODE=${WAIT_MODE:-throughput} -e SPAWN_RATE=${SPAWN_RATE:-50} \
  -e TRACE_FILE=/mnt/exp/traces/night3_trace.json -e TRACE_START=$start -e RECONNECT_EVERY=20 \
  --entrypoint sh locustio/locust:2.47.0 -c \
  "python /mnt/exp/checks/conn_counter.py 62 & sleep 1; timeout 60 locust -f /mnt/exp/locustfile.py --headless \
   --only-summary --loglevel ERROR --host http://127.0.0.1:8099 2>/dev/null | grep -c '\"event\": \"target\"'; wait")
echo "$out"
python3 - "$offset" "$out" <<'EOF'
import json, sys
off = int(sys.argv[1]); lines = sys.argv[2].split("\n")
tr = json.load(open("traces/night3_trace.json"))["target_rps"]
k0, k1 = off // 15, (off + 60) // 15
sched = sum(tr[k0:k1 + 1]) / (k1 - k0 + 1)
res = json.loads([l for l in lines if l.startswith("{")][-1])
print(f"scheduled mean {sched:.1f} req/s over the minute; served {res['requests'] / 61:.1f} req/s "
      f"(requests {res["requests"]}, connections {res["connections"]}, target lines {lines[0]}); "
      f"per 100 ms slot: {res["slots_100ms"]}, busiest slot = {res["max_slot_vs_mean"]} x the mean")
EOF
