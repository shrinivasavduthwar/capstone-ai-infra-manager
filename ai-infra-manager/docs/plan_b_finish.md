# Plan (b) finish: copy-paste commands (in order)

The run is in-cluster and unattended (Job `ai-manager/planb-<run>`). At its end the driver saves everything to S3
and starts a teardown Job that removes the workers (ASG 0) through core.actions. These steps collect, check and
verify; every step is resumable and safe to re-run (it skips what is done). Open a PowerShell window.

**Run `planb1`:** schedule 2026-11-20 19:29:31Z -> 2026-11-21 **03:33:01Z = 09:03 IST**; the unattended teardown
(ASG 0) follows within ~5 min, so **finish after ~09:10 IST on Sat 21 Nov**. Locust's fail-safe STOP_AT 03:43:01Z;
the Job's hard deadline 8.9 h after start. Test run `planbtest2` passed (quality `ok: true`, results in
`experiments/results/planb_planbtest2/`).

## 1. Pre-checks

Start Docker Desktop first (wait until it says "running"). Then:

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh precheck"
```

Every line must start with `ok`. If kubectl fails ("your IP probably changed"), run this, then the precheck again:

```powershell
wsl bash -lc "cd /mnt/d/capstone/target-app && ./setup.sh network --range24 --add"
```

## 2. Status: is it finished?

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh status"
```

Finished looks like: `job: active= succeeded=1`, `status: {... "final": true ...}`, `teardown job: succeeded=1`,
`asg: 0 0`, and the last line `FINISHED`. If it prints `NOT FINISHED`, wait until the time it shows.
If the job shows `failed=1`, the driver stopped early (error or deadline) but its safe state and final save ran:
continue with the steps; the report says which segments are complete.

## 3. Collect and export

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh collect"
```

Writes `experiments/results/planb_<run>/`: `planb_events.jsonl` (every phase boundary, setting, action, node and
pod Ready time, fault labels), `planb_samples.csv` (every 15 s), `locust.log` (offered-load ground truth),
`planb_teardown.jsonl`, `planb_metrics.csv` (Prometheus export), `asg_activities.json`, `db_actions.csv`,
`db_loop_passes.csv` (in-cluster audit and the recommend-mode loop).

## 4. Fault labels

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh faultlog"
```

Appends one row per fault to `experiments/results/fault_log.csv` (existing rows kept; re-running adds nothing).

## 5. Data-quality report

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh report"
```

`"ok": true` = the driver finished normally, every segment completed, no 15-s sample gap over 37 s, every node run
has request / instance / node Ready / web scaled / pod Ready / worker removed, every fault has start / injected /
end and was healthy after the restore, every action succeeded. `problems` lists anything else.

## 6. Teardown (only does something if the unattended teardown did not finish)

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh teardown"
```

Prints `already torn down` normally. Otherwise: Locust / cycler 0, web v1.1 x3, `night3.sh undo`, every worker
removed through `core.actions ... --teardown` (audited), ASG 0.

## 7. Final verification

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb_finish.sh verify"
```

Expect: `asg 0 0`, only the server node, web `shrinivas02/web:v1.1 3/3`, Locust and cycler `0 0`, the in-cluster
loop in recommend mode, no pending actions, `quality ok: True`.

## 8. Commit

```powershell
wsl bash -lc "cd /mnt/d/capstone && git add ai-infra-manager/experiments/results && git commit -m 'Plan (b) data collected (twin v3)' && git push"
```

## If something looks wrong during the night

- Status at any time: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb.sh status"`
- Stop safely: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/planb.sh safe-stop <run>"`, then
  steps 3-7.
