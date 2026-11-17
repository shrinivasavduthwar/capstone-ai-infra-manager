#!/usr/bin/env bash
# Failure scenarios for demos and recovery-time tests.
#   ./faults.sh <kill-pod|broken-deploy|memory-leak|fill-disk|brute-force|stop-node|reset>
# Each prints a UTC start timestamp so recovery time can be measured.
source "$(dirname "$0")/lib.sh"

NS=demo
k() { kubectl -n "$NS" "$@"; }
random_pod() { k get pods -l app=web --field-selector=status.phase=Running -o name | shuf -n 1; }

scenario="${1:-}"
case "$scenario" in
  kill-pod|broken-deploy|memory-leak|fill-disk|brute-force|stop-node|reset) ;;
  *) sed -n '2,4p' "$0"; exit 1 ;;
esac
echo "FAULT $scenario START $(date -u +%Y-%m-%dT%H:%M:%SZ)"

case "$scenario" in
  kill-pod)
    pod=$(random_pod); [[ -n "$pod" ]] || die "no running web pod"
    run kubectl -n "$NS" delete "$pod" --wait=false
    ;;

  broken-deploy)   # new pods crash on start -> CrashLoopBackOff; old pods keep serving
    run kubectl -n "$NS" set image deploy/web "web=$IMAGE_REPO:v2-broken"
    ;;

  memory-leak)     # each /leak call keeps 20 MB; pods hit the 256Mi limit -> OOMKilled
    run kubectl -n "$NS" set image deploy/web "web=$IMAGE_REPO:v1-leaky"
    k rollout status deploy/web --timeout=180s
    url=$(app_url)
    for i in $(seq 1 60); do
      code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "$url/leak?mb=20" || true)
      echo "leak call $i -> $code"; sleep 1
    done
    k get pods -l app=web
    ;;

  fill-disk)       # write 250 MB into /data (emptyDir limit 200Mi) -> pod evicted
    pod=$(random_pod); [[ -n "$pod" ]] || die "no running web pod"
    echo "filling /data in $pod"
    run kubectl -n "$NS" exec "$pod" -- sh -c 'dd if=/dev/zero of=/data/fill bs=1M count=250 2>&1 | tail -n 1'
    ;;

  brute-force)     # ~300 failed logins from one fake IP (TEST-NET-2 address)
    url=$(app_url); ip=198.51.100.77
    echo "300 failed logins to $url/login with X-Forwarded-For: $ip"
    seq 1 300 | xargs -P 10 -I{} curl -s -o /dev/null -m 5 -X POST "$url/login" \
      -H 'content-type: application/json' -H "X-Forwarded-For: $ip" \
      -d '{"username":"alice","password":"guess{}"}'
    echo "done"
    ;;

  stop-node)       # stop one WEB worker EC2 instance -> node NotReady, ASG replaces it
    # Never the load-generator worker (k8s label capstone/loadgen=true): it runs Locust.
    loadgen=$(kubectl get nodes -l capstone/loadgen=true -o name | sed 's#node/##')
    iid=""
    for i in $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG_NAME" \
          --query 'AutoScalingGroups[0].Instances[?LifecycleState==`InService`].InstanceId' --output text); do
      grep -qx "$i" <<< "$loadgen" || { iid=$i; break; }
    done
    [[ "$iid" == i-* ]] || die "no InService web worker in $ASG_NAME (load-generator node excluded: ${loadgen:-none})"
    run aws ec2 stop-instances --instance-ids "$iid" >/dev/null
    echo "stopped worker $iid (k8s node name is the instance id)"
    ;;

  reset)           # re-apply web.yaml: image v1.1, 3 replicas, original spec
    run kubectl apply -f web.yaml
    k rollout status deploy/web --timeout=180s
    run kubectl -n "$NS" delete pods --field-selector=status.phase=Failed --ignore-not-found
    # k3s leaves emptyDir-evicted pods as Succeeded ("Completed"), not Failed
    run kubectl -n "$NS" delete pods --field-selector=status.phase=Succeeded --ignore-not-found
    k get pods -l app=web
    ;;
esac
