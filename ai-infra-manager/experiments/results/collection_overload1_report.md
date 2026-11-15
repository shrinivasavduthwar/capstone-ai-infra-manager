# Collection run data-quality report

Source: `ml/data/collection_overload1.csv` (Prometheus query_range, 15 s steps). All numbers are measured.

## Size and gaps

- Time range: 2026-11-15T12:45:00+00:00 to 2026-11-15T15:15:00+00:00 (2.50 h)
- Rows: 601 (expected 601 timestamps; 0 missing)
- Excluded pause windows: none
- Gaps longer than 15 s: 0
- Empty cells: cpu_cores=6, cpu_util=6, memory_bytes=7, request_rate=17, p95_latency=17

## Load shapes (Locust segments)

| # | start (UTC) | shape | planned min | actual min | strength |
|---|---|---|---|---|---|
| 1 | 11-15 12:44:56 | wave | 14 | 14.0 | 0.76 |
| 2 | 11-15 12:58:57 | ramp | 12 | 12.0 | 0.82 |
| 3 | 11-15 13:10:57 | spikes | 19 | 19.0 | 0.77 |
| 4 | 11-15 13:29:58 | wave | 20 | 20.0 | 0.79 |
| 5 | 11-15 13:49:59 | wave | 14 | 14.0 | 0.97 |
| 6 | 11-15 14:03:59 | ramp | 25 | 25.0 | 0.88 |
| 7 | 11-15 14:28:59 | steady | 22 | 22.0 | 0.82 |
| 8 | 11-15 14:51:00 | wave | 21 | 21.0 | 0.84 |
| 9 | 11-15 15:12:00 | wave | 11 | 3.1 (cut by halt) | 0.64 |

| shape | segments | minutes | share |
|---|---|---|---|
| spikes | 1 | 19.0 | 13% |
| ramp | 2 | 37.0 | 25% |
| wave | 5 | 72.2 | 48% |
| steady | 1 | 22.0 | 15% |

## Time at each replica count (deployment spec)

| replicas | minutes | share |
|---|---|---|
| 2 | 34.2 | 23% |
| 3 | 33.0 | 22% |
| 4 | 32.5 | 22% |
| 5 | 26.8 | 18% |
| 6 | 23.8 | 16% |

## Value ranges

| signal | min | median | p95 | max |
|---|---|---|---|---|
| cpu_cores (cores) | 0.002 | 1.339 | 1.811 | 1.828 |
| cpu_util (x request) | 0.004 | 1.547 | 2.483 | 3.584 |
| request_rate (req/s) | 0.238 | 135.211 | 286.061 | 303.835 |
| p95_latency (s) | 0.066 | 0.412 | 4.755 | 5.000 |
| node_cpu_busy (fraction) | 0.074 | 0.793 | 0.999 | 1.000 |

- Samples with p95 > 300 ms (SLA): 343 of 584 = 5145 s (85.8 min, 58.7% of the run)
- p95 distribution: p50=0.412 s, p90=2.765 s, p95=4.755 s, p99=5.000 s, max=5.000 s
- p95 histogram (s): [0-0.15): 159, [0.15-0.2): 32, [0.2-0.3): 50, [0.3-0.5): 187, [0.5-1): 66, [1-2): 22, [2-inf): 68

| replicas | max p95 (s) | median p95 (s) | SLA violation seconds |
|---|---|---|---|
| 2 | 5.000 | 0.592 | 1410 |
| 3 | 5.000 | 0.513 | 1095 |
| 4 | 0.816 | 0.424 | 1170 |
| 5 | 0.647 | 0.211 | 735 |
| 6 | 0.544 | 0.317 | 735 |
- p95 is capped at 5 s: the app's largest finite histogram bucket is 5 s, so histogram_quantile returns 5.0 whenever more than 5% of requests took longer. Samples at the cap: 12 (true p95 there is >= 5 s, unknown).
- Container restarts: 58 new restarts during the run (sum of counter increases; highest summed counter 30)

## Flags

- 58 container restarts: check termination reasons before using this data
