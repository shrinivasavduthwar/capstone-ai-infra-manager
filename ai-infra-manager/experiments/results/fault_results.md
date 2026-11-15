| fault | detected | type(s) | detection time | top proposal | self-healed before reset |
|---|---|---|---|---|---|
| memory-leak (run 1) | yes | oom_killed, crash_loop, replica_dip | 57 s, 102 s, 192 s | rollback | no |
| broken-deploy (run 1) | yes | crash_loop | 16 s | rollback | no |
| fill-disk (run 1) | yes | replica_dip | 85 s | wait | no |
| fill-disk (run 2) | yes | evicted_disk_full, replica_dip | 84 s, 84 s | restart_pod {'pod': 'web-56d74b86c6-scc49'} | no |
| kill-pod | yes | replica_dip | 7 s | wait | no |
| brute-force | no | - | - | - | yes |
| stop-node | yes | node_not_ready, replica_dip | 68 s, 127 s | replace_node {'instance_id': 'i-0253041e894b34b96'} | no |
| memory-leak (run 2) | yes | oom_killed | 60 s | wait | no |
| broken-deploy (run 2) | yes | crash_loop | 12 s | restart_pod {'pod': 'web-7c7c999679-8sptm'} | no |

### memory-leak (run 1) (start 08:44:17Z, 27 watcher passes)
- oom_killed on web-76d596b687-6m6fj after 57 s: {"container": "web", "image": "docker.io/shrinivas02/web:v1-leaky", "restarts": 1, "last_exit_code": 137, "last_reason": "OOMKilled", "oom_finished_at": "2026-11-15T08:45:11+00:00", "memory_limit": 268435456}
- crash_loop on web-76d596b687-fmxmf after 102 s: {"container": "web", "image": "docker.io/shrinivas02/web:v1-leaky", "restarts": 1, "last_exit_code": 137, "last_reason": "OOMKilled", "message": "back-off 10s restarting failed container=web pod=web-76d596b687-fmxmf_demo(57a43ce7-a67c-4ff3-aa0a-a867b8d27ffc)"}
- replica_dip on web-56d74b86c6-scc49 after 192 s: {"kind": "pod_replaced", "created": "2026-11-15T08:47:29+00:00", "note": "new pod while the deployment spec did not change: a pod disappeared (deleted, crashed node or evicted) and was replaced", "desired": 3, "available": 3}
- proposal rollback {} (conf 0.8): web-76d596b687-6m6fj OOMKilled at 2026-11-15T08:45:11+00:00 (limit 256 MiB, restarts 1) | web-76d596b687-fmxmf OOMKilled at 2026-11-15T08:45:12+00:00 (limit 256 MiB, restarts 1) | repeated OOM | image changed from shrinivas02/web:v1 to shrinivas02/web:v1-leaky (revision 3, created 2026-11-15T08:44:18+00:00, < 30 min ago) | a memory leak that arrived with the new image
- replicas dipped: True; max total restarts: 4; failures clear 17 s after reset
- notes: run 1: false replica_dip during rollout + reset (kube-state-metrics lag); fixed, see run 2

### broken-deploy (run 1) (start 08:53:49Z, 24 watcher passes)
- crash_loop on web-7c7c999679-2vv4b after 16 s: {"container": "web", "image": "docker.io/shrinivas02/web:v2-broken", "restarts": 1, "last_exit_code": 1, "last_reason": "Error", "message": "back-off 10s restarting failed container=web pod=web-7c7c999679-2vv4b_demo(3297e2a4-452b-4975-90b7-1232ae035ebb)"}
- proposal rollback {} (conf 0.9): web-7c7c999679-2vv4b in CrashLoopBackOff (restarts 1, last exit code 1) | image changed from shrinivas02/web:v1 to shrinivas02/web:v2-broken (revision 5, created 2026-11-15T08:53:50+00:00, < 30 min ago) | the crash started with the new image, so the old image is the safe state
- replicas dipped: False; max total restarts: 4; failures clear 12 s after reset
- notes: run 1: crash_loop flapped NEW/RESOLVED x3; fixed (60 s hold), see run 2

### fill-disk (run 1) (start 09:01:14Z, 22 watcher passes)
- replica_dip on web-56d74b86c6-l7vlf after 85 s: {"kind": "pod_replaced", "created": "2026-11-15T09:02:32+00:00", "note": "new pod while the deployment spec did not change: a pod disappeared (deleted, crashed node or evicted) and was replaced", "desired": 3, "available": 3}
- proposal wait {} (conf 0.8): pod replaced without a planned change: web-56d74b86c6-l7vlf | already back to the desired replica count, the Deployment healed itself
- replicas dipped: False; max total restarts: 0; failures clear 142 s after reset
- notes: run 1: eviction missed (k3s leaves pod Succeeded); fixed via Events, see run 2

### fill-disk (run 2) (start 09:09:23Z, 23 watcher passes)
- evicted_disk_full on web-56d74b86c6-scc49 after 84 s: {"message": "Usage of EmptyDir volume \"data\" exceeds the limit \"200Mi\". ", "source": "event", "event_time": "2026-11-15T09:10:33+00:00", "node": "ip-172-31-37-28"}
- replica_dip on web-56d74b86c6-n8blr after 84 s: {"kind": "pod_replaced", "created": "2026-11-15T09:10:34+00:00", "note": "new pod while the deployment spec did not change: a pod disappeared (deleted, crashed node or evicted) and was replaced", "desired": 3, "available": 3}
- proposal restart_pod {'pod': 'web-56d74b86c6-scc49'} (conf 0.7): web-56d74b86c6-scc49 was evicted: Usage of EmptyDir volume "data" exceeds the limit "200Mi".  | /data is limited to 200 MiB; the replacement pod starts with an empty /data | deleting the stopped pod (Failed or Succeeded) cleans it up; the ReplicaSet has already replaced it
- proposal restart_pod {'pod': 'web-56d74b86c6-w56h7'} (conf 0.7): web-56d74b86c6-w56h7 was evicted: Usage of EmptyDir volume "data" exceeds the limit "200Mi".  | /data is limited to 200 MiB; the replacement pod starts with an empty /data | deleting the stopped pod (Failed or Succeeded) cleans it up; the ReplicaSet has already replaced it
- proposal wait {} (conf 0.8): pod replaced without a planned change: web-56d74b86c6-n8blr | already back to the desired replica count, the Deployment healed itself
- monitoring first non-normal after 68 s: critical ['data_disk=1.25 is critical (warning 0.7, critical 0.9)']
- replicas dipped: False; max total restarts: 0; failures clear None s after reset

### kill-pod (start 09:16:08Z, 17 watcher passes)
- replica_dip on web-56d74b86c6-77kbz after 7 s: {"kind": "pod_replaced", "created": "2026-11-15T09:16:10+00:00", "note": "new pod while the deployment spec did not change: a pod disappeared (deleted, crashed node or evicted) and was replaced", "desired": 3, "available": 3}
- proposal wait {} (conf 0.8): pod replaced without a planned change: web-56d74b86c6-77kbz | already back to the desired replica count, the Deployment healed itself
- replicas dipped: False; max total restarts: 0; failures clear 108 s after reset
- notes: self-healed by the Deployment

### brute-force (start 09:21:04Z, 21 watcher passes)
- monitoring first non-normal after 26 s: warning ['login_fail_rate_max=1.7 is warning (warning 0.5, critical 2.0)']
- replicas dipped: False; max total restarts: 0; failures clear 6 s after reset
- notes: detected by monitoring only (login_fail_rate_max); failure.py not designed for it

### stop-node (start 09:31:33Z, 57 watcher passes)
- node_not_ready on i-0253041e894b34b96 after 68 s: {"ready_status": "Unknown", "reason": "NodeStatusUnknown", "role": "worker", "in_asg": true}
- replica_dip on web after 127 s: {"kind": "stuck", "desired": 5, "available": 3, "note": "available < desired for the whole last 60 s"}
- proposal replace_node {'instance_id': 'i-0253041e894b34b96'} (conf 0.8): i-0253041e894b34b96: node_not_ready since 2026-11-15T09:32:25+00:00 (NodeStatusUnknown) | terminate exactly this instance without lowering the ASG desired count, so the ASG launches a fresh worker; the stale Node object is deleted and its pods are recreated
- replicas dipped: True; max total restarts: 0; failures clear None s after reset
- notes: ASG replaced at 09:33:16; k8s restored 5/5 at 09:37:46; stale node removed by replace_node 09:38:39; ghosts gone 09:39:31

### memory-leak (run 2) (start 09:45:44Z, 29 watcher passes)
- oom_killed on web-76d596b687-2n4px after 60 s: {"container": "web", "image": "docker.io/shrinivas02/web:v1-leaky", "restarts": 1, "last_exit_code": 137, "last_reason": "OOMKilled", "oom_finished_at": "2026-11-15T09:46:35+00:00", "memory_limit": 268435456}
- proposal wait {} (conf 0.6): web-76d596b687-2n4px OOMKilled at 2026-11-15T09:46:35+00:00 (limit 256 MiB, restarts 1) | single OOM: the kubelet already restarted the container
- replicas dipped: True; max total restarts: 4; failures clear 70 s after reset
- notes: re-test after fix

### broken-deploy (run 2) (start 09:53:08Z, 24 watcher passes)
- crash_loop on web-7c7c999679-8sptm after 12 s: {"container": "web", "image": "docker.io/shrinivas02/web:v2-broken", "restarts": 1, "last_exit_code": 1, "last_reason": "Error", "message": "back-off 10s restarting failed container=web pod=web-7c7c999679-8sptm_demo(8239a1fd-987d-4d2b-800c-47371dbb27e1)"}
- proposal restart_pod {'pod': 'web-7c7c999679-8sptm'} (conf 0.3): web-7c7c999679-8sptm in CrashLoopBackOff (restarts 1, last exit code 1) | no recent image change, so a rollback would not help; a restart may clear a bad state
  followup: check the container logs if it keeps crashing
- replicas dipped: False; max total restarts: 4; failures clear 54 s after reset
- notes: re-test after fix
