# Collection run data-quality report

Source: `ml/data/collection_night4.csv` (Prometheus query_range, 15 s steps). All numbers are measured.

## Size and gaps

- Time range: 2026-11-18T13:40:51+00:00 to 2026-11-19T01:40:51+00:00 (12.00 h)
- Rows: 2881 (expected 2881 timestamps; 0 missing)
- Excluded pause windows: none
- Gaps longer than 15 s: 0
- Empty cells: none

## Load shapes (Locust segments)

| # | start (UTC) | shape | planned min | actual min | strength |
|---|---|---|---|---|---|
(no segments: not a segment-based run)

## Trace replay (offered load from Locust's target lines)

- Target lines: 2879 (steps 0..2878), compressed days seen: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
- Offered req/s: min 19.5, max 282.4, flash-sale steps: 108

## Locust requests and failures

- Requests: 5369529, failures: 0 (0.00%); minutes with failures: 0 of 720
- Failure types: none

## Time at each replica count (deployment spec)

| replicas | minutes | share |
|---|---|---|
| 8 | 720.2 | 100% |

## Value ranges

| signal | min | median | p95 | max |
|---|---|---|---|---|
| cpu_cores (cores) | 0.458 | 2.338 | 3.105 | 3.380 |
| cpu_util (x request) | 0.286 | 1.462 | 1.941 | 2.113 |
| request_rate (req/s) | 18.800 | 135.666 | 235.708 | 278.776 |
| p95_latency (s) | 0.098 | 0.132 | 0.168 | 0.217 |
| node_cpu_busy (fraction) | 0.161 | 0.687 | 0.871 | 0.929 |

- Samples with p95 > 300 ms (SLA): 0 of 2881 = 0 s (0.0 min, 0.0% of the run)
- p95 distribution: p50=0.132 s, p90=0.151 s, p95=0.168 s, p99=0.189 s, max=0.217 s
- p95 histogram (s): [0-0.15): 2583, [0.15-0.2): 295, [0.2-0.3): 3, [0.3-0.5): 0, [0.5-1): 0, [1-2): 0, [2-inf): 0

| replicas | max p95 (s) | median p95 (s) | SLA violation seconds |
|---|---|---|---|
| 8 | 0.217 | 0.132 | 0 |
- p95 is capped at 5 s: the app's largest finite histogram bucket is 5 s, so histogram_quantile returns 5.0 whenever more than 5% of requests took longer. Samples at the cap: 0 (true p95 there is >= 5 s, unknown).
- Container restarts: 0 new restarts during the run (sum of counter increases; highest summed counter 0)

## Flags

- 1 of 2880 schedule steps have no target line
