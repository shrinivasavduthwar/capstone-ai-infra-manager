# Container restarts during overload1 (2026-11-15) — evidence and probe change

Run window 12:45:00Z–15:15:00Z (mixed_overload, peak 540 users, cycler 2–6 replicas,
web pinned to the server). Night 1 (13.6 h, peak 60 users): **0 restarts**.

## What happened (measured)

| Evidence | Source | Value |
|---|---|---|
| New restarts during the run | `kube_pod_container_status_restarts_total`, per pod | 58 across 7 pods (9, 6, 8, 7, 8, 14, 6); the summed counter peaked at 30 |
| Last termination reason | `kube_pod_container_status_last_terminated_reason` | `Completed` on 7 pods, `Error` on 1 |
| Last exit code | `kube_pod_container_status_last_terminated_exitcode` | 0 on 6 pods, 137 on 1 |
| OOM kills | `container_oom_events_total` | 0 |
| Peak memory per pod | `container_memory_working_set_bytes` | 35–64 MiB (limit 256 Mi) |
| Back-off | kubelet journal on the server | `CrashLoopBackOff: back-off 1m20s restarting failed container=web` (12:55Z, several pods) |
| Pods in CrashLoopBackOff at once | `kube_pod_container_status_waiting_reason` | up to 3 |
| 15 s samples with fewer ready pods than the spec | `spec - available > 0` | 129 of 600 (32 min) |
| Time with **0 ready pods** | `kube_deployment_status_replicas_available == 0` | 255 s |
| 5xx responses | `http_requests_total{status=~"5.."}` | 0 |

Restart episodes all fell where demand was above the capacity of the current replica
count (capacity: 2 pods ≈ 106 req/s, 3 pods ≈ 157 req/s, see `capacity.csv`):

| Episode (UTC) | Spec replicas | req/s just before | Lowest ready pods |
|---|---|---|---|
| 12:50–12:58 | 2 | 127–140 | 0 |
| 13:03–13:08 | 2 | 117 | 1 |
| 13:37–13:44 | 3 | 193 | 0 |
| 14:15–14:21 | 2→3 | 132 | 0 |
| 14:24–14:31 | 3 | 206 | 0 |

## Why (inference; the direct events had expired)

Kubernetes Events (`Unhealthy: Liveness probe failed`, `Killing`) are kept for 1 h on k3s
and were gone when this was checked (16:13Z). The kubelet does not log probe failures at its
default log level. So the cause is inferred, not read from an event:

- Exit code 0 / `Completed` means the app shut down cleanly on SIGTERM. Nothing in the app
  exits by itself, and there was no OOM, eviction or node problem. The kubelet sends SIGTERM to
  a running container when its **liveness probe fails**. The single exit 137 is the kubelet's
  SIGKILL after the 30 s grace period, when uvicorn was still finishing queued requests.
- The probes never set `timeoutSeconds`, so Kubernetes used its default of **1 s**.
- All handlers, `/health` included, are plain `def` functions that share one thread pool.
  When a pod is held at its 500m CPU limit, `/health` waits in the same queue as `/work`,
  `/io` and `/payload`. During overload the request p95 reached the 5 s histogram cap, so a
  1 s health check fails.
- With liveness at 3 failures × 10 s, an overloaded pod is restarted after about 30 s. The
  restarted pod gets the same overload, fails again and goes into CrashLoopBackOff. Fewer
  pods then means more load on each remaining pod. This cascade took the service to 0 ready
  pods several times.

**Conclusion:** liveness-probe kills under overload, not memory. Night 2 will record the
Events as they happen, to confirm this directly.

## Change (before → after)

| | Before (overload1) | After (proposed) | Why |
|---|---|---|---|
| readiness timeoutSeconds | 1 (default) | 1 (now explicit) | strict: an overloaded pod leaves the Service and sheds load |
| readiness period × failures | 5 s × 3 | 5 s × 3 | out after ~15 s, back after one good check |
| liveness timeoutSeconds | 1 (default) | **5** | a slow answer is not a dead process |
| liveness failureThreshold | 3 (~30 s) | **6** (~60 s) | restart only a pod that gives no 5 s answer for a minute |

Readiness answers "should this pod get traffic now?", so it should react fast. Liveness
answers "is this process broken beyond recovery?", so it should never fire just because the
pod is busy. Restarting a busy pod throws away its capacity exactly when it is needed most.
A truly hung process is still restarted within about 70 s.

Remaining effect: when every pod is overloaded at the same time, strict readiness can still
remove all of them from the Service for short periods. Clients then get connection errors
that never reach the app's metrics, because the app only counts requests it answered. Night 2
logs Locust's failure count so that this is measured.

## Effect on the data

- `ml/data/collection_overload1.csv` was collected with the **old** probes. Its p95,
  `replicas` (available) and request-rate values during the episodes above include the
  restart cascade, which is a probe artefact and not pure overload. Mark or exclude those
  windows if they are used for training.
- p95 is capped at 5 s (the largest finite histogram bucket). 12 samples sit at the cap, and
  the true p95 there is unknown (≥ 5 s).
