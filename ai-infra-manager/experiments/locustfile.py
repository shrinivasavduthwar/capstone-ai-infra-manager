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
  step         capacity test: STEP_START users, +STEP_USERS every STEP_SECONDS, up to
               MAX_USERS (then holds). Each step is printed as one JSON line.

Other settings: BASE_USERS (default 5), PEAK_USERS (default 40), SPAWN_RATE (default 2),
SHAPE_MINUTES (single shapes stop after this many minutes, default 30).
"""

import json
import math
import os
import random
import time
from datetime import datetime, timezone

from locust import HttpUser, LoadTestShape, between, task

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

DEMO_USERS = [("alice", "alice123"), ("bob", "bob123"), ("carol", "carol123")]


class WebUser(HttpUser):
    wait_time = between(0.5, 2.0)

    @task(6)
    def work(self):
        self.client.get(f"/work?ms={random.randint(20, 80)}", name="/work")

    @task(2)
    def io(self):
        self.client.get(f"/io?kb={random.randint(50, 400)}", name="/io")

    @task(2)
    def payload(self):
        self.client.get(f"/payload?kb={random.randint(20, 300)}", name="/payload")

    @task(1)
    def login(self):
        username, password = random.choice(DEMO_USERS)
        if random.random() < 0.05:          # a few normal typos, not an attack
            password = "typo"
        with self.client.post("/login", json={"username": username, "password": password},
                              name="/login", catch_response=True) as resp:
            if resp.status_code in (200, 401):
                resp.success()               # 401 is an expected answer here


# ---------- shapes: each maps (seconds into segment, segment length, strength) -> users ----------

def level(fraction: float, strength: float = 1.0) -> int:
    """fraction 0..1 between BASE and a peak scaled by strength."""
    peak = BASE + (PEAK - BASE) * strength
    return max(1, round(BASE + (peak - BASE) * fraction))


def steady(t, length, strength):
    return level(0.5, strength)


def ramp(t, length, strength):
    return level(t / length, strength)


def spike(t, length, strength):
    middle = length / 2
    return level(1.0 if abs(t - middle) < 90 else 0.0, strength)   # 3-minute burst


def wave(t, length, strength):
    return level(0.5 - 0.5 * math.cos(2 * math.pi * t / 1200), strength)


def spikes(t, length, strength):
    return level(1.0 if (t % 360) < 120 else 0.3, strength)    # 2-min burst every 6 min


SHAPES = {"steady": steady, "ramp": ramp, "spike": spike, "wave": wave, "spikes": spikes}
NIGHT_SHAPES = ["steady", "ramp", "spike", "wave"]
OVERLOAD_SHAPES = ["spikes"] * 3 + ["ramp"] * 2 + ["wave"] * 2 + ["steady"]   # weighted choice


def log_event(**fields):
    fields["time"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(fields), flush=True)


class Shape(LoadTestShape):
    def __init__(self):
        super().__init__()
        self.rng = random.Random(SEED)
        self.segment_start = 0.0
        self.segment = None
        self.noise = 0
        self.noise_until = 0.0

        self.step = -1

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
