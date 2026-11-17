"""Mixed traffic for the target-app.

Users call /work (CPU), /io (disk), /payload (network) and /login (mostly correct
passwords). The number of users over time comes from one LoadTestShape picked by
the LOAD_SHAPE environment variable:

  steady       constant load at the middle level
  ramp         BASE -> PEAK linearly
  spike        BASE with a short burst to PEAK in the middle
  wave         sine wave between BASE and PEAK (20-minute period)
  mixed_night  endless random sequence of the four shapes above, 20-60 min each,
               with random strength and small noise. Seeded (SEED) so a run can be
               reproduced. Every segment change is printed as one JSON line.
  spikes       BASE+30% of the range, with a 2-minute burst to PEAK every 6 minutes
  mixed_overload  like mixed_night but 10-25 min segments, mostly spikes and ramps,
               meant to run with PEAK_USERS above the measured capacity
  trace        Night 3: replay experiments/traces/night3_trace.json (real Wikimedia pageviews,
               compressed days, flash sale) from TRACE_START; WAIT_MODE=throughput makes each user
               send 1 request/s so users = offered req/s; logs a "target" line every 15 s
  step         capacity test: STEP_START users, +STEP_USERS every STEP_SECONDS, up to
               MAX_USERS (then holds). Each step is printed as one JSON line.

Other settings: BASE_USERS (default 5), PEAK_USERS (default 40), SPAWN_RATE (default 2),
SHAPE_MINUTES (single shapes stop after this many minutes, default 30).
RECONNECT_EVERY (default 20): each user closes its keep-alive connection after this many
requests, so the next request opens a new one. A Kubernetes Service balances CONNECTIONS, not
requests: without this, connections opened before new pods exist stay on the old pods
(Day 4 scenario a: 82 % of the traffic stayed on the saturated server). 0 = never reconnect.
"""

import json
import math
import os
import random
import time
from datetime import datetime, timezone

from collections import Counter

from locust import HttpUser, LoadTestShape, between, constant_throughput, events, task

SHAPE = os.getenv("LOAD_SHAPE", "steady")
BASE = int(os.getenv("BASE_USERS", "5"))
PEAK = int(os.getenv("PEAK_USERS", "40"))
SHAPE_SECONDS = int(os.getenv("SHAPE_MINUTES", "30")) * 60
SEED = int(os.getenv("SEED", "42"))
SPAWN_RATE = float(os.getenv("SPAWN_RATE", "2"))   # users started/stopped per second
STEP_START = int(os.getenv("STEP_START", "5"))
STEP_USERS = int(os.getenv("STEP_USERS", "5"))
STEP_SECONDS = int(os.getenv("STEP_SECONDS", "90"))
MAX_USERS = int(os.getenv("MAX_USERS", "200"))
NORMAL_BASE = int(os.getenv("NORMAL_BASE_USERS", "15"))     # mixed_night2 normal segments
NORMAL_PEAK = int(os.getenv("NORMAL_PEAK_USERS", "150"))
NIGHT_MINUTES = float(os.getenv("NIGHT_MINUTES", "660"))
STOP_AT = float(os.getenv("STOP_AT", "0"))     # UTC epoch: from then on 0 users (fail-safe), 0 = off
RECONNECT_EVERY = int(os.getenv("RECONNECT_EVERY", "20"))   # requests per connection, 0 = keep-alive forever
# trace replay (Night 3): offered req/s from a schedule file, users paced at 1 request/s each
TRACE_FILE = os.getenv("TRACE_FILE", "/mnt/locust/trace.json")
TRACE_START = float(os.getenv("TRACE_START", "0"))   # UTC epoch of schedule step 0 (survives pod restarts)
WAIT_MODE = os.getenv("WAIT_MODE", "think")           # think = 0.5-2 s between requests; throughput = 1 req/s per user

DEMO_USERS = [("alice", "alice123"), ("bob", "bob123"), ("carol", "carol123")]
TRAFFIC = {"requests": 0, "failures": 0, "errors": Counter()}


@events.request.add_listener
def count_request(exception=None, **_):
    TRAFFIC["requests"] += 1
    if exception is not None:
        TRAFFIC["failures"] += 1
        TRAFFIC["errors"][type(exception).__name__] += 1


def should_reconnect(requests_done: int, every: int = RECONNECT_EVERY) -> bool:
    """True after every `every`-th request on the current connection (0 = never)."""
    return every > 0 and requests_done > 0 and requests_done % every == 0


class WebUser(HttpUser):
    requests_done = 0
    next_at = None

    def wait_time(self):
        """think: 0.5-2 s between requests (closed loop, as in Nights 1-2).
        throughput: one task (= one request) per second on average, so users = offered req/s and a
        slower server does not reduce the offered load. Random start phase + 0.8-1.2 s gaps:
        Locust spawns users in bursts and constant_throughput keeps their phase, so in the
        night3test run every pod got a synchronised burst each second (p95 ~0.4 s at ~90 req/s
        per node with the nodes 40 % busy). A late user does not catch up with a burst."""
        if WAIT_MODE == "pacing_constant":            # the old behaviour, kept for the local check only
            return constant_throughput(1.0)(self)
        if WAIT_MODE != "throughput":
            return random.uniform(0.5, 2.0)
        now = time.time()
        self.next_at = now + random.uniform(0, 1) if self.next_at is None else \
            max(self.next_at + random.uniform(0.8, 1.2), now)
        return max(0.0, self.next_at - now)

    def done_one(self):
        self.requests_done += 1
        if should_reconnect(self.requests_done):
            self.client.close()          # closes the pooled connection; the next request opens a new one

    @task(6)
    def work(self):
        self.client.get(f"/work?ms={random.randint(20, 80)}", name="/work")
        self.done_one()

    @task(2)
    def io(self):
        self.client.get(f"/io?kb={random.randint(50, 400)}", name="/io")
        self.done_one()

    @task(2)
    def payload(self):
        self.client.get(f"/payload?kb={random.randint(20, 300)}", name="/payload")
        self.done_one()

    @task(1)
    def login(self):
        username, password = random.choice(DEMO_USERS)
        if random.random() < 0.05:          # a few normal typos, not an attack
            password = "typo"
        with self.client.post("/login", json={"username": username, "password": password},
                              name="/login", catch_response=True) as resp:
            if resp.status_code in (200, 401):
                resp.success()               # 401 is an expected answer here
        self.done_one()


# ---------- shapes: each maps (seconds into segment, segment length, strength) -> users ----------

def level(fraction: float, strength: float = 1.0, lo=None, hi=None) -> int:
    """fraction 0..1 between lo and a peak scaled by strength (default range BASE..PEAK)."""
    lo, hi = (BASE if lo is None else lo), (PEAK if hi is None else hi)
    peak = lo + (hi - lo) * strength
    return max(1, round(lo + (peak - lo) * fraction))


def steady(t, length, strength, lo=None, hi=None):
    return level(0.5, strength, lo, hi)


def ramp(t, length, strength, lo=None, hi=None):
    return level(t / length, strength, lo, hi)


def spike(t, length, strength, lo=None, hi=None):
    middle = length / 2
    return level(1.0 if abs(t - middle) < 90 else 0.0, strength, lo, hi)   # 3-minute burst


def wave(t, length, strength, lo=None, hi=None):
    return level(0.5 - 0.5 * math.cos(2 * math.pi * t / 1200), strength, lo, hi)


def spikes(t, length, strength, lo=None, hi=None):
    return level(1.0 if (t % 360) < 120 else 0.3, strength, lo, hi)    # 2-min burst every 6 min


def plateau(t, length, strength, lo=None, hi=None):
    return level(1.0, strength, lo, hi)                     # held at the (strength-scaled) peak


SHAPES = {"steady": steady, "ramp": ramp, "spike": spike, "wave": wave, "spikes": spikes,
          "plateau": plateau}
NIGHT_SHAPES = ["steady", "ramp", "spike", "wave"]
OVERLOAD_SHAPES = ["spikes"] * 3 + ["ramp"] * 2 + ["wave"] * 2 + ["steady"]   # weighted choice

# mixed_night2: fixed quotas, strictly alternating normal / overload, normal first and last,
# so every overload segment (and every spike) is complete. Minutes are for NIGHT_MINUTES=660
# and are scaled proportionally for other lengths (e.g. a 10-minute test run).
NIGHT2_OVERLOAD = ([("spike", 15)] * 5 + [("spikes", 24)] * 2 + [("ramp", 25)] * 3 +
                   [("wave", 20)] * 2 + [("plateau", 25)])          # 13 segments, 263 min
NIGHT2_NORMAL_SHAPES = ["steady", "ramp", "wave"]
NIGHT2_STRENGTH = (0.61, 1.0)   # overload peak = 1.0-1.5x server capacity when PEAK = 1.5x


def night2_schedule(seed, minutes, normal_lo, normal_hi, over_lo, over_hi):
    """List of segments {kind, shape, length (s), strength, lo, hi}; deterministic for a seed."""
    rng = random.Random(seed)
    over = NIGHT2_OVERLOAD[:]
    rng.shuffle(over)
    n_normal = len(over) + 1
    normal_total = 660 - sum(m for _, m in over)                # 397 min at full length
    lengths = [20] * n_normal                                   # 20-40 min each, summing to the total
    for _ in range(normal_total - 20 * n_normal):
        i = rng.choice([j for j in range(n_normal) if lengths[j] < 40])
        lengths[i] += 1
    scale = minutes / 660
    plan = []
    for i in range(n_normal):
        plan.append({"kind": "normal", "shape": rng.choice(NIGHT2_NORMAL_SHAPES),
                     "length": round(lengths[i] * 60 * scale), "strength": round(rng.uniform(0.5, 1.0), 2),
                     "lo": normal_lo, "hi": normal_hi})
        if i < len(over):
            shape, m = over[i]
            plan.append({"kind": "overload", "shape": shape, "length": round(m * 60 * scale),
                         "strength": round(rng.uniform(*NIGHT2_STRENGTH), 2), "lo": over_lo, "hi": over_hi})
    return plan


def log_event(**fields):
    fields["time"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(fields), flush=True)


def load_trace(path=TRACE_FILE):
    with open(path) as f:
        return json.load(f)


def trace_target(trace: dict, seconds: float) -> tuple[float | None, int]:
    """Offered req/s `seconds` after step 0 (linear between the 15 s points); None after the end."""
    step, rps = trace["step_s"], trace["target_rps"]
    k = int(seconds // step)
    if seconds < 0 or k >= len(rps) - 1:
        return (None, k) if k >= len(rps) - 1 else (rps[0], 0)
    frac = (seconds - k * step) / step
    return rps[k] + (rps[k + 1] - rps[k]) * frac, k


class Shape(LoadTestShape):
    def __init__(self):
        super().__init__()
        self.rng = random.Random(SEED)
        self.segment_start = 0.0
        self.segment = None
        self.noise = 0
        self.noise_until = 0.0

        self.step = -1
        self.plan = None
        self.plan_index = -1
        self.stopped = False
        self.traffic_at = time.time()

    def log_traffic(self):
        """Once a minute: requests and failures seen by Locust (refused connections never reach
        the app's metrics, so this is the only record of them)."""
        if time.time() - self.traffic_at < 60:
            return
        log_event(event="traffic", seconds=round(time.time() - self.traffic_at), requests=TRAFFIC["requests"],
                  failures=TRAFFIC["failures"], errors=dict(TRAFFIC["errors"].most_common(3)))
        TRAFFIC["requests"], TRAFFIC["failures"] = 0, 0
        TRAFFIC["errors"].clear()
        self.traffic_at = time.time()

    def night2(self, now):
        if self.plan is None:
            self.plan = night2_schedule(SEED, NIGHT_MINUTES, NORMAL_BASE, NORMAL_PEAK, BASE, PEAK)
            log_event(event="night2_plan", segments=[[s["kind"][0], s["shape"], s["length"], s["strength"]]
                                                     for s in self.plan],
                      overload_share=round(sum(s["length"] for s in self.plan if s["kind"] == "overload") /
                                           sum(s["length"] for s in self.plan), 3))
        start = 0
        for i, seg in enumerate(self.plan):
            if now < start + seg["length"]:
                if i != self.plan_index:
                    self.plan_index = i
                    log_event(event="segment", index=i, **{k: v for k, v in seg.items()})
                return SHAPES[seg["shape"]](now - start, seg["length"], seg["strength"], seg["lo"], seg["hi"])
            start += seg["length"]
        if self.plan_index != len(self.plan):                 # schedule done: quiet normal load
            self.plan_index = len(self.plan)
            log_event(event="schedule_done")
        return level(0.5, 0.5, NORMAL_BASE, NORMAL_PEAK)

    def trace_users(self):
        """Night 3 replay. Position from the absolute TRACE_START, so a restarted Locust pod
        continues where the schedule is. Logs the target once per 15 s step (ground truth)."""
        if self.plan is None:
            self.plan = load_trace()
            log_event(event="trace_plan", source=self.plan["source"], licence=self.plan["licence"],
                      days=self.plan["days"], day_minutes=self.plan["day_minutes"], steps=len(self.plan["target_rps"]),
                      trace_start=TRACE_START, flash=self.plan["flash"])
        rps, k = trace_target(self.plan, time.time() - TRACE_START)
        if rps is None:
            if self.plan_index != -2:
                self.plan_index = -2
                log_event(event="schedule_done", step=k)
            return 0
        if k != self.plan_index:
            self.plan_index = k
            per_day = self.plan["day_minutes"] * 60 // self.plan["step_s"]
            log_event(event="target", step=k, day=k // per_day, pos=round((k % per_day) / per_day, 4),
                      rps=self.plan["target_rps"][k], flash=self.plan["flash_rps"][k] > 0)
        return max(1, round(rps))

    def new_segment(self, now):
        overload = SHAPE == "mixed_overload"
        self.segment = {
            "shape": self.rng.choice(OVERLOAD_SHAPES if overload else NIGHT_SHAPES),
            "length": self.rng.randint(10, 25) * 60 if overload else self.rng.randint(20, 60) * 60,
            "strength": round(self.rng.uniform(0.6, 1.0) if overload else self.rng.uniform(0.5, 1.0), 2),
        }
        self.segment_start = now
        log_event(event="segment", **self.segment)

    def tick(self):
        now = self.get_run_time()
        self.log_traffic()
        if STOP_AT and time.time() >= STOP_AT:                 # fail-safe: idle, but keep running
            if not self.stopped:                               # (exiting would restart the pod)
                self.stopped = True
                log_event(event="stop_at_reached", stop_at=STOP_AT)
            return 0, SPAWN_RATE
        if SHAPE == "trace":
            return self.trace_users(), SPAWN_RATE
        if SHAPE == "mixed_night2":
            users = self.night2(now)
            if now >= self.noise_until:
                self.noise = self.rng.randint(-2, 2)
                self.noise_until = now + 60
            return max(1, users + self.noise), SPAWN_RATE
        if SHAPE == "step":
            step = int(now // STEP_SECONDS)
            users = min(MAX_USERS, STEP_START + STEP_USERS * step)
            if step != self.step:
                self.step = step
                log_event(event="step", step=step, users=users)
            return users, SPAWN_RATE
        if SHAPE not in ("mixed_night", "mixed_overload"):
            if now > SHAPE_SECONDS:
                return None                  # single shapes stop after SHAPE_MINUTES
            return SHAPES[SHAPE](now, SHAPE_SECONDS, 1.0), SPAWN_RATE

        if self.segment is None or now - self.segment_start >= self.segment["length"]:
            self.new_segment(now)
        seg = self.segment
        users = SHAPES[seg["shape"]](now - self.segment_start, seg["length"], seg["strength"])
        if now >= self.noise_until:                        # small noise, held for 60 s
            self.noise = self.rng.randint(-2, 2)
            self.noise_until = now + 60
        return max(1, users + self.noise), SPAWN_RATE
