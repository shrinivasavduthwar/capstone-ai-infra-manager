# Collection run data-quality report

Source: `ml/data/collection_night1.csv` (Prometheus query_range, 15 s steps). All numbers are measured.

## Size and gaps

- Time range: 2026-11-14T18:59:00+00:00 to 2026-11-15T08:35:30+00:00 (13.61 h)
- Rows: 3231 (expected 3267 timestamps; 36 missing)
- Excluded pause windows: 19:12:22Z-19:21:17Z (535 s)
- Gaps longer than 15 s: 1
  - 19:12:15Z -> 19:21:30Z (555 s) = the excluded pause
- Empty cells: none

## Load shapes (Locust mixed_night segments)

| # | start (UTC) | shape | planned min | actual min | strength |
|---|---|---|---|---|---|
| 1 | 11-14 18:58:58 | steady | 21 | 21.0 | 0.87 |
| 2 | 11-14 19:19:59 | wave | 57 | 57.0 | 0.64 |
| 3 | 11-14 20:16:59 | ramp | 22 | 22.0 | 0.9 |
| 4 | 11-14 20:39:00 | ramp | 28 | 28.0 | 0.75 |
| 5 | 11-14 21:07:01 | ramp | 52 | 52.0 | 0.96 |
| 6 | 11-14 21:59:01 | ramp | 57 | 57.0 | 0.61 |
| 7 | 11-14 22:56:01 | wave | 33 | 33.0 | 0.93 |
| 8 | 11-14 23:29:02 | steady | 35 | 35.0 | 0.7 |
| 9 | 11-15 00:04:02 | steady | 35 | 35.0 | 0.68 |
| 10 | 11-15 00:39:03 | ramp | 48 | 48.0 | 0.78 |
| 11 | 11-15 01:27:03 | ramp | 21 | 21.0 | 0.83 |
| 12 | 11-15 01:48:04 | spike | 47 | 47.0 | 0.8 |
| 13 | 11-15 02:35:04 | wave | 33 | 33.0 | 0.76 |
| 14 | 11-15 03:08:05 | wave | 23 | 23.0 | 0.78 |
| 15 | 11-15 03:31:05 | spike | 48 | 48.0 | 0.54 |
| 16 | 11-15 04:19:05 | wave | 28 | 28.0 | 0.99 |
| 17 | 11-15 04:47:05 | spike | 34 | 34.0 | 0.83 |
| 18 | 11-15 05:21:06 | spike | 58 | 58.0 | 0.9 |
| 19 | 11-15 06:19:07 | wave | 55 | 55.0 | 0.88 |
| 20 | 11-15 07:14:07 | wave | 26 | 26.0 | 0.94 |
| 21 | 11-15 07:40:07 | ramp | 53 | 53.0 | 0.69 |
| 22 | 11-15 08:33:08 | spike | 45 | 2.5 (cut by halt) | 0.97 |

| shape | segments | minutes | share |
|---|---|---|---|
| steady | 3 | 91.0 | 11% |
| ramp | 7 | 281.1 | 34% |
| spike | 5 | 189.5 | 23% |
| wave | 7 | 255.0 | 31% |

## Time at each replica count (deployment spec)

| replicas | minutes | share |
|---|---|---|
| 2 | 138.2 | 17% |
| 3 | 202.5 | 25% |
| 4 | 174.5 | 22% |
| 5 | 160.0 | 20% |
| 6 | 132.5 | 16% |

## Value ranges

| signal | min | median | p95 | max |
|---|---|---|---|---|
| cpu_cores (cores) | 0.052 | 0.391 | 0.754 | 0.913 |
| cpu_util (x request) | 0.052 | 0.489 | 1.296 | 1.848 |
| request_rate (req/s) | 2.178 | 17.111 | 38.711 | 45.978 |
| p95_latency (s) | 0.090 | 0.104 | 0.124 | 0.142 |
| node_cpu_busy (fraction) | 0.092 | 0.291 | 0.499 | 0.779 |

- Samples with p95 > 300 ms (SLA): 0 of 3231 (0.0 min)
- Max p95 by replica count: 2: 0.142 s, 3: 0.128 s, 4: 0.129 s, 5: 0.119 s, 6: 0.124 s
- Container restarts during the run: ['0.0']

## Flags

- no SLA violations at all: the twin never sees latency above 300 ms
