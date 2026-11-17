#!/usr/bin/env bash
# Local check (no cluster): Locust 2.47.0 (same image as in-cluster) with RECONNECT_EVERY=20 vs 0
# against conn_counter.py in the same container. Prints requests and distinct connections.
#   ./experiments/checks/reconnect_check.sh
cd "$(dirname "$0")/.."
for every in 20 0; do
  out=$(docker run --rm -v "$PWD":/mnt/exp:ro -e RECONNECT_EVERY=$every -e LOAD_SHAPE=steady \
    -e BASE_USERS=10 -e PEAK_USERS=10 -e SPAWN_RATE=10 -e SHAPE_MINUTES=1 --entrypoint sh locustio/locust:2.47.0 -c \
    "python /mnt/exp/checks/conn_counter.py 40 & sleep 1; timeout 35 locust -f /mnt/exp/locustfile.py --headless \
     --only-summary --loglevel ERROR --host http://127.0.0.1:8099 >/dev/null 2>&1; wait")
  echo "RECONNECT_EVERY=$every users=10 -> $out"
done
