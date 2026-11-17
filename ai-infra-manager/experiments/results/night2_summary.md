# Night 2 (in-cluster mixed_night2) summary

Run: `RUN=night2`, 2026-11-15T17:24:42Z to 2026-11-16T04:24:42Z (11.00 h), web pinned to the server
(m7i-flex.large), Locust + cycler on one worker (c7i-flex.large, ap-south-1a). Collected with
`RUN=night2 ./experiments/finish_overload.sh`. Full data-quality report:
`collection_night2_report.md`; data: `ml/data/collection_night2.csv` (2641 rows, 15 s, 0 gaps).

## Measured

| | value |
|---|---|
| Duration | 11.00 h, 27 segments, normal 397 min (60%) / overload 263 min (40%) |
| Locust requests / failures | 3,681,640 / 165 (0.00%), in 14 of 659 minutes |
| Request rate (median / p95 / max) | 61.2 / 300.8 / 333.4 req/s |
| p95 latency (median / p95 / max) | 0.127 / 0.645 / 1.831 s (0 samples at the 5 s cap) |
| SLA violation (p95 > 300 ms) | 446 of 2641 samples = 6690 s = 111.5 min = **16.9%** of the run |
| Container restarts | **0** |
| Samples with 0 ready (available) web pods | 64 = **960 s** in total, longest run 165 s |
| Samples with available < spec | 99 = 1485 s |

Zero-ready counts: computed from the `replicas` (available) column of `collection_night2.csv`.

## Liveness fix: before / after

| run | liveness probe | restarts | longest time with 0 ready pods |
|---|---|---|---|
| overload1 (2026-11-15) | timeout 1 s, 3 × 10 s (default) | 58 (CrashLoopBackOff) | 255 s |
| night2 (11 h) | timeout 5 s, 6 × 10 s | **0** | 165 s (960 s in total) |

The liveness change stopped the kills. The readiness probe (timeout 1 s, 3 × 5 s) was the
same in both runs: on the saturated, pinned server it still took **all** pods out of the
Service at once during spikes (Locust's ConnectTimeout/ConnectionRefused failures). Both runs
used that old readiness setting; the readiness fix (timeout 3 s) is Day 4 live step 1.

Not comparable directly: overload1 was a step test to saturation, night2 a 60/40 mix with
peaks of 1.0-1.5x server capacity.

## Housekeeping found at collection

- `finish_overload.sh` overwrote `capacity.csv` (overload1's measured table) with night2's
  empty capacity file: its `-s` test passed on a file holding one newline. Fixed (needs a
  header + a data row). The committed overload1 `capacity.csv` must be restored from git.
- `collection_log.csv` had the night2 halt line three times (script run three times); kept one.
