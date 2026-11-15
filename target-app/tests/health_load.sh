#!/usr/bin/env bash
# Run from WSL: compares /health latency and /work throughput (0.5 CPU, 60 looping clients).
# /health latency and /work throughput under a CPU flood, 0.5 CPU like the pod limit.
run() {  # name image env
  docker rm -f hl >/dev/null 2>&1
  docker run -d --name hl --cpus 0.5 -p 18020:8000 $3 $2 >/dev/null; sleep 4
  U=http://localhost:18020
  base=$(curl -s -o /dev/null -w '%{time_total}' $U/health)
  end=$(( $(date +%s) + 25 ))
  rm -f /tmp/hl_$1
  for i in $(seq 1 60); do ( n=0; while [ $(date +%s) -lt $end ]; do curl -s -o /dev/null -m 30 "$U/work?ms=50" && n=$((n+1)); done; echo $n >> /tmp/hl_$1 ) & done
  sleep 8
  lat=""; for k in 1 2 3 4 5; do lat="$lat $(curl -s -o /dev/null -m 30 -w '%{time_total}' $U/health)"; sleep 2; done
  wait
  total=$(paste -sd+ /tmp/hl_$1 | bc); rm -f /tmp/hl_$1
  echo "$1: idle health ${base}s | health under flood:$lat s | /work completed in 25 s: $total ($(echo "scale=1; $total/25" | bc) req/s)"
  docker rm -f hl >/dev/null
}
run v1           shrinivas02/web:v1   ""
run v1.1-40thr   shrinivas02/web:v1.1 ""
run v1.1-4thr    shrinivas02/web:v1.1 "-e WORKER_THREADS=4"
run v1.1-2thr    shrinivas02/web:v1.1 "-e WORKER_THREADS=2"
