"""Gentle, steady TEST traffic for the dashboard demo (scripts/demo_traffic.sh). Locust, like every other run.

- Only the normal app endpoints of experiments/locustfile.py with the same weights: /work (CPU), /io (disk),
  /payload (network). NEVER /login (no brute-force pattern for the security agent), never /leak or any fault.
- Fixed offered rate: DEMO_RPS users x 1 request/s each (the throughput pacing of the trace runs), capped at
  MAX_RPS = 60 req/s (3 app copies handle ~158 req/s within the SLA, capacity.csv).
- Each user reconnects every 20 requests so every app copy gets traffic (a Service balances connections).
- Fail-safe: from STOP_AT (UTC epoch) on, 0 users. One JSON line per minute: requests / failures sent.
"""
import json
import os
import random
import time

from locust import HttpUser, LoadTestShape, events, task

MAX_RPS = 60
RPS = max(1, min(MAX_RPS, int(os.getenv("DEMO_RPS", "30"))))
STOP_AT = float(os.getenv("STOP_AT", "0"))
RECONNECT_EVERY = 20
SENT = {"requests": 0, "failures": 0}


@events.request.add_listener
def count(exception=None, **_):
    SENT["requests"] += 1
    if exception is not None:
        SENT["failures"] += 1


class DemoUser(HttpUser):
    next_at = None
    done = 0

    def wait_time(self):
        now = time.time()
        self.next_at = now + random.uniform(0, 1) if self.next_at is None else \
            max(self.next_at + random.uniform(0.8, 1.2), now)
        return max(0.0, self.next_at - now)

    def after(self):
        self.done += 1
        if self.done % RECONNECT_EVERY == 0:
            self.client.close()

    @task(6)
    def work(self):
        self.client.get(f"/work?ms={random.randint(20, 80)}", name="/work")
        self.after()

    @task(2)
    def io(self):
        self.client.get(f"/io?kb={random.randint(50, 400)}", name="/io")
        self.after()

    @task(2)
    def payload(self):
        self.client.get(f"/payload?kb={random.randint(20, 300)}", name="/payload")
        self.after()


class Steady(LoadTestShape):
    last_log = 0.0
    stopped = False

    def tick(self):
        now = time.time()
        if now - self.last_log >= 60:
            self.last_log = now
            print(json.dumps({"event": "demo_traffic", "users": 0 if self.stopped else RPS, "target_rps": RPS,
                              "requests_sent": SENT["requests"], "failures": SENT["failures"]}), flush=True)
        if STOP_AT and now >= STOP_AT:
            if not self.stopped:
                self.stopped = True
                print(json.dumps({"event": "stop_at_reached", "stop_at": STOP_AT}), flush=True)
            return 0, 5
        return RPS, 2
