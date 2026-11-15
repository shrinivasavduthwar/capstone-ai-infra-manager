#!/usr/bin/env bash
# Start / check / collect the in-cluster orchestrator (capacity test + overload collection).
#   ./experiments/run_incluster.sh start [--test]   --test = 1 replica, 2-min cap, 2-min overload
#   ./experiments/run_incluster.sh status
#   ./experiments/run_incluster.sh collect          save logs + results into experiments/results/
# Only `start` and `collect` need the laptop; the run itself is fully in-cluster.
set -euo pipefail
cd "$(dirname "$0")"
LOG=results/collection_log.csv
record() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ),$1,${2:-}" | tee -a "$LOG"; }
RUN=${RUN:-overload1}

case "${1:-}" in
  start)
    kubectl -n loadgen delete job load-orchestrator --ignore-not-found --wait=true
    kubectl -n loadgen delete configmap capacity-results --ignore-not-found
    for f in locustfile cycler orchestrator; do
      kubectl -n loadgen create configmap "$f" --from-file="$f.py" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    done
    # Write-only pre-signed S3 URLs (6 h) for exactly these objects; no AWS keys in the cluster.
    (cd .. && .venv/bin/python - "$RUN") > /tmp/orchestrator-urls.json <<'PY'
import json, sys, boto3
from core.config import settings
s3 = boto3.client("s3", region_name=settings.aws_region,
                  endpoint_url=f"https://s3.{settings.aws_region}.amazonaws.com")
names = ["capacity.csv", "capacity_samples.csv", "orchestrator_log.jsonl", "locust.log", "cycler.log"]
print(json.dumps({n: s3.generate_presigned_url("put_object", ExpiresIn=6 * 3600, Params={
    "Bucket": settings.audit_bucket, "Key": f"experiments/{sys.argv[1]}/{n}", "ContentType": "text/plain"})
    for n in names}))
PY
    kubectl -n loadgen create secret generic orchestrator-upload --from-file=urls.json=/tmp/orchestrator-urls.json \
      --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    rm -f /tmp/orchestrator-urls.json
    if [[ "${2:-}" == "--test" ]]; then
      sed -e 's/value: "1,2,3,4"/value: "1"/' -e 's/value: "11"/value: "2"/' -e 's/value: "150"/value: "2"/' \
        orchestrator.yaml | kubectl apply -f -
      record start "orchestrator TEST run (1 replica, 2 min cap, 2 min overload)"
    else
      kubectl apply -f orchestrator.yaml
      record start "orchestrator run $RUN: capacity 1-4 replicas, then mixed_overload 150 min (in-cluster)"
    fi
    kubectl -n loadgen wait --for=condition=Ready pod -l app=load-orchestrator --timeout=180s
    kubectl -n loadgen get pods -o wide ;;
  status)
    kubectl -n loadgen get job load-orchestrator -o jsonpath='job: active={.status.active} succeeded={.status.succeeded} failed={.status.failed} started={.status.startTime}{"\n"}'
    kubectl -n loadgen get pods -o wide --no-headers | awk '{print "  ", $1, $3, $7}'
    kubectl -n demo get deploy web --no-headers | awk '{print "   web", $2}'
    kubectl -n loadgen logs job/load-orchestrator --tail=400 2>/dev/null | jq -r 'select(.event != "sample" and .event != "overload_tick") | "\(.time[11:19]) \(.event) \(del(.time, .event) | tostring)"' | tail -n 12
    echo "--- last sample"
    kubectl -n loadgen logs job/load-orchestrator --tail=5 2>/dev/null | tail -n 1 ;;
  collect)
    kubectl -n loadgen logs job/load-orchestrator > "results/orchestrator_${RUN}.log"
    for k in capacity.csv capacity_samples.csv; do
      kubectl -n loadgen get configmap capacity-results -o json | jq -r --arg k "$k" '.data[$k] // empty' > "results/${k%.csv}_${RUN}.csv"
    done
    # Locust/cycler pods are gone after the run; the orchestrator saved their logs.
    for k in locust cycler; do
      kubectl -n loadgen get configmap capacity-results -o json | jq -r --arg k "$k.log" '.data[$k] // empty' > "results/${k}_${RUN}.log"
    done
    grep -E '"(capacity_result|overload_plan|overload_start|overload_end|safe_state|orchestrator_end|error)"' \
      "results/orchestrator_${RUN}.log" | jq -c 'del(.time) + {t: .time}' 2>/dev/null || true
    ls -l results/*_"${RUN}"* ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
