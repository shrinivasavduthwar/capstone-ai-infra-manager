# Collection run data-quality report

Source: `ml/data/collection_night2.csv` (Prometheus query_range, 15 s steps). All numbers are measured.

## Size and gaps

- Time range: 2026-11-15T17:24:42+00:00 to 2026-11-16T04:24:42+00:00 (11.00 h)
- Rows: 2641 (expected 2641 timestamps; 0 missing)
- Excluded pause windows: none
- Gaps longer than 15 s: 0
- Empty cells: none

## Load shapes (Locust segments)

| # | start (UTC) | shape | planned min | actual min | strength |
|---|---|---|---|---|---|
| 1 | 11-15 17:24:38 | ramp (normal) | 33 | 33.0 | 0.71 |
| 2 | 11-15 17:57:39 | spike (overload) | 15 | 15.0 | 0.69 |
| 3 | 11-15 18:12:39 | ramp (normal) | 33 | 33.0 | 0.93 |
| 4 | 11-15 18:45:38 | spikes (overload) | 24 | 24.0 | 0.99 |
| 5 | 11-15 19:09:39 | wave (normal) | 25 | 25.0 | 0.65 |
| 6 | 11-15 19:34:39 | spike (overload) | 15 | 15.0 | 0.96 |
| 7 | 11-15 19:49:39 | steady (normal) | 31 | 31.0 | 0.59 |
| 8 | 11-15 20:20:39 | spikes (overload) | 24 | 24.0 | 1.0 |
| 9 | 11-15 20:44:39 | wave (normal) | 28 | 28.0 | 0.82 |
| 10 | 11-15 21:12:39 | ramp (overload) | 25 | 25.0 | 0.65 |
| 11 | 11-15 21:37:39 | steady (normal) | 24 | 24.0 | 0.61 |
| 12 | 11-15 22:01:39 | spike (overload) | 15 | 15.0 | 0.71 |
| 13 | 11-15 22:16:39 | wave (normal) | 30 | 30.0 | 0.66 |
| 14 | 11-15 22:46:38 | spike (overload) | 15 | 15.0 | 0.73 |
| 15 | 11-15 23:01:39 | steady (normal) | 29 | 29.0 | 0.54 |
| 16 | 11-15 23:30:39 | spike (overload) | 15 | 15.0 | 0.69 |
| 17 | 11-15 23:45:39 | wave (normal) | 27 | 27.0 | 0.62 |
| 18 | 11-16 00:12:39 | wave (overload) | 20 | 20.0 | 0.84 |
| 19 | 11-16 00:32:38 | ramp (normal) | 27 | 27.0 | 0.81 |
| 20 | 11-16 00:59:38 | wave (overload) | 20 | 20.0 | 0.66 |
| 21 | 11-16 01:19:39 | wave (normal) | 31 | 31.0 | 0.74 |
| 22 | 11-16 01:50:39 | plateau (overload) | 25 | 25.0 | 0.83 |
| 23 | 11-16 02:15:39 | ramp (normal) | 26 | 26.0 | 0.59 |
| 24 | 11-16 02:41:39 | ramp (overload) | 25 | 25.0 | 0.67 |
| 25 | 11-16 03:06:39 | steady (normal) | 28 | 28.0 | 0.91 |
| 26 | 11-16 03:34:39 | ramp (overload) | 25 | 25.0 | 0.71 |
| 27 | 11-16 03:59:39 | steady (normal) | 25 | 25.0 | 0.58 |

| shape | segments | minutes | share |
|---|---|---|---|
| ramp | 7 | 194.0 | 29% |
| spike | 5 | 75.0 | 11% |
| spikes | 2 | 48.0 | 7% |
| wave | 7 | 181.0 | 27% |
| steady | 5 | 137.0 | 21% |
| plateau | 1 | 25.0 | 4% |

| kind | minutes | share |
|---|---|---|
| normal | 397.0 | 60% |
| overload | 263.0 | 40% |

## Locust requests and failures

- Requests: 3681640, failures: 165 (0.00%); minutes with failures: 14 of 659
- Failure types: ConnectTimeoutError=133, ConnectionRefusedError=28, ConnectionResetError=2, OSError=2

## Time at each replica count (deployment spec)

| replicas | minutes | share |
|---|---|---|
| 2 | 142.8 | 22% |
| 3 | 128.0 | 19% |
| 4 | 116.2 | 18% |
| 5 | 143.5 | 22% |
| 6 | 129.8 | 20% |

## Value ranges

| signal | min | median | p95 | max |
|---|---|---|---|---|
| cpu_cores (cores) | 0.012 | 0.969 | 1.796 | 1.853 |
| cpu_util (x request) | 0.020 | 1.430 | 2.401 | 2.808 |
| request_rate (req/s) | 0.156 | 61.156 | 300.769 | 333.444 |
| p95_latency (s) | 0.072 | 0.127 | 0.645 | 1.831 |
| node_cpu_busy (fraction) | 0.074 | 0.587 | 0.999 | 1.000 |

- Samples with p95 > 300 ms (SLA): 446 of 2641 = 6690 s (111.5 min, 16.9% of the run)
- p95 distribution: p50=0.127 s, p90=0.453 s, p95=0.645 s, p99=1.486 s, max=1.831 s
- p95 histogram (s): [0-0.15): 1816, [0.15-0.2): 251, [0.2-0.3): 128, [0.3-0.5): 287, [0.5-1): 79, [1-2): 80, [2-inf): 0

| replicas | max p95 (s) | median p95 (s) | SLA violation seconds |
|---|---|---|---|
| 2 | 1.831 | 0.148 | 1545 |
| 3 | 1.419 | 0.133 | 1170 |
| 4 | 0.460 | 0.120 | 465 |
| 5 | 0.659 | 0.112 | 1155 |
| 6 | 0.740 | 0.128 | 2355 |
- p95 is capped at 5 s: the app's largest finite histogram bucket is 5 s, so histogram_quantile returns 5.0 whenever more than 5% of requests took longer. Samples at the cap: 0 (true p95 there is >= 5 s, unknown).
- Container restarts: 0 new restarts during the run (sum of counter increases; highest summed counter 0)

## Flags

- none
