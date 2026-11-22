"""Twin v3: the v2 transient terms re-fit on the plan (b) data (ramp-speed sweep + node adds under load).

    python -m ml.twin_v3 fit        grid on repeat 1, validation on repeat 2 (held out), then the replays

Data: experiments/results/planb_planb1/ (15-s samples: measured 1-min request rate and p95; events: when web was
set to n pods, when the worker was requested / Ready, when web went 4 -> 8, when the worker was removed).
Replay = TwinSim (ml/twin.py) driven by the measured demand, with the real pod / node changes at their real times
(cooldowns off). Same structure as v2 (connection-level balancing, ramp term, 1-min window lag, pod warm-up); the
parameters are chosen by the v2 rule (grid, lowest p95 MAE, ties -> simpler) but on plan (b) REPEAT 1 only.
Held-out: plan (b) repeat 2 (same shapes, other run), Day 4 a / a2 and Day 7 (agent replays), Night 3 validation
days (steady load). v1 (ml/models/twin.json) and v2 (twin_v2.json) are kept; v3 -> ml/models/twin_v3.json.
"""
import itertools
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ml import twin as T

ROOT = T.ROOT
PB = ROOT / "experiments" / "results" / "planb_planb1"
OUT = ROOT / "experiments" / "results" / "twin_v3.json"
V3_FILE = T.MODELS / "twin_v3.json"
CONN_LIFE_S = 20.0                     # Locust: 1 request/s per user, reconnect every 20 requests


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def planb_segments():
    s = pd.read_csv(PB / "planb_samples.csv")
    s["t"] = s["time"].map(ts)
    evs = [json.loads(line) for line in open(PB / "planb_events.jsonl")]
    starts = {e["segment"]: e for e in evs if e["event"] == "segment_start"}
    out = []
    for sid, e in starts.items():
        if e["kind"] not in ("ramp", "node"):
            continue
        x = s[s["segment"] == sid].dropna(subset=["rps", "p95"]).sort_values("t")
        if len(x) < 10:
            continue
        acts = []
        for ev in evs:
            if ev.get("segment") != sid:
                continue
            if ev["event"] == "node_request":
                acts.append((ts(ev["time"]), "scale_nodes", {"delta": 1}))
            elif ev["event"] == "web_scaled":
                acts.append((ts(ev["time"]), "scale_pods", {"replicas": ev["replicas"]}))
            elif ev["event"] == "worker_removed":
                acts.append((ts(ev["time"]), "scale_nodes", {"delta": -1}))
                acts.append((ts(ev["time"]) + 1, "scale_pods", {"replicas": e["web"]}))
        out.append({"id": sid, "kind": e["kind"], "repeat": e["repeat"], "web": e["web"], "speed": e.get("speed"),
                    "timing": e.get("timing"), "t": x["t"].to_numpy(), "rps": x["rps"].to_numpy(),
                    "p95": x["p95"].to_numpy(), "acts": sorted(acts)})
    return out


def replay_segment(seg, transient, twin):
    tr = None if transient is None else {**transient, "conn_life_s": CONN_LIFE_S}
    sim = T.TwinSim(pods_server=seg["web"], workers=0, t=float(seg["t"][0]), max_workers=1, cooldowns=False,
                    twin=twin, transient=tr)
    acts, k, f = list(seg["acts"]), 0, []
    for i, (t, d) in enumerate(zip(seg["t"], seg["rps"])):
        while k < len(acts) and acts[k][0] <= t:
            try:
                sim.apply(acts[k][1], acts[k][2])
            except Exception:
                pass
            k += 1
        if i == 0:
            f.append(sim.p95_at(float(d)))
            sim.seed_demand(float(d))
        else:
            f.append(sim.step(float(d), max(1.0, float(t) - sim.t))["p95"])
    return seg["p95"], np.array(f)


def replay_passes(path, transient, twin):
    """Agent replay from loop-pass summaries (Day 7: day7_passes.jsonl rows with a summary)."""
    recs = [json.loads(line) for line in open(path)]
    recs = [r.get("summary", r) for r in recs]
    recs = [r for r in recs if (r.get("demand") or {}).get("p95") is not None and r.get("decision")]
    t0 = ts(recs[0]["time"])
    tr = None if transient is None else {**transient, "conn_life_s": CONN_LIFE_S}
    st = recs[0]["state"]
    sim = T.TwinSim(pods_server=min(st.get("replicas_spec") or 3, 4), pods_worker=max(0, (st.get("replicas_spec") or 3) - 4),
                    workers=st.get("workers_ready") or 0, t=t0, max_workers=1, cooldowns=False, twin=twin, transient=tr)
    y, f = [], []
    for i, r in enumerate(recs):
        d = r["demand"]["rps_1m"] or 0.0
        f.append(sim.step(d, max(1.0, ts(r["time"]) - sim.t))["p95"] if i else sim.p95_at(d))
        if i == 0:
            sim.seed_demand(d)
        y.append(r["demand"]["p95"])
        a = r.get("action") or {}
        if a.get("status") == "success" and r["decision"]["action"] in ("scale_pods", "scale_nodes"):
            try:
                sim.apply(r["decision"]["action"], r["decision"]["params"])
            except Exception:
                pass
    return np.array(y), np.array(f)


def pooled(segs, transient, twin):
    ys, fs = [], []
    for g in segs:
        y, f = replay_segment(g, transient, twin)
        ys.append(y); fs.append(f)
    return np.concatenate(ys), np.concatenate(fs)


def fit():
    twin = T.load()
    segs = planb_segments()
    train = [g for g in segs if g["repeat"] == 1]
    val = [g for g in segs if g["repeat"] == 2]
    keys = list(T.V2_GRID)
    best, n = None, 0
    for vals in itertools.product(*T.V2_GRID.values()):
        tr = dict(zip(keys, vals))
        if tr["warm_cap"] == 1.0 and tr["warm_s"] != T.V2_GRID["warm_s"][0]:
            continue
        y, f = pooled(train, tr, twin)
        mae = float(np.abs(f - y).mean() * 1000)
        n += 1
        if best is None or mae < best[1] - 1e-9:
            best = (tr, mae)
    v3 = best[0]
    # stage 2: the steady-state queueing core (per-pod capacity c, b1, u_max) re-fit on repeat 1 with the chosen
    # transient terms fixed (overload magnitude is set by this core, not by the transient terms)
    base = twin[0].theta.copy()
    best2 = None
    for cs, b1s, um in itertools.product((0.8, 0.9, 1.0, 1.1, 1.2), (0.5, 1.0, 2.0), (0.95, 0.98, 0.99, 0.995, 0.999)):
        th = base.copy()
        th[0] *= cs
        th[1] *= cs
        th[4] *= b1s
        th[5] = um
        m = T.Queueing(th)
        m.sigma = twin[1]
        y, f = pooled(train, v3, (m, twin[1], twin[2], twin[3]))
        mae = float(np.abs(f - y).mean() * 1000)
        if best2 is None or mae < best2[1] - 1e-9:
            best2 = ((cs, b1s, um), mae, th)
    m3 = T.Queueing(best2[2])
    m3.sigma = twin[1]
    twin3 = (m3, twin[1], twin[2], twin[3])
    print("stage 2 (queueing core) on repeat 1:", best2[0], round(best2[1], 1), "ms; stage 1 only:", round(best[1], 1), "ms")
    v2 = T.load_v2()
    v2 = {k: v2[k] for k in keys} if v2 else None
    print("v3 chosen on plan (b) repeat 1:", v3, round(best[1], 1), "ms over", n, "grid points; v2 was", v2)
    out = {"rule": "v2 structure; grid V2_GRID; lowest pooled p95 MAE on plan (b) repeat 1 (ramp + node segments); "
                   "ties -> simpler. Held out: plan (b) repeat 2, Day 4 a/a2, Day 7, Night 3 validation (steady).",
           "data": str(PB.relative_to(ROOT)), "segments": {"train": len(train), "validation": len(val)},
           "v2_params": v2, "v3_params": v3, "train_mae_ms_stage1": round(best[1], 1),
           "v3_queueing": {"c_scale": best2[0][0], "b1_scale": best2[0][1], "u_max": best2[0][2],
                           "theta": dict(zip(T.Queueing.names, map(float, best2[2]))), "train_mae_ms": round(best2[1], 1)},
           "results": {}}
    base_twin = twin
    versions = {"v1": (None, base_twin), "v2": (v2, base_twin), "v3": (v3, twin3)}
    for name, (tv, twin) in versions.items():
        res = {}
        y, f = pooled(val, tv, twin)
        res["planb_rep2_all"] = T.scores(y, f)
        for kind in ("ramp", "node"):
            y, f = pooled([g for g in val if g["kind"] == kind], tv, twin)
            res[f"planb_rep2_{kind}"] = T.scores(y, f)
        for sp in ("slow", "medium", "fast", "spike"):
            y, f = pooled([g for g in val if g.get("speed") == sp], tv, twin)
            res[f"planb_rep2_ramp_{sp}"] = T.scores(y, f)
        for run in ("a", "a2"):
            tvr = None if tv is None else {**tv}
            y, f = T.replay_series(run, tvr, twin)
            res[f"day4_{run}"] = T.scores(y, f)
        d7 = ROOT / "experiments" / "results" / "day7_passes.jsonl"
        if d7.exists():
            y, f = replay_passes(d7, tv, twin)
            res["day7_live"] = T.scores(y, f)
        y, f = T.steady_series(transient=tv, twin=twin)
        res["night3_val_steady"] = T.scores(y, f)
        out["results"][name] = res
        print(name, {k: (v["p95_mae_ms"], v["sla_violations_true"], v["sla_violations_pred"], v["sla_recall"],
                         v["sla_precision"]) for k, v in res.items()})
    V3_FILE.write_text(json.dumps({**v3, "queueing_theta": dict(zip(T.Queueing.names, map(float, best2[2]))),
                                   "conn_life_s": CONN_LIFE_S, "note": "twin v3 (ml/twin_v3.py): v2 structure "
                                   "re-fit on plan (b) repeat 1"}, indent=1))
    OUT.write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    {"fit": fit}[sys.argv[1] if len(sys.argv) > 1 else "fit"]()
