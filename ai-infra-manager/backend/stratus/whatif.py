"""What-If (H11): digital twin v1 (ml/twin.py, the twin the live decision agent uses) in SIMULATION mode.

This module has NO import path to core.actions (tests/test_stratus.py checks sys.modules in a fresh process):
it only imports ml.twin, which imports core.config / core.cooldown (read-only). Nothing is changed.

Inputs are limited to the range twin v1 was fitted and checked on (day6.md): traffic 10-340 req/s (the Day 4
a2 ramp peaked at 349 req/s), 1-10 app copies, 0-2 workers. Twin v1 is a steady-state model and is optimistic
during fast ramps (day6.md), so the UI offers no ramp-speed control (v1 has no ramp term) and says so.
"""
from __future__ import annotations

from backend.stratus import cost as cost_mod

LIMITS = {"rps": (10.0, 340.0), "pods": (1, 10), "workers": (0, 2), "horizon_s": 1800}
NOTE = ("Simulation by the digital twin — an estimate. Nothing is changed. Twin v1 is a steady-state queueing "
        "model: accurate at steady load, optimistic during fast ramps.")


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _p95(twin, rps: float, pods: int, workers: int) -> float:
    from ml.twin import NODE_MAX_PODS, TwinSim
    ps = min(pods, NODE_MAX_PODS) if workers else pods
    sim = TwinSim(pods_server=ps, pods_worker=pods - ps, workers=workers, max_workers=LIMITS["workers"][1],
                  cooldowns=False, usd_per_hour=cost_mod.worker_usd_per_hour(), twin=twin)
    # TwinSim puts every worker pod on worker 1; spread them round-robin over the workers (the scheduler's
    # spread), so a second worker adds capacity here too. Only this wrapper's placement, not the twin model.
    for i, pod in enumerate([p for p in sim.pods if p[0] > 0]):
        pod[0] = 1 + i % workers
    return sim.p95_at(rps)


CURVE_STEP = 10


def smallest_setup(p95_fn, rps: float, sla_ms: int) -> tuple[int, int] | None:
    """The SMALLEST setup the twin predicts keeps p95 <= the target at this traffic, searched over the validated
    range: fewest workers first (they cost money), then fewest app copies. None if even the largest misses."""
    for w in range(LIMITS["workers"][0], LIMITS["workers"][1] + 1):
        for p in range(LIMITS["pods"][0], LIMITS["pods"][1] + 1):
            if p95_fn(rps, p, w) * 1000 <= sla_ms:
                return w, p
    return None


def run(rps: float, pods: int, workers: int, lose_machine: bool = False, sla_ms: int = 300) -> dict:
    from ml import twin as T
    tw = T.load()
    if tw is None:
        return {"available": False, "why": "the twin is not fitted on this machine (ml/models/twin.json missing)"}
    rps = float(_clamp(rps, *LIMITS["rps"]))
    pods = int(_clamp(pods, *LIMITS["pods"]))
    workers = int(_clamp(workers, *LIMITS["workers"]))
    lost = None
    if lose_machine:
        if workers == 0:
            return {"available": False, "why": "no worker to lose: the server is the only machine and is never removed"}
        lost = "one worker"
    w_now = workers - (1 if lose_machine else 0)
    p_now = min(pods, T.NODE_MAX_PODS * (1 + w_now))    # copies on the lost machine restart on the others (if room)

    cache: dict = {}

    def p95(r: float, p: int, w: int) -> float:
        k = (r, p, w)
        if k not in cache:
            cache[k] = _p95(tw, r, p, w)
        return cache[k]

    best = smallest_setup(p95, rps, sla_ms)
    w_price = cost_mod.worker_usd_per_hour()

    def setup(w: int, p: int) -> dict:
        return {"machines": 1 + w, "workers": w, "app_copies": p, "p95_ms": round(p95(rps, p, w) * 1000),
                "worker_usd_per_hour": round(w * w_price, 4)}

    big = (LIMITS["workers"][1], LIMITS["pods"][1])
    lo, hi = LIMITS["rps"]
    grid = [float(x) for x in range(int(lo), int(hi) + 1, CURVE_STEP)]
    other = best if best else big
    curve = {"rps": grid,
             "current": [round(p95(r, p_now, w_now) * 1000) for r in grid],
             "needed": [round(p95(r, other[1], other[0]) * 1000) for r in grid],
             "needed_is_max": best is None}
    sim_action = {"action": "wait", "params": {}}
    if best:
        w_need, p_need = best
        if w_need != w_now:
            sim_action = {"action": "scale_nodes", "params": {"delta": w_need - w_now}, "then_replicas": p_need}
        elif p_need != p_now:
            sim_action = {"action": "scale_pods", "params": {"replicas": p_need}}
    return {
        "available": True, "note": NOTE, "limits": LIMITS, "model": tw[2]["chosen"], "twin": "v1",
        "input": {"rps": rps, "pods": pods, "workers": workers, "lose_machine": lose_machine, "lost": lost},
        "current": setup(w_now, p_now),
        "needed": None if best is None else setup(best[0], best[1]),
        "max_setup": setup(*big),
        "needed_why": None if best else (f"Even the largest setup ({big[1]} app copies, {big[0]} workers) misses the "
                                         f"{sla_ms} ms target at {rps:.0f} req/s: the twin predicts "
                                         f"{round(p95(rps, big[1], big[0]) * 1000)} ms."),
        "plan": sim_action, "curve": curve, "sla_ms": sla_ms, "delays": tw[3],
    }
