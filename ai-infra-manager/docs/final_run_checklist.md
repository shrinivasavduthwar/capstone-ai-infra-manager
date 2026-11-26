# Final runs 2026-11-27: checklist

This is the run day of `docs/final_protocol.md`, with every command in order. It says what to check at each step and
what to do if something fails. The skip / retry / stop rules in section 6 were decided on 2026-11-26, before any final
run.

All commands run from WSL in `ai-infra-manager/`:
`wsl bash -lc "cd /mnt/d/capstone/ai-infra-manager && <command>"`.

**[AWS]** marks a command that changes AWS. It is shown to the user and runs only after their go.

Times are UTC, with IST in brackets.

## 0. What was dry-run offline (2026-11-26, no cluster, no AWS)

`tests/test_final_dryrun.py` (20 tests) and `tests/test_pilot_driver.py` cover the following.

**Order.** `pilot.sh final-methods` gives the protocol order: r1 a, b, c; r2 c, b, a; r3 b, c, a. Each entry is
`<method>@<repeat>`. The c entries use the frozen candidate's settings.

**Trace.**
- `final_trace.json` holds one block of 3 whole compressed days per repeat:
  - r1 = 11-16 / 11-17 / 11-18;
  - r2 = 11-18 / 11-19 / 11-20;
  - r3 = 11-14 / 11-15 / 11-16.
- Each run's Locust TRACE_START is shifted by its block offset (0, 10800, 21600 s). So at D start Locust plays the
  block's D, and the 20-min tail is the first 20 min of the next day.
- The days are compressed together once, so a day used twice is identical in both blocks.
- The spike is in D only (hour 18.0). The flash sale falls at 12:30 every day. The cap is 330 req/s.

**Builder check on substitute days.** The builder was run with `--dry-run`, which uses the same weekdays one week
earlier (Night 3 days 11-07..13). It reads no reserved hour (the test checks this) and refuses to write
`final_trace.json`. The real build refuses to run without the download, or with any missing hour.

**Schedule.**
- a / b take 85 min each (D 60 + tail 20 + gap 5); c takes 145 min (+ W 60). The total is 15 h 45, and
  `pilot.sh runs-total` equals the driver's own schedule.
- Every run is checked against its start state at the start of D (section 2 of the protocol): web 3 pods, ASG desired
  1, no HPA. One repair is attempted, and the result is an event.

**Driver end to end.** `run()` was run with every cluster and AWS call stubbed and a fake clock: 9 runs, 240 D + 80
tail samples each, W only for c, target tracking on 6×, loop on 3×, then the fault phase after the last tail.

**Fault phase** (`experiments/faultcmp.py`, new).
- Order: brute-force plain → ours; broken-deploy ours → plain; memory-leak plain → ours; stop-node ours → plain.
- Recovery rules match section 9 of the protocol. Ours' measured times are reproduced on a fake cluster.
- A slot whose typical length no longer fits is skipped, the stop-node pair first.
- A slot that errors is recorded, and the phase goes on.
- SIGTERM ends the phase at once.

**Fixed in the driver and scripts:**
1. Each repeat now replays its own days. The driver could only play one trace for every method.
2. The fault comparison had no driver. It is now in-cluster and unattended.
3. Memory-leak injection now continues until the first OOMKilled (at most 240 calls). The old fixed 60 calls may never
   reach the 256Mi limit: in the twin, Ours goes from 4 to 8 copies as soon as a worker is Ready, at 60 req/s
   (SIMULATION).
4. The instance role cannot stop an instance, so the in-cluster stop-node would have failed. The new
   `pilot_aws.sh apply-faults` adds only `ec2:StopInstances` on `capstone-workers` instances, and `remove` deletes it.
   Without it the stop-node pair is skipped with a reason (checked by an EC2 `DryRun` call at the start of the phase).
5. `pilot_finish.sh collect` read only the last 60 ASG activities; the final day has ~50. It now reads 300.
6. The Job's deadline now includes the fault phase. Its RBAC can read `web-blocklist`, for the auto-expiry check.

**Not dry-runnable offline:** real pod and node timings, the AWS calls, the real reserved-day traffic. A short
in-cluster test covers the first two (section 3, optional).

No decision code changed: `agents/`, `core/`, `ml/` and the candidate settings are untouched. The driver runs from the
`pilot-code` ConfigMap, so **no new image** is needed. The loop keeps the frozen image.

## 1. Timeline (start at 03:00:00Z; every row moves with the start)

| run | W (c only) | D start | tail end |
|---|---|---|---|
| a@r1 | – | 03:10 [08:40] | 04:30 [10:00] |
| b@r1 | – | 04:35 [10:05] | 05:55 [11:25] |
| c@r1 | 06:00 | 07:00 [12:30] | 08:20 [13:50] |
| c@r2 | 08:25 | 09:25 [14:55] | 10:45 [16:15] |
| b@r2 | – | 10:50 [16:20] | 12:10 [17:40] |
| a@r2 | – | 12:15 [17:45] | 13:35 [19:05] |
| b@r3 | – | 13:40 [19:10] | 15:00 [20:30] |
| c@r3 | 15:05 | 16:05 [21:35] | 17:25 [22:55] |
| a@r3 | – | 17:30 [23:00] | 18:50 [00:20] |
| fault phase | | 18:50 → ~21:22 typical, deadline `FAULT_END_UTC` 21:25 [02:55] | |
| safe state + teardown Job | | → ~21:35 | |
| collect, report, verify, `pilot_aws.sh remove` | | → ~22:15 (window ends 22:30 [04:00]) | |

The fault phase takes 152 min typically: setup 5, warm-up 5, then 8 slots of 2 min baseline + 10 min observe + reset
+ 3 min check, plus 2 × ~5 min for the worker replacements.

## 2. Before 11-27 (11-26, after val1)

1. val1: `RUN=val1 ./experiments/pilot_finish.sh status`, then `collect`, then `report`.
2. Apply the fixed rule: `.venv/bin/python -m experiments.final_select experiments/results/pilot_val1`. This writes
   `final_selection.json`. Commit it before anything else.
3. Freeze (protocol section 7): `final_freeze.json` and the tag. The trace's sha256 is added on 11-27, when it is
   built. The builder commit is frozen now.
4. Set the chosen settings on the loop and keep `loop_location none`. The driver sets the c settings itself for each
   run (`loop_configure`).

## 3. Optional short in-cluster test (needs a go; AWS: ASG 0 → 2 → 0, ~1 h, ~$0.20 [E])

This checks the new code paths for real. It replays no reserved day: it uses the dry-run trace in `/tmp` (substitute
days).

```
.venv/bin/python experiments/traces/build_final_trace.py --dry-run /tmp/final_dry.json
./experiments/pilot.sh setup                                                     # [AWS] ASG 0 -> 2
METHODS=a@r1,c1@r2 SKIP_W=a,b TAIL_S=1200 TRACE_FILE=/tmp/final_dry.json FAULTS=1 TEARDOWN=1 \
  ./experiments/pilot.sh start finaltest --test          # 4+8+2 min per run; 4 fault slots without stop-node (~23 min)
```

Pass when:
- two `start_state ok: true` events;
- the `locust` trace_start of `c1@r2` is 10800 s earlier than its W start;
- 4 slots, each ending in `fault_recovered` or `fault_not_recovered`, with no `fault_slot_error` and no `fault_contaminated`;
- `fault_phase_end`, then the teardown Job, then ASG 0.

## 4. 11-27, 02:30Z [08:00]: preparation (in order)

| # | command | check | if it fails |
|---|---|---|---|
| 1 | the read-only budget read of the pre-flight (`describe-budgets`), then recompute protocol section 11 | show the estimate vs the remaining credit to the user | no go → stop |
| 2 | **download** (user's go: Wikimedia API, 1 file, ~20 KB): `.venv/bin/python experiments/traces/build_final_trace.py download` | prints 170 hourly items (11-13 23:00 .. 11-21 00:00) | retry once after 1 min. If the API is down: stop. No substitute days in a final run |
| 3 | `.venv/bin/python experiments/traces/build_final_trace.py` | `2160 steps … max <= cap 330: True`; refuses on any missing hour | missing hours: stop and tell the user (do not interpolate) |
| 4 | `.venv/bin/python -m pytest -q tests/test_night3_trace.py tests/test_final_dryrun.py tests/test_pilot_driver.py` | all pass | stop |
| 5 | `sha256sum experiments/traces/final_trace.json` → `final_freeze.json`; commit the trace + raw file | – | – |
| 6 | `./scripts/pilot_aws.sh show` | `capstone-pilot-asg` present, detailed monitoring `enabled` | missing → **[AWS]** `./scripts/pilot_aws.sh apply` |
| 7 | **[AWS]** `./scripts/pilot_aws.sh apply-faults` | prints `applied: capstone-pilot-faults` | if declined: the stop-node pair is skipped (reported) |
| 8 | `RUN=final ./experiments/pilot_finish.sh precheck` | ASG 0, server only, web v1.1 × 3, Locust/cycler 0, no HPA, no scaling policy, loop `none`, no pending actions | fix that one item, re-run |
| 9 | test pull with `dockerhub-pull`, the same check as before the rollout | pull OK | token expired → stop, tell the user |
| 10 | `kubectl -n ai-manager get deploy ai-manager-loop -o jsonpath='{.spec.template.spec.containers[0].image}'` | the frozen image | – |
| 11 | **[AWS]** `./experiments/pilot.sh setup` (ASG 0 → 2) | load generator Ready, `asg 2 2` | retry once. Then stop and tear down (`pilot_finish.sh teardown`) |

## 5. 11-27, 03:00Z [08:30]: start (one Job does everything)

```
METHODS=$(./experiments/pilot.sh final-methods) SKIP_W=a,b TAIL_S=1200 \
TRACE_FILE=experiments/traces/final_trace.json FAULTS=1 FAULT_END_UTC=2026-11-27T21:25:00Z \
  ./experiments/pilot.sh start final
```

The output must say:
- `methods a@r1,b@r1,<c>@r1,<c>@r2,b@r2,a@r2,b@r3,<c>@r3,a@r3`;
- `faults 1`;
- planned end 21:25Z, then teardown.

**Earlier start (decided 2026-11-26, user):** nothing depends on the time of day (traces are in compressed time
from each run's own TRACE_START), so the run may start as soon as the short test is clean. Then omit
`FAULT_END_UTC`: pilot.sh sets the fault deadline to the end of the runs + the expected phase length (`faultcmp.py typical`, 9120 s) + 1200 s (2 h 52; was a fixed 9300 s until 2026-11-27).

If the start is late, keep `FAULT_END_UTC=21:25Z`. The driver then shortens the fault phase (the stop-node pair is
dropped first), and no run is dropped.

**Status** (read-only, any time): `./experiments/pilot.sh status final`.

| when | expect |
|---|---|
| each D start (+10 s) | `start_state` with `ok: true` and `phase D`; web `3/3`; ASG `1 1` (2 listed for ~1 min after a c boundary) |
| a / b D | `tt_on` (+ `hpa_on` for b); loop `none` |
| c W | web 8, ASG `2 2`, loop `none` (idle, autonomous configured) |
| c D / tail | loop `cluster`; agent actions in the log |
| each run end | `phase_end`, `locust_log_saved` |
| faults | `fault_slot_start` / `fault_recovered` or `fault_not_recovered` every ~16 min; no `fault_slot_error` |
| ~21:35 | `driver_end finished`, teardown Job `succeeded=1`, ASG `0 0` |

## 6. Failure rules (decided 2026-11-26, before any final run)

There is no slack for a re-run (protocol section 4). A failed run is reported as failed with its reason, and its
method's mean ± sd uses the remaining repeats (n is stated). Time is recovered from the fault phase, never from a run.

| situation | rule |
|---|---|
| `start_state ok: false` after the driver's one repair | The run goes on (the schedule is absolute). It is reported as **failed: start state** and excluded from the means. |
| A run's D + tail has > 5 min of missing samples (Prometheus down), or the loop is down > 5 min during c's D | Reported as **failed: data / loop**, excluded. The Job goes on. |
| Locust pod restarts | Nothing to do: it resumes at the absolute TRACE_START. The gap is listed. |
| A method cannot get capacity (InsufficientInstanceCapacity, slow launch) | That is the method's outcome: measured and kept. |
| The driver Job ends early (`driver_end error` or sigterm) | Its finally block runs the safe state and the teardown Job (ASG → 0). The run in progress is **failed: driver**. If the remaining runs plus 20 min fit before 21:25Z: **[AWS]** `pilot.sh setup`, then `pilot.sh start final2` with `METHODS=` the remaining entries (same order, same `FAULT_END_UTC`). Otherwise only the fault phase (`METHODS=none`). Nothing is repeated. |
| A fault slot errors or is skipped | Recorded. The phase goes on. Reported as "not run: <reason>". No re-run. |
| stop-node: the replacement worker is not Ready within 10 min | The reset waits, then the slot is recorded unhealthy. The next slot still runs. The teardown removes every worker anyway. |
| The Job is still running at 21:45Z | `./experiments/pilot.sh safe-stop final`, then verify ASG 0. |
| ASG not 0 after the teardown Job | `RUN=final ./experiments/pilot_finish.sh teardown`, then `verify`. |
| Cost: the budget's actual spend moves > $5 above the estimate | Stop after the current run (safe-stop) and tell the user. |
| Laptop offline / IP changed | Nothing: the run is in-cluster. For status only: `./setup.sh network --range24 --add` (the user's own range). |

## 7. After the Job (~21:35Z)

```
RUN=final ./experiments/pilot_finish.sh status            # FINISHED
RUN=final ./experiments/pilot_finish.sh collect           # S3 + Prometheus export + ASG activities (300) + DB rows
RUN=final ./experiments/pilot_finish.sh report            # per run: D and D + tail
.venv/bin/python -m experiments.final_stats experiments/results/pilot_final      # means, CIs, paired diffs, faults
.venv/bin/python scripts/make_figures.py
RUN=final ./experiments/pilot_finish.sh verify            # ASG 0, no HPA, no scaling policy
./scripts/pilot_aws.sh remove                             # [AWS] both inline policies + detailed monitoring off
```

Then check the block auto-expiry: `fault_phase_end.active_blocks` must be `{}`. Ours' 30-min block of 198.51.100.77
(slot 2) expires by itself during slots 3–5. Commit the results directory (new files only).
