"""target-app: a small FastAPI service that produces controllable signals
(CPU, disk, network, memory, logins, crashes) for the ai-infra-manager.

Every endpoint is deliberately simple so its effect is easy to explain.
"""

import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response
from prometheus_client import Counter, Info
from prometheus_fastapi_instrumentator import Instrumentator, metrics
from pydantic import BaseModel

APP_VERSION = os.getenv("APP_VERSION", "v1")
POD_NAME = os.getenv("POD_NAME", "local")
DATA_DIR = os.getenv("DATA_DIR", "/data")

# Simulates a bad release: the process exits at startup -> CrashLoopBackOff.
if os.getenv("CRASH_ON_START", "false").lower() == "true":
    print("CRASH_ON_START=true -> exiting with error", file=sys.stderr, flush=True)
    sys.exit(1)

app = FastAPI(title="target-app", version=APP_VERSION)

# One JSON line per login attempt. logging holds a lock per record, so lines from
# parallel requests never merge (print() could interleave text and newline).
login_log = logging.getLogger("login")
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))
login_log.addHandler(_handler)
login_log.setLevel(logging.INFO)
login_log.propagate = False

# ---------- Prometheus metrics ----------
# http_requests_total{handler,method,status} and
# http_request_duration_seconds{handler,method} come from the instrumentator.
# Fine-grained buckets so p95 around the 300 ms SLA can be measured.
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.25, 0.3,
                   0.4, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0)
Instrumentator(excluded_handlers=["/metrics", "/health"]).add(
    metrics.default(latency_lowr_buckets=LATENCY_BUCKETS)
).instrument(app).expose(app, include_in_schema=False)

LOGIN_FAILURES = Counter("login_failures", "Failed login attempts", ["source_ip"])
LOGIN_SUCCESS = Counter("login_success", "Successful login attempts")
APP_INFO = Info("app", "Application version")  # exported as app_info{version=...}
APP_INFO.info({"version": APP_VERSION})

# ---------- Limits (keep one request from taking down a pod by accident) ----------
MAX_WORK_MS = 2000
MAX_KB = 5000
MAX_LEAK_MB = 100

# Three hardcoded demo users (fake credentials, for the brute-force demo only).
DEMO_USERS = {"alice": "alice123", "bob": "bob123", "carol": "carol123"}

# Memory that /leak never frees.
_leaked = []  # list of bytes objects (no type hint: must also run on Python 3.8)


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


@app.get("/")
def root():
    return {"app": "target-app", "version": APP_VERSION, "pod": POD_NAME}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/work")
def work(ms: int = 50):
    """Busy-loop the CPU for `ms` milliseconds."""
    ms = clamp(ms, 0, MAX_WORK_MS)
    end = time.perf_counter() + ms / 1000
    count = 0
    while time.perf_counter() < end:
        count += 1
    return {"ms": ms, "loops": count, "pod": POD_NAME}


@app.get("/io")
def io(kb: int = 500):
    """Write a temp file of `kb` KB to DATA_DIR, read it back, delete it."""
    kb = clamp(kb, 1, MAX_KB)
    path = os.path.join(DATA_DIR, f"io-{uuid.uuid4().hex}.tmp")
    data = os.urandom(kb * 1024)
    start = time.perf_counter()
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    with open(path, "rb") as f:
        ok = f.read() == data
    os.remove(path)
    return {"kb": kb, "ok": ok, "seconds": round(time.perf_counter() - start, 4), "pod": POD_NAME}


@app.get("/payload")
def payload(kb: int = 200):
    """Return `kb` KB of bytes to generate network traffic."""
    kb = clamp(kb, 1, MAX_KB)
    return Response(content=b"x" * (kb * 1024), media_type="application/octet-stream")


class LoginRequest(BaseModel):
    username: str
    password: str


def client_ip(request: Request) -> str:
    """First address in X-Forwarded-For if present, else the TCP peer."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@app.post("/login")
def login(body: LoginRequest, request: Request, response: Response):
    ip = client_ip(request)
    success = DEMO_USERS.get(body.username) == body.password
    if success:
        LOGIN_SUCCESS.inc()
    else:
        LOGIN_FAILURES.labels(source_ip=ip).inc()
        response.status_code = 401
    # One JSON line per attempt (never logs the password).
    login_log.info(json.dumps({
        "time": datetime.now(timezone.utc).isoformat(),
        "event": "login",
        "username": body.username,
        "source_ip": ip,
        "success": success,
        "pod": POD_NAME,
    }))
    return {"success": success}


@app.get("/leak")
def leak(mb: int = 10):
    """Allocate `mb` MB and keep it forever -> eventually OOMKilled."""
    mb = clamp(mb, 1, MAX_LEAK_MB)
    _leaked.append(b"x" * (mb * 1024 * 1024))  # b"x"*n touches every page
    total = sum(len(chunk) for chunk in _leaked) // (1024 * 1024)
    return {"leaked_mb_total": total, "pod": POD_NAME}
