#!/usr/bin/env bash
# Start / check / collect the in-cluster orchestrator (capacity test + overload collection).
#   ./experiments/run_incluster.sh start [--test]   --test = 1 replica, 2-min cap, 2-min overload
#   RUN=night2 ./experiments/run_incluster.sh start night [--test]
#                                   night: mixed_night2 for 11 h, hard stop 12 h
#                                   --test: 10 min, Locust/cycler STOP_AT after 7 min
#   RUN=night3 ./experiments/run_incluster.sh start trace [--test]
#                                   trace: replay $TRACE (default traces/night3_trace.json; Night 4: TRACE=traces/night4_trace.json) for 12 h
#                                   (WEB_REPLICAS fixed, cycler off), hard stop 13 h
#                                   --test: 10 min from just before day 1's flash sale, STOP_AT after 7 min
#                                   (run ./experiments/night3.sh setup first)
#   ./experiments/run_incluster.sh status
#   ./experiments/run_incluster.sh collect          save logs + results into experiments/results/
# Only `start` and `collect` need the laptop; the run itself is fully in-cluster.
set -euo pipefail
cd "$(dirname "$0")"
LOG=results/collection_log.csv
record() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ),$1,${2:-}" | tee -a "$LOG"; }
RUN=${RUN:-overload1}
MODE=overload; TEST=false
for a in "${@:2}"; do case "$a" in night) MODE=night ;; trace) MODE=trace ;; --test) TEST=true ;; *) echo "unknown option $a"; exit 1 ;; esac; done
URL_HOURS=6; [[ $MODE == night ]] && URL_HOURS=14; [[ $MODE == trace ]] && URL_HOURS=15

case "${1:-}" in
  start)
    kubectl -n loadgen delete job load-orchestrator --ignore-not-found --wait=true
    kubectl -n loadgen delete configmap capacity-results --ignore-not-found
    for f in cycler orchestrator; do
      kubectl -n loadgen create configmap "$f" --from-file="$f.py" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    done
    # the Night 3 replay schedule travels with the locustfile (mounted at /mnt/locust/trace.json)
    kubectl -n loadgen create configmap locustfile --from-file=locustfile.py \
      --from-file=trace.json="${TRACE:-traces/night3_trace.json}" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    # Write-only pre-signed S3 URLs (6 h) for exactly these objects; no AWS keys in the cluster.
    (cd .. && .venv/bin/python - "$RUN" "$URL_HOURS") > /tmp/orchestrator-urls.json <<'PY'
import json, sys, boto3
from core.config import settings
s3 = boto3.client("s3", region_name=settings.aws_region,
                  endpoint_url=f"https://s3.{settings.aws_region}.amazonaws.com")
names = ["capacity.csv", "capacity_samples.csv", "orchestrator_log.jsonl", "locust.log", "cycler.log"]
print(json.dumps({n: s3.generate_presigned_url("put_object", ExpiresIn=int(sys.argv[2]) * 3600, Params={
    "Bucket": settings.audit_bucket, "Key": f"experiments/{sys.argv[1]}/{n}", "ContentType": "text/plain"})
    for n in names}))
PY
    kubectl -n loadgen create secret generic orchestrator-upload --from-file=urls.json=/tmp/orchestrator-urls.json \
      --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    rm -f /tmp/orchestrator-urls.json
    if [[ $MODE == trace ]]; then
      if $TEST; then
        sed -e 's/value: "capacity,overload"/value: "trace"/' \
            -e 's/activeDeadlineSeconds: 18000/activeDeadlineSeconds: 1800/' \
            -e 's/name: TRACE_MINUTES, value: "720"/name: TRACE_MINUTES, value: "10"/' \
            -e 's/name: TRACE_OFFSET_SECONDS, value: "0"/name: TRACE_OFFSET_SECONDS, value: "1650"/' \
            -e 's/name: STOP_GRACE_MINUTES, value: "10"/name: STOP_GRACE_MINUTES, value: "-3"/' \
            -e 's/name: SAVE_EVERY_MINUTES, value: "30"/name: SAVE_EVERY_MINUTES, value: "3"/' \
            orchestrator.yaml | kubectl apply -f -
        record start "orchestrator trace TEST run $RUN (${TRACE:-traces/night3_trace.json}, 10 min from day 0 11:00 trace time incl. the flash sale, STOP_AT after 7 min)"
      else
        sed -e 's/value: "capacity,overload"/value: "trace"/' \
            -e 's/activeDeadlineSeconds: 18000/activeDeadlineSeconds: 46800/' \
            orchestrator.yaml | kubectl apply -f -
        record start "orchestrator trace run $RUN: ${TRACE:-traces/night3_trace.json}: Wikimedia de.wikipedia 12 days x 60 min, web 8 fixed, cycler off (in-cluster, hard stop 13 h)"
      fi
    elif [[ $MODE == night ]]; then
      if $TEST; then
        sed -e 's/value: "capacity,overload"/value: "night"/' \
            -e 's/activeDeadlineSeconds: 18000/activeDeadlineSeconds: 1800/' \
            -e 's/name: NIGHT_MINUTES, value: "660"/name: NIGHT_MINUTES, value: "10"/' \
            -e 's/name: STOP_GRACE_MINUTES, value: "10"/name: STOP_GRACE_MINUTES, value: "-8"/' \
            -e 's/name: SAVE_EVERY_MINUTES, value: "30"/name: SAVE_EVERY_MINUTES, value: "3"/' \
            orchestrator.yaml | kubectl apply -f -
        record start "orchestrator night TEST run $RUN (10 min, STOP_AT after 7 min)"
      else
        sed -e 's/value: "capacity,overload"/value: "night"/' \
            -e 's/activeDeadlineSeconds: 18000/activeDeadlineSeconds: 43200/' \
            orchestrator.yaml | kubectl apply -f -
        record start "orchestrator night run $RUN: mixed_night2 660 min + cycler 20-40 min (in-cluster, hard stop 12 h)"
      fi
    elif $TEST; then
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
    kubectl -n loadgen logs job/load-orchestrator --tail=400 2>/dev/null | jq -r 'select(.event != "sample" and .event != "overload_tick" and .event != "night_tick" and .event != "trace_tick") | "\(.time[11:19]) \(.event) \(del(.time, .event) | tostring)"' | tail -n 12
    echo "--- last sample"
    kubectl -n loadgen logs job/load-orchestrator --tail=5 2>/dev/null | tail -n 1 ;;
  collect)
    bucket=$(cd .. && .venv/bin/python -c 'from core.config import settings; print(settings.audit_bucket)')
    # Orchestrator log: the Job's pod log; if the Job is gone, the orchestrator's own S3 copy. Never
    # overwrite a collected log with an empty one (night4: a re-run truncated it to 0 bytes).
    tmp=$(mktemp)
    if kubectl -n loadgen logs job/load-orchestrator > "$tmp" 2>/dev/null && [[ -s "$tmp" ]]; then
      mv "$tmp" "results/orchestrator_${RUN}.log"; echo "orchestrator log from the Job"
    elif [[ -s "results/orchestrator_${RUN}.log" ]]; then
      rm -f "$tmp"; echo "Job gone: existing results/orchestrator_${RUN}.log kept"
    elif aws s3 cp "s3://$bucket/experiments/$RUN/orchestrator_log.jsonl" "$tmp" --only-show-errors && [[ -s "$tmp" ]]; then
      mv "$tmp" "results/orchestrator_${RUN}.log"; echo "Job gone: orchestrator log from S3"
    else
      rm -f "$tmp"; echo "no orchestrator log (Job gone, nothing local or in S3)"; exit 1
    fi
    # ConfigMap copies; a missing ConfigMap or key never truncates a file collected earlier.
    cm=$(kubectl -n loadgen get configmap capacity-results -o json 2>/dev/null || echo '{}')
    keep() {  # keep <configmap key> <file>
      local t; t=$(mktemp)
      jq -r --arg k "$1" '.data[$k] // empty' <<< "$cm" > "$t"
      if [[ -s "$t" || ! -s "$2" ]]; then mv "$t" "$2"; else rm -f "$t"; echo "$1: not in the ConfigMap, existing $2 kept"; fi
    }
    for k in capacity.csv capacity_samples.csv; do keep "$k" "results/${k%.csv}_${RUN}.csv"; done
    # Locust/cycler pods are gone after the run; the orchestrator saved their logs.
    for k in locust cycler; do keep "$k.log" "results/${k}_${RUN}.log"; done
    # Runs without a capacity phase or a cycler (night3 trace, tests) leave empty outputs: drop them.
    for f in "results/capacity_${RUN}.csv" "results/capacity_samples_${RUN}.csv" "results/cycler_${RUN}.log"; do
      [[ -f "$f" && $(wc -c < "$f") -le 1 ]] && rm -f "$f" && echo "no $(basename "$f") for this run (empty, not kept)"
    done
    # The ConfigMap keeps only the last 180k characters of big files: take the full Locust log
    # (Night 3: one "target" line per 15 s) from S3 when it is there.
    aws s3 cp "s3://$bucket/experiments/$RUN/locust.log" "results/locust_${RUN}.log" --only-show-errors \
      && echo "locust.log from S3: $(wc -l < "results/locust_${RUN}.log") lines" || echo "locust.log: ConfigMap copy kept"
    grep -E '"(capacity_result|overload_plan|overload_start|overload_end|night_plan|night_start|night_end|trace_plan|trace_start|trace_end|web_pods_by_node|safe_state|orchestrator_end|error)"' \
      "results/orchestrator_${RUN}.log" | jq -c 'del(.time) + {t: .time}' 2>/dev/null || true
    ls -l results/*_"${RUN}"* ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
