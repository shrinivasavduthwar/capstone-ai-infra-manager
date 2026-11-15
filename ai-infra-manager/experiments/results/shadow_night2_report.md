# Shadow run: agent loop in recommend mode

Source: `experiments/results/shadow_night2.jsonl` (121 passes, 18:01:36Z to 19:01:32Z). Nothing was executed: every non-wait decision was stored as a recommendation.

## Outcome counts

| decision | passes |
|---|---|
| wait {} | 90 |
| scale_pods {"replicas": 4} | 29 |
| scale_pods {"replicas": 3} | 2 |

Action statuses: {'none (wait)': 90, 'recommended': 31}

## Timeline

| time (UTC) | load segment | req/s | p95 | pods (spec/avail) | decision |
|---|---|---|---|---|---|
| 18:01:36 | overload spike 0.69 | 61.5 | 150 ms | 2/2 | wait  |
| 18:02:02 | overload spike 0.69 | 61.4 | 150 ms | 2/2 | wait  |
| 18:02:32 | overload spike 0.69 | 62.0 | 151 ms | 2/2 | wait  |
| 18:03:02 | overload spike 0.69 | 61.8 | 149 ms | 2/2 | wait  |
| 18:03:32 | overload spike 0.69 | 60.4 | 146 ms | 2/2 | wait  |
| 18:04:03 | overload spike 0.69 | 75.5 | 403 ms | 2/2 | scale_pods {'replicas': 3} |
| 18:04:33 | overload spike 0.69 | 132.4 | 1419 ms | 2/0 | scale_pods {'replicas': 4} |
| 18:05:03 | overload spike 0.69 | 144.8 | 1486 ms | 2/0 | scale_pods {'replicas': 4} |
| 18:05:33 | overload spike 0.69 | 143.0 | 1564 ms | 2/0 | scale_pods {'replicas': 4} |
| 18:06:03 | overload spike 0.69 | 143.7 | 1482 ms | 2/0 | scale_pods {'replicas': 4} |
| 18:06:33 | overload spike 0.69 | 146.5 | 1484 ms | 2/0 | scale_pods {'replicas': 4} |
| 18:07:02 | overload spike 0.69 | 141.2 | 1457 ms | 2/2 | scale_pods {'replicas': 4} |
| 18:07:33 | overload spike 0.69 | 99.7 | 1191 ms | 2/2 | scale_pods {'replicas': 3} |
| 18:08:02 | overload spike 0.69 | 61.3 | 167 ms | 2/2 | wait  |
| 18:08:33 | overload spike 0.69 | 59.3 | 159 ms | 2/2 | wait  |
| 18:09:02 | overload spike 0.69 | 60.2 | 148 ms | 2/2 | wait  |
| 18:09:33 | overload spike 0.69 | 60.0 | 148 ms | 2/2 | wait  |
| 18:10:03 | overload spike 0.69 | 60.4 | 149 ms | 2/2 | wait  |
| 18:10:34 | overload spike 0.69 | 61.0 | 158 ms | 2/2 | wait  |
| 18:11:02 | overload spike 0.69 | 61.4 | 157 ms | 2/2 | wait  |
| 18:11:32 | overload spike 0.69 | 61.6 | 154 ms | 2/2 | wait  |
| 18:12:02 | overload spike 0.69 | 61.4 | 148 ms | 2/2 | wait  |
| 18:12:32 | overload spike 0.69 | 61.3 | 151 ms | 2/2 | wait  |
| 18:13:02 | normal ramp 0.93 | 50.2 | 152 ms | 2/2 | wait  |
| 18:13:32 | normal ramp 0.93 | 19.0 | 131 ms | 2/2 | wait  |
| 18:14:03 | normal ramp 0.93 | 14.9 | 107 ms | 2/2 | wait  |
| 18:14:33 | normal ramp 0.93 | 14.2 | 114 ms | 2/2 | wait  |
| 18:15:02 | normal ramp 0.93 | 16.1 | 114 ms | 2/2 | wait  |
| 18:15:32 | normal ramp 0.93 | 18.5 | 118 ms | 2/2 | wait  |
| 18:16:03 | normal ramp 0.93 | 20.1 | 113 ms | 2/2 | wait  |
| 18:16:32 | normal ramp 0.93 | 21.6 | 118 ms | 2/2 | wait  |
| 18:17:03 | normal ramp 0.93 | 22.9 | 120 ms | 2/2 | wait  |
| 18:17:33 | normal ramp 0.93 | 23.5 | 117 ms | 2/2 | wait  |
| 18:18:02 | normal ramp 0.93 | 25.8 | 109 ms | 2/2 | wait  |
| 18:18:32 | normal ramp 0.93 | 29.3 | 121 ms | 2/2 | wait  |
| 18:19:02 | normal ramp 0.93 | 30.6 | 127 ms | 2/2 | wait  |
| 18:19:32 | normal ramp 0.93 | 30.4 | 118 ms | 2/2 | wait  |
| 18:20:03 | normal ramp 0.93 | 30.7 | 120 ms | 2/2 | wait  |
| 18:20:33 | normal ramp 0.93 | 31.6 | 118 ms | 2/2 | wait  |
| 18:21:02 | normal ramp 0.93 | 33.0 | 128 ms | 2/2 | wait  |
| 18:21:32 | normal ramp 0.93 | 34.1 | 130 ms | 2/2 | wait  |
| 18:22:02 | normal ramp 0.93 | 36.8 | 134 ms | 2/2 | wait  |
| 18:22:33 | normal ramp 0.93 | 39.9 | 136 ms | 2/2 | wait  |
| 18:23:03 | normal ramp 0.93 | 40.6 | 132 ms | 2/2 | wait  |
| 18:23:32 | normal ramp 0.93 | 40.2 | 131 ms | 2/2 | wait  |
| 18:24:02 | normal ramp 0.93 | 42.7 | 135 ms | 2/2 | wait  |
| 18:24:32 | normal ramp 0.93 | 44.7 | 136 ms | 2/2 | wait  |
| 18:25:02 | normal ramp 0.93 | 45.6 | 136 ms | 2/2 | wait  |
| 18:25:33 | normal ramp 0.93 | 45.5 | 137 ms | 2/2 | wait  |
| 18:26:04 | normal ramp 0.93 | 47.5 | 142 ms | 2/2 | wait  |
| 18:26:32 | normal ramp 0.93 | 50.7 | 145 ms | 2/2 | wait  |
| 18:27:02 | normal ramp 0.93 | 51.9 | 143 ms | 2/2 | wait  |
| 18:27:33 | normal ramp 0.93 | 53.5 | 141 ms | 2/2 | wait  |
| 18:28:03 | normal ramp 0.93 | 53.8 | 143 ms | 2/2 | wait  |
| 18:28:33 | normal ramp 0.93 | 54.1 | 146 ms | 2/2 | wait  |
| 18:29:03 | normal ramp 0.93 | 55.0 | 146 ms | 2/2 | wait  |
| 18:29:32 | normal ramp 0.93 | 56.4 | 143 ms | 2/2 | wait  |
| 18:30:02 | normal ramp 0.93 | 58.2 | 141 ms | 2/2 | wait  |
| 18:30:32 | normal ramp 0.93 | 59.6 | 144 ms | 2/2 | wait  |
| 18:31:03 | normal ramp 0.93 | 60.9 | 155 ms | 2/2 | wait  |
| 18:31:33 | normal ramp 0.93 | 62.8 | 156 ms | 2/2 | wait  |
| 18:32:02 | normal ramp 0.93 | 65.0 | 155 ms | 2/2 | wait  |
| 18:32:32 | normal ramp 0.93 | 65.7 | 164 ms | 2/2 | wait  |
| 18:33:02 | normal ramp 0.93 | 66.8 | 166 ms | 2/2 | wait  |
| 18:33:32 | normal ramp 0.93 | 67.8 | 155 ms | 3/3 | wait  |
| 18:34:02 | normal ramp 0.93 | 70.1 | 172 ms | 3/3 | wait  |
| 18:34:33 | normal ramp 0.93 | 72.9 | 169 ms | 3/3 | wait  |
| 18:35:03 | normal ramp 0.93 | 74.8 | 176 ms | 3/3 | wait  |
| 18:35:32 | normal ramp 0.93 | 75.7 | 181 ms | 3/3 | wait  |
| 18:36:02 | normal ramp 0.93 | 76.6 | 191 ms | 3/3 | wait  |
| 18:36:32 | normal ramp 0.93 | 77.8 | 192 ms | 3/3 | wait  |
| 18:37:02 | normal ramp 0.93 | 79.5 | 182 ms | 3/3 | wait  |
| 18:37:33 | normal ramp 0.93 | 80.1 | 186 ms | 3/3 | wait  |
| 18:38:02 | normal ramp 0.93 | 81.1 | 178 ms | 3/3 | wait  |
| 18:38:32 | normal ramp 0.93 | 81.2 | 193 ms | 3/3 | wait  |
| 18:39:02 | normal ramp 0.93 | 82.2 | 208 ms | 3/3 | wait  |
| 18:39:33 | normal ramp 0.93 | 85.3 | 207 ms | 3/3 | wait  |
| 18:40:03 | normal ramp 0.93 | 87.5 | 190 ms | 3/3 | wait  |
| 18:40:33 | normal ramp 0.93 | 87.3 | 188 ms | 3/3 | wait  |
| 18:41:02 | normal ramp 0.93 | 88.6 | 190 ms | 3/3 | wait  |
| 18:41:32 | normal ramp 0.93 | 91.2 | 194 ms | 3/3 | wait  |
| 18:42:02 | normal ramp 0.93 | 92.3 | 196 ms | 3/3 | wait  |
| 18:42:32 | normal ramp 0.93 | 92.9 | 193 ms | 3/3 | wait  |
| 18:43:03 | normal ramp 0.93 | 94.5 | 194 ms | 3/3 | wait  |
| 18:43:32 | normal ramp 0.93 | 93.4 | 186 ms | 3/3 | wait  |
| 18:44:03 | normal ramp 0.93 | 95.0 | 198 ms | 3/3 | wait  |
| 18:44:33 | normal ramp 0.93 | 99.2 | 194 ms | 3/3 | wait  |
| 18:45:02 | normal ramp 0.93 | 100.2 | 200 ms | 3/3 | wait  |
| 18:45:32 | normal ramp 0.93 | 101.2 | 197 ms | 3/3 | wait  |
| 18:46:02 | overload spikes 0.99 | 117.6 | 296 ms | 3/3 | wait  |
| 18:46:32 | overload spikes 0.99 | 188.2 | 1295 ms | 3/0 | scale_pods {'replicas': 4} |
| 18:47:02 | overload spikes 0.99 | 214.5 | 1418 ms | 3/1 | scale_pods {'replicas': 4} |
| 18:47:32 | overload spikes 0.99 | 219.5 | 1415 ms | 3/1 | scale_pods {'replicas': 4} |
| 18:48:03 | overload spikes 0.99 | 211.4 | 1386 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:48:32 | overload spikes 0.99 | 176.1 | 1027 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:49:03 | overload spikes 0.99 | 151.6 | 232 ms | 3/3 | wait  |
| 18:49:32 | overload spikes 0.99 | 152.6 | 236 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:50:03 | overload spikes 0.99 | 154.0 | 240 ms | 3/3 | wait  |
| 18:50:33 | overload spikes 0.99 | 154.6 | 241 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:51:02 | overload spikes 0.99 | 153.8 | 248 ms | 3/3 | wait  |
| 18:51:33 | overload spikes 0.99 | 152.9 | 246 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:52:02 | overload spikes 0.99 | 164.9 | 369 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:52:33 | overload spikes 0.99 | 206.9 | 1191 ms | 3/0 | scale_pods {'replicas': 4} |
| 18:53:02 | overload spikes 0.99 | 213.4 | 1390 ms | 3/0 | scale_pods {'replicas': 4} |
| 18:53:32 | overload spikes 0.99 | 218.8 | 1350 ms | 3/0 | scale_pods {'replicas': 4} |
| 18:54:02 | overload spikes 0.99 | 212.4 | 1367 ms | 3/2 | scale_pods {'replicas': 4} |
| 18:54:32 | overload spikes 0.99 | 176.6 | 1075 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:55:03 | overload spikes 0.99 | 154.9 | 252 ms | 3/3 | wait  |
| 18:55:33 | overload spikes 0.99 | 154.7 | 252 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:56:02 | overload spikes 0.99 | 154.1 | 259 ms | 3/3 | wait  |
| 18:56:33 | overload spikes 0.99 | 154.0 | 252 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:57:02 | overload spikes 0.99 | 153.5 | 263 ms | 3/3 | wait  |
| 18:57:32 | overload spikes 0.99 | 154.4 | 268 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:58:02 | overload spikes 0.99 | 167.0 | 430 ms | 3/3 | scale_pods {'replicas': 4} |
| 18:58:33 | overload spikes 0.99 | 207.1 | 1220 ms | 3/0 | scale_pods {'replicas': 4} |
| 18:59:02 | overload spikes 0.99 | 218.2 | 1363 ms | 3/0 | scale_pods {'replicas': 4} |
| 18:59:32 | overload spikes 0.99 | 214.6 | 1388 ms | 3/0 | scale_pods {'replicas': 4} |
| 19:00:03 | overload spikes 0.99 | 211.9 | 1361 ms | 3/3 | scale_pods {'replicas': 4} |
| 19:00:33 | overload spikes 0.99 | 183.1 | 938 ms | 3/3 | scale_pods {'replicas': 4} |
| 19:01:03 | overload spikes 0.99 | 153.7 | 265 ms | 6/6 | wait  |
| 19:01:32 | overload spikes 0.99 | 151.7 | 265 ms | 6/6 | wait  |

Passes with collector errors: 0
