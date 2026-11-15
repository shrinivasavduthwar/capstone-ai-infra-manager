"""Replica cycler: runs inside the cluster during data collection.

Every 30-60 minutes (random) it sets demo/web to a new replica count between
MIN_REPLICAS and MAX_REPLICAS, preferring counts it has used least, so the digital
twin sees data at many pod counts. Standard library only (runs on python:slim).

STOP_AT (UTC epoch, optional): from then on set web to 3 once and idle (fail-safe).
Pause/resume: ConfigMap loadgen/cycler-control, key "paused" ("true"/"false").
Checked every minute and again right before every change.
Its ServiceAccount may only get/patch the scale of demo/web and read that ConfigMap.
"""

import json
import os
import random
import ssl
import time
import urllib.request
from datetime import datetime, timezone

API = "https://kubernetes.default.svc"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
SCALE_URL = f"{API}/apis/apps/v1/namespaces/demo/deployments/web/scale"
CONTROL_URL = f"{API}/api/v1/namespaces/loadgen/configmaps/cycler-control"

MIN_R = int(os.getenv("MIN_REPLICAS", "2"))
MAX_R = int(os.getenv("MAX_REPLICAS", "6"))
MIN_WAIT = int(os.getenv("MIN_WAIT_MINUTES", "30")) * 60
MAX_WAIT = int(os.getenv("MAX_WAIT_MINUTES", "60")) * 60
FIRST_WAIT = int(os.getenv("INITIAL_DELAY_SECONDS", "120"))
STOP_AT = float(os.getenv("STOP_AT", "0"))     # UTC epoch: then set web to 3 and idle (0 = off)
SAFE_REPLICAS = 3

CTX = ssl.create_default_context(cafile=f"{SA}/ca.crt")


def log(**fields):
    fields["time"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(fields), flush=True)


def api(method, url, body=None):
    token = open(f"{SA}/token").read()          # re-read: tokens are rotated
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/merge-patch+json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, context=CTX, timeout=10) as resp:
        return json.loads(resp.read())


def paused():
    try:
        return api("GET", CONTROL_URL).get("data", {}).get("paused", "false") == "true"
    except Exception as e:                      # if unsure, do nothing
        log(event="control_read_failed", error=str(e))
        return True


def past_stop():
    return bool(STOP_AT) and time.time() >= STOP_AT


def wait(seconds):
    """Sleep, waking every minute so the log shows the cycler is alive (ends early at STOP_AT)."""
    end = time.time() + seconds
    while time.time() < end and not past_stop():
        time.sleep(min(60, max(0, end - time.time())))


def idle_after_stop():
    """Fail-safe if the orchestrator is gone: put web back to 3 once, then do nothing
    (exiting would make the Deployment restart the pod)."""
    for attempt in range(10):
        try:
            api("PATCH", SCALE_URL, {"spec": {"replicas": SAFE_REPLICAS}})
            log(event="stop_at_reached", stop_at=STOP_AT, replicas_to=SAFE_REPLICAS)
            break
        except Exception as e:
            log(event="scale_failed", error=str(e))
            time.sleep(30)
    while True:
        time.sleep(3600)


def main():
    used = {r: 0 for r in range(MIN_R, MAX_R + 1)}
    log(event="start", min=MIN_R, max=MAX_R, wait_minutes=[MIN_WAIT // 60, MAX_WAIT // 60])
    wait(FIRST_WAIT)
    while True:
        if past_stop():
            idle_after_stop()
        if paused():
            log(event="paused")
            wait(60)
            continue
        try:
            current = api("GET", SCALE_URL)["spec"]["replicas"]
            choices = [r for r in used if r != current]
            fewest = min(used[r] for r in choices)
            target = random.choice([r for r in choices if used[r] == fewest])
            api("PATCH", SCALE_URL, {"spec": {"replicas": target}})
            used[target] += 1
            log(event="scaled", replicas_from=current, replicas_to=target)
        except Exception as e:
            log(event="scale_failed", error=str(e))
            wait(60)
            continue
        wait(random.randint(MIN_WAIT, MAX_WAIT))


if __name__ == "__main__":
    main()
