# Night 3 traffic trace

- **Source:** Wikimedia Analytics Pageviews API (official REST API), hourly aggregate page views of
  German Wikipedia: project `de.wikipedia`, access `all-access`, agent `user`, 2026-11-02 00:00 to
  2026-11-15 23:00 UTC (336 hours, no gaps).
  `https://wikimedia.org/api/rest_v1/metrics/pageviews/aggregate/de.wikipedia/all-access/user/hourly/2026110200/2026111523`
  Downloaded 2026-11-18 with a generic User-Agent; raw response:
  `wikimedia_de_hourly_2026-11-02_2026-11-15.json`.
- **Licence:** Wikimedia pageview data is published under **CC0 1.0** (public domain dedication).
- **Why this window:** after the end of daylight saving time (2026-10-25), so the daily curve in UTC
  does not shift by an hour. Every day peaks at 20:00 UTC (21:00 local), trough at 02-03 UTC,
  peak/trough about 9-12x.
- **Night 4 (unseen days):** `wikimedia_de_hourly_2026-10-12T23_2026-10-24T22.json` (288 hours,
  no gaps; `.../hourly/2026101223/2026102422`, CC0, downloaded 2026-11-18) -> `night4_trace.json`,
  days 2026-10-13..24. October is CEST (UTC+2), so each day starts at 23:00 UTC the evening
  before: every day then peaks at frame hour 20 and bottoms at 3, as the November days do.
  Same rules as Night 3, noise seed 4: offered 19.5-282.4 req/s, daily means 116-139, 5.37 M
  requests. **Reserved for the final experiments (Day 8): 2026-11-14..21** (see CLAUDE.md "Trace day allocation").
- **Replay:** `build_trace.py night3|night4` -> `night3_trace.json` / `night4_trace.json`: the 12 different real days
  2026-11-02..11-13, each compressed to 60 min (1 trace hour = 2.5 real minutes), PCHIP-interpolated,
  scaled (one factor) so the largest base is <= 270 req/s and base + flash sale <= 290 req/s, a
  "flash sale" of +90 req/s at 12:30 trace time every day (30 s up, 90 s hold, 30 s down), smooth
  seeded noise (AR(1), sd 3 %). Result: max 302.2 req/s (Saturday flash sale), weekday maxima
  222-254, night troughs 17-22 req/s, 5.13 M requests in 12 h.
- `night3_trace.json` is the ground-truth OFFERED load (evaluation only). Locust also logs it
  (`"event": "target"`, one line per 15 s). The agents never read it.
