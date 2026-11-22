# Pilot finish: copy-paste commands (in order)

**Run `pilot1`:** method a from 2026-11-22 19:56:57Z, b from 22:01:57Z, c from 2026-11-23 00:06:57Z; schedule end
**02:06:57Z = 07:36 IST Mon 23 Nov**, then the unattended teardown Job (ASG 0) within ~10 min: **finish after
~07:50 IST**. Protocol: `docs/pilot_protocol.md`. The test run `pilottest` passed (every switch worked; the
loop acted only in (c)'s measured window). Every step below is resumable and safe to re-run. PowerShell:

## 1. Pre-checks (Docker Desktop running first)

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh precheck"
```

If kubectl fails, run this and then the precheck again:

```powershell
wsl bash -lc "cd /mnt/d/capstone/target-app && ./setup.sh network --range24 --add"
```

## 2. Status

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh status"
```

Finished = `job: active= succeeded=1`, a `driver_end ... finished` line, `teardown job: succeeded=1`, `asg 0 0`,
and the last line `FINISHED`. `NOT FINISHED` prints the planned end: wait.

## 3. Collect

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh collect"
```

-> `experiments/results/pilot_pilot1/`: `planb_events.jsonl` (every switch, action, phase boundary),
`planb_samples.csv` (15 s, with method / phase / ASG), `locust_a|b|c.log`, `locust.log`, `planb_teardown.jsonl`,
`pilot_metrics.csv`, `asg_activities.json` (the target-tracking scale activities), `db_actions.csv`,
`db_loop_passes.csv`.

## 4. Report (per method, measured day only)

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh report"
```

Prints SLA-violation seconds, p95 median / max, served req/s, web-worker hours and USD, pod range and changes,
node changes per method; writes `pilot_report.json`.

## 5. Teardown (normally prints "already torn down")

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh teardown"
```

## 6. Remove the pilot-only AWS settings

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh aws-cleanup"
```

Deletes any leftover target-tracking policy, the inline IAM policy `capstone-pilot-asg`, and turns detailed
monitoring off on the server. (Launch template v3 = the worker instance profile stays: the loop needs it.)

## 7. Verify

```powershell
wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot_finish.sh verify"
```

Expect: ASG `0 0`, only the server node, web `shrinivas02/web:v1.1 3/3`, Locust and cycler `0 0`, the loop in
recommend mode, no pending actions, role policies = only `capstone-ec2-policy`, no ASG scaling policy, no HPA.

## 8. Commit

```powershell
wsl bash -lc "cd /mnt/d/capstone && git add ai-infra-manager/experiments/results && git commit -m 'Pilot pilot1 results' && git push"
```

## During the night

Status: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot.sh status"`.
Stop safely: `wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && ./experiments/pilot.sh safe-stop pilot1"`, then steps 3-8.
