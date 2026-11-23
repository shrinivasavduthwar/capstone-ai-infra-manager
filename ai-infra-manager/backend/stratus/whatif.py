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
    return sim.p95_at(rps)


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
    p95_now = _p95(tw, rps, p_now, w_now)
    best = None
    if p95_now * 1000 <= sla_ms:          # the current setup already meets the target: nothing needed
        best = (w_now, p_now)
    for w in ([] if best else range(0, LIMITS["workers"][1] + 1)):
        for p in range(max(1, 2), LIMITS["pods"][1] + 1):
            if _p95(tw, rps, p, w) * 1000 <= sla_ms:
                cand = (w, p)
                if best is None or cand < best:
                    best = cand
                break
    prices = cost_mod.TABLE
    sim_action = {"action": "wait", "params": {}}
    if best:
        w_need, p_need = best
        if w_need > w_now:
            sim_action = {"action": "scale_nodes", "params": {"delta": 1}, "then_replicas": p_need}
        elif p_need != p_now:
            sim_action = {"action": "scale_pods", "params": {"replicas": p_need}}
    st = {"rps": rps, "replicas_spec": p_now, "workers_ready": w_now, "workers_joining": 0, "max_workers": LIMITS["workers"][1]}
    path = []
    sim = T.TwinSim(pods_server=min(p_now, T.NODE_MAX_PODS) if w_now else p_now,
                    pods_worker=p_now - (min(p_now, T.NODE_MAX_PODS) if w_now else p_now), workers=w_now,
                    max_workers=LIMITS["workers"][1], cooldowns=False, usd_per_hour=cost_mod.worker_usd_per_hour(), twin=tw)
    sim.apply(sim_action["action"], sim_action.get("params") or {})
    then = sim_action.get("then_replicas")
    ready0 = sim.workers_ready()
    for _ in range(LIMITS["horizon_s"] // 30):
        if then and sim.workers_ready() > ready0 and sim.spec < then:
            sim.apply("scale_pods", {"replicas": then})
            then = None
        s = sim.step(rps, 30)
        path.append({"t_s": round(s["t"]), "p95_ms": round(s["p95"] * 1000), "pods": s["pods"], "workers": s["workers"]})
    summary = T.simulate(st, sim_action, horizon_s=300, prices=prices)
    w_price = cost_mod.worker_usd_per_hour()
    return {
        "available": True, "note": NOTE, "limits": LIMITS, "model": tw[2]["chosen"], "twin": "v1",
        "input": {"rps": rps, "pods": pods, "workers": workers, "lose_machine": lose_machine, "lost": lost},
        "current": {"machines": 1 + w_now, "app_copies": p_now, "p95_ms": round(p95_now * 1000),
                    "worker_usd_per_hour": round(w_now * w_price, 4)},
        "needed": None if best is None else {"machines": 1 + best[0], "app_copies": best[1],
                                             "p95_ms": round(_p95(tw, rps, best[1], best[0]) * 1000),
                                             "worker_usd_per_hour": round(best[0] * w_price, 4)},
        "needed_why": None if best else f"no setup within the guardrails keeps response time under {sla_ms} ms at {rps:.0f} req/s",
        "plan": sim_action, "path": path, "twin_summary": summary, "sla_ms": sla_ms,
        "delays": tw[3],
    }
