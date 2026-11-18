"""Digital twin (Day 6): p95 latency and SLA risk as a function of demand, pods per node and usable
nodes, with the measured action delays and real prices. Fitted from the real runs only.

Data (15 s samples unless noted; demand = measured request rate, p95 = 1-min histogram p95):
  regime v1   (app v1, Days 2-3; web on the server only)
              night1, overload1 (rows with pods restarting under the OLD liveness probe removed),
              night2, capacity step tests (capacity_samples*.csv)
  regime v1.1 (app v1.1 = what runs now; Day 4 onwards)
              night3 (8 pods: 4 server + 4 worker, never saturated), Day 4 live runs a and a2
              (30 s loop passes; pods per node from Prometheus, `measure`)
  v1.1 is slower per pod than v1 (Day 4 a2: the server held ~168 req/s at p95 0.29 s with 4 pods;
  v1 step test: 226 req/s), so each regime has its own per-pod capacity; the curve shape is shared.
  Caveat: in v1 runs Locust was closed-loop, so under saturation the measured rate is SERVED load.

Splits (chosen before fitting; chronological, like Day 5):
  train  night1, overload1, capacity tests, night2 < 20:00, night3 days 0-7, Day 4 run a (except
         16:00:30-16:09:30: after the worker joined, keep-alive connections kept 82 % of the traffic
         on the server - the even split the twin assumes did not hold, day4_live.md finding 1)
  val    night2 20:00-22:00, night3 days 8-9            (choose the model here)
  test   night2 22:00-04:24, night3 days 10-11, Day 4 a2 (reported once)

Models (both predict log p95):
  queueing  per node: rho = demand x (pods on node / pods) / (c x min(pods on node, 4)),
            p95_node = b0 + b1 x u / (1 - u), u = min(rho, u_max); p95 = worst node carrying >= 5 %
            of the traffic. Parameters: c (req/s per pod, per regime), b0 (per regime), b1, u_max.
  ml        HistGradientBoosting on demand, pods on the server, pods on workers, usable pods,
            demand per usable pod, regime.
SLA risk = P(p95 > 300 ms) with a log-normal error (sd of the TRAIN log residuals).

Delays (measured, `measure`): action -> pod Ready (server / worker), scale_nodes +1 -> Node Ready.
Cost: worker $/h from the Pricing API cache (instance + public IPv4 + 20 GB gp3), never hardcoded.

    python -m ml.twin measure    # read-only: audit DB + Prometheus -> day6_delays.json, day6_day4_pods.csv
    python -m ml.twin fit        # fit both on train, choose on val, test once -> ml/models/twin.json
    python -m ml.twin replay     # replay the Day 4 live actions: predicted vs measured
    python -m ml.twin demo       # simulate() what-ifs for one example state
    python -m ml.twin fit_v2     # twin v2: calibrate transient terms on Day 4 run a, check on a2
"""
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA, RESULTS, MODELS = ROOT / "ml" / "data", ROOT / "experiments" / "results", ROOT / "ml" / "models"
PARAMS_FILE = MODELS / "twin.json"
ML_FILE = MODELS / "twin_hgb.joblib"
DELAYS_FILE = RESULTS / "day6_delays.json"
DAY4_PODS = RESULTS / "day6_day4_pods.csv"
FIT_FILE = RESULTS / "day6_twin.json"
REPLAY_FILE = RESULTS / "day6_twin_replay.json"
SLA = 0.30
P95_CAP = 5.0
NODE_MAX_PODS = 4          # measured: the server saturates at 4 pods; a2: the worker at 4 pods (CPU 0.93)
MIN_SHARE = 0.05           # a node with < 5 % of the traffic cannot move the overall p95
NIGHT3_START = 1794954203  # trace_start of Night 3 (orchestrator_night3.log)
SERVER_NODE = "ip-172-31-37-28"
DAY4_RUNS = {"a": ("2026-11-17T15:52:00Z", "2026-11-17T16:33:00Z"),
             "a2": ("2026-11-17T20:25:00Z", "2026-11-17T20:53:00Z")}
A_IMBALANCE = ("2026-11-17T16:00:30Z", "2026-11-17T16:09:30Z")
REGIMES = {"v1": 0, "v1.1": 1}


def ts(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def utc(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ============================ measure (read-only) ============================

def measure() -> None:
    """Delays from the audit DB (action times) + Prometheus (pod/node readiness); Day 4 pods per node."""
    import requests
    from sqlalchemy import create_engine, text
    from core.config import settings

    prom = settings.prometheus_url + "/api/v1/"

    def q(expr, t):
        r = requests.get(prom + "query", params={"query": expr, "time": t}, timeout=30).json()
        return r["data"]["result"]

    def qr(expr, start, end, step=5):
        r = requests.get(prom + "query_range", params={"query": expr, "start": start, "end": end, "step": step},
                         timeout=60).json()
        return r["data"]["result"]

    with create_engine(settings.database_url).connect() as c:
        rows = c.execute(text(
            "select id, ts, action, params, before from actions where status='success' and not dry_run "
            "and action in ('scale_pods','scale_nodes') order by ts")).mappings().all()
    pods_out, nodes_out = [], []
    for r in rows:
        t0 = r["ts"].timestamp()
        if r["action"] == "scale_pods" and r["params"].get("replicas", 0) > (r["before"] or {}).get("replicas_spec", 99):
            at = t0 + 120
            created = {s["metric"]["pod"]: float(s["value"][1]) for s in
                       q('kube_pod_created{namespace="demo",pod=~"web-.*"}', at)}
            ready = {s["metric"]["pod"]: float(s["value"][1]) for s in
                     q('kube_pod_status_ready_time{namespace="demo",pod=~"web-.*"}', at)}
            node = {s["metric"]["pod"]: s["metric"].get("node") for s in
                    q('kube_pod_info{namespace="demo",pod=~"web-.*"}', at)}
            for p, c0 in created.items():
                if t0 - 3 <= c0 <= t0 + 20 and p in ready:
                    pods_out.append({"action_id": r["id"], "action_utc": utc(t0), "pod": p,
                                     "node": "server" if node.get(p) == SERVER_NODE else "worker",
                                     "action_to_ready_s": round(ready[p] - t0, 1),
                                     "created_to_ready_s": round(ready[p] - c0, 1)})
        if r["action"] == "scale_nodes" and r["params"].get("delta") == 1:
            new = [(s["metric"]["node"], float(s["value"][1])) for s in q("kube_node_created", t0 + 600)
                   if t0 <= float(s["value"][1]) <= t0 + 300]
            for name, c0 in new:
                ser = qr(f'kube_node_status_condition{{node="{name}",condition="Ready",status="true"}} == 1',
                         t0, t0 + 400, 5)
                first_ready = min((float(v[0]) for s in ser for v in s["values"]), default=None)
                wp = {s["metric"]["pod"] for s in q('kube_pod_info{namespace="demo",pod=~"web-.*"}', t0 + 600)
                      if s["metric"].get("node") == name}
                rt = [float(s["value"][1]) for s in q('kube_pod_status_ready_time{namespace="demo"}', t0 + 600)
                      if s["metric"]["pod"] in wp]
                nodes_out.append({"action_id": r["id"], "action_utc": utc(t0), "node": name,
                                  "action_to_node_created_s": round(c0 - t0, 1),
                                  "action_to_node_ready_s": None if first_ready is None else round(first_ready - t0, 1),
                                  "action_to_first_web_pod_ready_s": round(min(rt) - t0, 1) if rt else None,
                                  "note": "the agent adds web pods on the pass after the node is Ready"})
    srv = [p["action_to_ready_s"] for p in pods_out if p["node"] == "server"]
    wrk = [p["action_to_ready_s"] for p in pods_out if p["node"] == "worker"]
    nrd = [n["action_to_node_ready_s"] for n in nodes_out if n["action_to_node_ready_s"] is not None]
    out = {"measured_at": utc(datetime.now(timezone.utc).timestamp()),
           "source": "audit DB actions (success, not dry-run) + Prometheus kube-state-metrics",
           "pods": pods_out, "nodes": nodes_out,
           "summary": {"pod_ready_server_s": {"n": len(srv), "median": float(np.median(srv)) if srv else None,
                                              "max": max(srv) if srv else None},
                       "pod_ready_worker_s": {"n": len(wrk), "median": float(np.median(wrk)) if wrk else None,
                                              "max": max(wrk) if wrk else None},
                       "node_ready_s": {"n": len(nrd), "median": float(np.median(nrd)) if nrd else None,
                                        "max": max(nrd) if nrd else None}}}
    DELAYS_FILE.write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1))
    for n in nodes_out:
        print(n)

    # pods per node (Ready) during the Day 4 load runs
    rows = []
    for run, (a, b) in DAY4_RUNS.items():
        expr = ('count by (node) (kube_pod_info{namespace="demo",pod=~"web-.*"} * on (pod) group_left '
                'kube_pod_status_ready{namespace="demo",condition="true"})')
        for s in qr(expr, ts(a), ts(b), 15):
            for t, v in s["values"]:
                rows.append({"run": run, "timestamp": int(float(t)), "node": s["metric"].get("node"),
                             "pods_ready": int(float(v))})
    pd.DataFrame(rows).sort_values(["run", "timestamp", "node"]).to_csv(DAY4_PODS, index=False)
    print("day4 pods per node rows", len(rows), "->", DAY4_PODS.name)


# ============================ data ============================

def _collection(run: str) -> pd.DataFrame:
    d = pd.read_csv(DATA / f"collection_{run}.csv")
    out = pd.DataFrame({"run": run, "timestamp": d.timestamp.astype(float), "demand": d.request_rate,
                        "p95": d.p95_latency, "ps": d.replicas_spec, "pw": 0.0, "regime": "v1"})
    if run == "overload1":   # OLD liveness killed busy pods: those rows are a probe artefact
        out = out[d.replicas >= d.replicas_spec]
    if run == "night3":
        out["ps"], out["pw"], out["regime"] = 4.0, 4.0, "v1.1"
    return out


def _capacity() -> pd.DataFrame:
    frames = []
    for f in ["capacity_samples.csv", "capacity_samples_overload1.csv"]:
        d = pd.read_csv(RESULTS / f)
        d = d[d.replicas_available >= d.replicas]
        frames.append(pd.DataFrame({"run": "capacity", "timestamp": d.time.map(ts), "demand": d.request_rate,
                                    "p95": d.p95, "ps": d.replicas.astype(float), "pw": 0.0, "regime": "v1"}))
    return pd.concat(frames)


def _day4(run: str) -> pd.DataFrame:
    pods = pd.read_csv(DAY4_PODS)
    pods = pods[pods.run == run]
    rows = []
    for line in open(RESULTS / f"day4_{run}.jsonl"):
        r = json.loads(line)
        t = ts(r["time"])
        d = r["demand"]
        if d.get("rps_1m") is None or d.get("p95") is None:
            continue
        near = pods[(pods.timestamp <= t) & (pods.timestamp > t - 30)]
        near = near[near.timestamp == near.timestamp.max()] if len(near) else near
        ps = float(near[near.node == SERVER_NODE].pods_ready.sum())
        pw = float(near[near.node != SERVER_NODE].pods_ready.sum())
        if ps + pw == 0:
            continue
        rows.append({"run": f"day4_{run}", "timestamp": t, "demand": d["rps_1m"], "p95": d["p95"],
                     "ps": ps, "pw": pw, "regime": "v1.1"})
    return pd.DataFrame(rows)


def samples() -> pd.DataFrame:
    from ml.dataset import SPLITS
    d = pd.concat([_collection(r) for r in ["night1", "overload1", "night2", "night3"]]
                  + [_capacity(), _day4("a"), _day4("a2")], ignore_index=True)
    d = d[d.p95.notna() & d.demand.notna() & (d.p95 > 0)].copy()
    d["p95"] = d.p95.clip(upper=P95_CAP)
    d["split"] = "train"
    n2 = d.run == "night2"
    d.loc[n2 & (d.timestamp >= ts(SPLITS["val"][0])) & (d.timestamp < ts(SPLITS["val"][1])), "split"] = "val"
    d.loc[n2 & (d.timestamp >= ts(SPLITS["test"][0])), "split"] = "test"
    day = ((d.timestamp - NIGHT3_START) // 3600).astype(int)
    n3 = d.run == "night3"
    d.loc[n3 & day.isin([8, 9]), "split"] = "val"
    d.loc[n3 & day.isin([10, 11]), "split"] = "test"
    d.loc[d.run == "day4_a2", "split"] = "test"
    imb = (d.run == "day4_a") & (d.timestamp >= ts(A_IMBALANCE[0])) & (d.timestamp < ts(A_IMBALANCE[1]))
    d.loc[imb, "split"] = "excluded"
    d["r"] = d.regime.map(REGIMES)
    return d.reset_index(drop=True)


# ============================ models ============================

def _nodes(ps, pw):
    """Pods per node as an (n, 2) array: server, web worker (all worker pods on one worker here)."""
    return np.stack([np.asarray(ps, float), np.asarray(pw, float)], axis=1)


class Queueing:
    names = ["c_v1", "c_v11", "b0_v1", "b0_v11", "b1", "u_max"]
    lo = [10, 10, 0.02, 0.02, 1e-4, 0.80]
    hi = [150, 150, 0.40, 0.40, 2.0, 0.999]

    def __init__(self, theta=None):
        self.theta = np.array(theta if theta is not None else [50, 40, 0.10, 0.10, 0.05, 0.98], float)
        self.sigma = None

    def params(self) -> dict:
        return dict(zip(self.names, map(float, self.theta)))

    def predict(self, demand, pods_by_node, r):
        c_v1, c_v11, b0_v1, b0_v11, b1, umax = self.theta
        r = np.asarray(r)
        c = np.where(r == 1, c_v11, c_v1)[:, None]
        b0 = np.where(r == 1, b0_v11, b0_v1)
        p = np.asarray(pods_by_node, float)
        total = p.sum(axis=1, keepdims=True)
        share = np.divide(p, total, out=np.zeros_like(p), where=total > 0)
        eff = np.minimum(p, NODE_MAX_PODS)
        rho = np.divide(np.asarray(demand, float)[:, None] * share, c * eff, out=np.zeros_like(p), where=eff > 0)
        u = np.minimum(rho, umax)
        node = b0[:, None] + b1 * u / (1 - u)
        node = np.where(share >= MIN_SHARE, node, 0.0)
        out = node.max(axis=1)
        out = np.where(total[:, 0] > 0, out, P95_CAP)
        return np.clip(out, 1e-3, P95_CAP)

    def fit(self, d: pd.DataFrame):
        from scipy.optimize import least_squares
        X = _nodes(d.ps, d.pw)
        y = np.log(d.p95.values)

        def res(th):
            self.theta = th
            return np.log(self.predict(d.demand.values, X, d.r.values)) - y
        best = None
        for c0 in (35, 50, 65):
            sol = least_squares(res, [c0, c0 * 0.8, 0.1, 0.1, 0.05, 0.98], bounds=(self.lo, self.hi),
                                loss="soft_l1", f_scale=0.1)
            if best is None or sol.cost < best.cost:
                best = sol
        self.theta = best.x
        self.sigma = float(np.std(res(self.theta)))
        return self

    def capacity_rps(self, pods_by_node, r) -> float:
        """Demand at which the predicted p95 reaches the SLA (even split per pod)."""
        c_v1, c_v11, b0_v1, b0_v11, b1, umax = self.theta
        c, b0 = (c_v11, b0_v11) if r == 1 else (c_v1, b0_v1)
        if SLA <= b0:
            return 0.0
        u = min((SLA - b0) / (b1 + SLA - b0), umax)
        p = np.asarray(pods_by_node, float)
        total = p.sum()
        if total <= 0:
            return 0.0
        caps = [u * c * min(n, NODE_MAX_PODS) / (n / total) for n in p if n > 0 and n / total >= MIN_SHARE]
        return float(min(caps)) if caps else 0.0


class GBM:
    def __init__(self):
        from sklearn.ensemble import HistGradientBoostingRegressor
        self.m = HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05, random_state=0)
        self.sigma = None

    @staticmethod
    def X(demand, pods_by_node, r):
        p = np.asarray(pods_by_node, float)
        eff = np.minimum(p, NODE_MAX_PODS).sum(axis=1)
        dem = np.asarray(demand, float)
        return np.column_stack([dem, p[:, 0], p[:, 1:].sum(axis=1), eff,
                                np.divide(dem, eff, out=np.full_like(dem, 999.0), where=eff > 0), np.asarray(r)])

    def fit(self, d):
        X = self.X(d.demand.values, _nodes(d.ps, d.pw), d.r.values)
        self.m.fit(X, np.log(d.p95.values))
        self.sigma = float(np.std(self.m.predict(X) - np.log(d.p95.values)))
        return self

    def predict(self, demand, pods_by_node, r):
        return np.clip(np.exp(self.m.predict(self.X(demand, pods_by_node, r))), 1e-3, P95_CAP)


def sla_risk(p95_pred, sigma):
    from scipy.stats import norm
    return norm.sf((math.log(SLA) - np.log(p95_pred)) / sigma)


def scores(y, pred) -> dict:
    y, pred = np.asarray(y), np.asarray(pred)
    t, f = y > SLA, pred > SLA
    tp, fp, fn = int((t & f).sum()), int((~t & f).sum()), int((t & ~f).sum())
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    return {"n": int(len(y)), "p95_mae_ms": round(float(np.abs(pred - y).mean() * 1000), 1),
            "p95_median_ae_ms": round(float(np.median(np.abs(pred - y)) * 1000), 1),
            "sla_violations_true": int(t.sum()), "sla_violations_pred": int(f.sum()),
            "sla_accuracy": round(float((t == f).mean()), 4),
            "sla_precision": None if prec is None else round(prec, 3),
            "sla_recall": None if rec is None else round(rec, 3),
            "sla_f1": None if not prec or not rec else round(2 * prec * rec / (prec + rec), 3)}


def evaluate(model, d) -> dict:
    pred = model.predict(d.demand.values, _nodes(d.ps, d.pw), d.r.values)
    out = {"all": scores(d.p95, pred)}
    for run, g in d.assign(pred=pred).groupby("run"):
        out[run] = scores(g.p95, g.pred)
    return out


def fit() -> None:
    import joblib
    d = samples()
    tr, va, te = (d[d.split == s] for s in ("train", "val", "test"))
    print("samples", d.split.value_counts().to_dict())
    q, g = Queueing().fit(tr), GBM().fit(tr)
    val = {"queueing": evaluate(q, va), "ml": evaluate(g, va)}
    for k, v in val.items():
        print("VAL", k, v["all"])
    chosen = min(val, key=lambda k: val[k]["all"]["p95_mae_ms"])
    print("chosen on validation p95 MAE:", chosen)
    test = {"queueing": evaluate(q, te), "ml": evaluate(g, te)}
    for k, v in test.items():
        print("TEST", k, json.dumps(v))
    MODELS.mkdir(exist_ok=True)
    joblib.dump(g.m, ML_FILE)
    params = {"chosen": chosen, "queueing": q.params(), "sigma": {"queueing": q.sigma, "ml": g.sigma},
              "fitted_on": "train split (ml/twin.py docstring)", "node_max_pods": NODE_MAX_PODS,
              "current_regime": "v1.1", "sla_s": SLA}
    PARAMS_FILE.write_text(json.dumps(params, indent=1))
    FIT_FILE.write_text(json.dumps({"samples": d.split.value_counts().to_dict(),
                                    "samples_by_run_split": d.groupby(["run", "split"]).size().rename("n").reset_index()
                                    .to_dict("records"),
                                    "params": params, "validation": val, "test": test,
                                    "rule": "choose the lower validation p95 MAE; test reported once"}, indent=1))
    print(json.dumps(params, indent=1))


# ============================ loaded twin + simulator ============================

_TWIN = None


def load():
    """(model, sigma, params, delays) or None when not fitted / not measured."""
    global _TWIN
    if _TWIN is None:
        if not PARAMS_FILE.exists() or not DELAYS_FILE.exists():
            return None
        params = json.loads(PARAMS_FILE.read_text())
        if params["chosen"] == "ml":
            import joblib
            g = GBM()
            g.m = joblib.load(ML_FILE)
            model = g
        else:
            model = Queueing([params["queueing"][k] for k in Queueing.names])
        model.sigma = params["sigma"][params["chosen"]]
        s = json.loads(DELAYS_FILE.read_text())["summary"]
        delays = {"pod_server_s": s["pod_ready_server_s"]["median"], "pod_worker_s": s["pod_ready_worker_s"]["median"],
                  "node_s": s["node_ready_s"]["median"]}
        _TWIN = (model, model.sigma, params, delays)
    return _TWIN


def worker_usd_per_hour(prices: dict | None = None) -> float | None:
    """Same formula as the decision agent (instance + public IPv4 + 20 GB gp3), Pricing API values."""
    from agents.decision import node_hourly
    if prices is None:
        f = ROOT / ".cache" / "prices.json"
        prices = json.loads(f.read_text()) if f.exists() else {}
    return node_hourly(prices)


class TwinSim:
    """Step simulator (default 30 s = one loop pass). Node 0 = server; workers are added/removed.
    Pods: [node, ready_at]. New pods go to the Ready node with the fewest web pods (ties: the worker,
    as in Day 4 a/a2); scale-down removes from the node with the most pods. Kubernetes does not
    rebalance running pods. Cooldowns and guardrails as in core/cooldown.py and config."""

    def __init__(self, pods_server=3, pods_worker=0, workers=0, joining=0, t=0.0, max_workers=1,
                 cooldowns=True, regime=1, usd_per_hour=None, twin=None, transient: dict | None = None):
        from core.config import settings
        self.s = settings
        self.model, self.sigma, self.params, self.delays = twin or load()
        self.regime = regime
        self.t = t
        self.max_workers = max_workers
        self.cooldowns = cooldowns
        self.usd_h = usd_per_hour if usd_per_hour is not None else (worker_usd_per_hour() or 0.0)
        self.workers = [{"ready_at": t, "since": t} for _ in range(workers)]
        self.workers += [{"ready_at": t + self.delays["node_s"] / 2, "since": t} for _ in range(joining)]
        self.pods = [[0, t - 3600, 0.0] for _ in range(pods_server)] +                     [[1, t - 3600, 0.0] for _ in range(pods_worker if workers else 0)]
        for p in self.pods:      # [node, ready_at, connection share]; start evenly balanced
            p[2] = 1.0 / len(self.pods)
        self.last = {}           # action -> time of last success
        self.cost_usd = 0.0
        self.tr = transient      # None = twin v1 (even split, no transient terms)
        self.d_prev = None
        self.d_hist = []         # (t, demand) of the last ~30 s: ramp term and new connections
        self.raw_hist = []       # (t, raw p95) for the 1-min window lag

    # ---- state ----
    @property
    def spec(self) -> int:
        return len(self.pods)

    def nodes_ready(self, t=None) -> list[int]:
        t = self.t if t is None else t
        return [0] + [i + 1 for i, w in enumerate(self.workers) if w["ready_at"] <= t]

    def pods_by_node(self, t=None, ready_only=True) -> list[int]:
        t = self.t if t is None else t
        out = [0] * (1 + max(1, len(self.workers)))
        ok = set(self.nodes_ready(t))
        for n, r, _ in self.pods:
            if not ready_only or (r <= t and n in ok):
                out[n] += 1
        return out

    def workers_ready(self) -> int:
        return len(self.nodes_ready()) - 1

    def workers_joining(self) -> int:
        return len(self.workers) - self.workers_ready()

    # ---- actions ----
    def allowed(self, action: str, params: dict) -> tuple[bool, str]:
        from core import cooldown
        if action == "wait":
            return True, ""
        if action == "scale_pods":
            n = params["replicas"]
            if not (self.s.min_pods <= n <= self.s.max_pods) or n == self.spec:
                return False, "guardrail / no change"
        if action == "scale_nodes":
            if params["delta"] == 1 and len(self.workers) >= self.max_workers:
                return False, "guardrail max workers"
            if params["delta"] == -1 and not self.workers:
                return False, "no worker"
        if self.cooldowns:
            kind, window, counted = cooldown.rule(action, params, self.spec)
            last = max((self.last.get(a, -1e18) for a in counted), default=-1e18)
            if self.t - last < window:
                return False, f"cooldown {kind}"
        return True, ""

    def apply(self, action: str, params: dict | None = None) -> str:
        params = params or {}
        ok, why = self.allowed(action, params)
        if not ok:
            return "rejected: " + why
        if action == "wait":
            return "wait"
        if action == "scale_pods":
            n = params["replicas"]
            while self.spec < n:
                counts = self.pods_by_node(ready_only=False)
                cand = self.nodes_ready()
                node = min(cand, key=lambda k: (counts[k], -k))
                delay = self.delays["pod_server_s"] if node == 0 else self.delays["pod_worker_s"]
                self.pods.append([node, self.t + delay, 0.0])
            while self.spec > n:
                counts = self.pods_by_node(ready_only=False)
                node = max(range(len(counts)), key=lambda k: (counts[k], k))
                idx = max(i for i, p in enumerate(self.pods) if p[0] == node)
                self.pods.pop(idx)
        elif action == "scale_nodes" and params["delta"] == 1:
            self.workers.append({"ready_at": self.t + self.delays["node_s"], "since": self.t})
        elif action == "scale_nodes":
            counts = self.pods_by_node(ready_only=False)
            k = min(range(1, len(self.workers) + 1), key=lambda i: (counts[i], -i))
            moved = [p for p in self.pods if p[0] == k]
            self.pods = [p for p in self.pods if p[0] != k]
            self.workers.pop(k - 1)
            for p in self.pods:
                if p[0] > k:
                    p[0] -= 1
            for _ in moved:   # drained pods are recreated on the remaining nodes (spec unchanged)
                counts = self.pods_by_node(ready_only=False)
                node = min(self.nodes_ready(), key=lambda j: (counts[j], -j))
                self.pods.append([node, self.t + (self.delays["pod_server_s"] if node == 0 else
                                                  self.delays["pod_worker_s"]), 0.0])
        self.last[action] = self.t
        return "success"

    # ---- time ----
    def p95_at(self, demand: float, t=None) -> float:
        if self.tr is not None:
            return self._pod_p95(demand, t)
        pbn = self.pods_by_node(t)
        p = np.array([pbn if isinstance(self.model, Queueing) else [pbn[0], sum(pbn[1:])]], float)
        return float(self.model.predict([demand], p, [self.regime])[0])

    def capacity_rps(self, t=None) -> float | None:
        if not isinstance(self.model, Queueing):
            return None
        return self.model.capacity_rps(self.pods_by_node(t), self.regime)

    # ---- twin v2: transient terms ----
    def _ready_pods(self, t=None):
        t = self.t if t is None else t
        ok = set(self.nodes_ready(t))
        return [p for p in self.pods if p[1] <= t and p[0] in ok]

    def _pod_p95(self, demand: float, t=None, ramp: float = 0.0) -> float:
        """Per-pod queueing with each pod's connection share; a pod's node is shared by up to
        NODE_MAX_PODS pods; a pod Ready for less than warm_s runs at warm_cap of its capacity.
        Overall p95 = the slowest pods that together carry >= MIN_SHARE of the traffic."""
        t = self.t if t is None else t
        ready = self._ready_pods(t)
        if not ready:
            return P95_CAP
        th = self.model.theta
        c, b0 = (th[1], th[3]) if self.regime == 1 else (th[0], th[2])
        b1, umax = th[4], th[5]
        tr = self.tr
        n_node = {}
        for p in ready:
            n_node[p[0]] = n_node.get(p[0], 0) + 1
        tot = sum(p[2] for p in ready) or 1.0
        de = demand + tr["k_ramp"] * max(0.0, ramp)
        lat = []
        for p in ready:
            age = t - p[1]
            wf = tr["warm_cap"] + (1 - tr["warm_cap"]) * min(1.0, age / tr["warm_s"]) if tr["warm_s"] > 0 else 1.0
            rho = de * (p[2] / tot) / (c * wf) * max(1.0, n_node[p[0]] / NODE_MAX_PODS)
            u = min(rho, umax)
            lat.append((b0 + b1 * u / (1 - u), p[2] / tot))
        lat.sort(reverse=True)
        cum = 0.0
        for v, sh in lat:
            cum += sh
            if cum >= MIN_SHARE:
                return min(v, P95_CAP)
        return min(lat[0][0], P95_CAP)

    def _rebalance(self, demand: float, prev: float, dt: float) -> None:
        """Connection-level balancing (Day 4 finding 1): new connections (new users, and reconnects
        after conn_life_s) spread evenly over the Ready pods; old ones stay where they are; the
        connections of removed / not-Ready pods reconnect evenly."""
        ready = self._ready_pods()
        for p in self.pods:
            if not (p[1] <= self.t and p[0] in set(self.nodes_ready())):
                p[2] = 0.0
        if not ready:
            return
        g = max(0.0, demand - prev) / demand if demand > 0 else 0.0
        life = self.tr["conn_life_s"]
        keep = (1 - g) * (math.exp(-dt / life) if life else 1.0) if life != 0 else 0.0
        a = sum(p[2] for p in ready)
        share_new = (1 - keep * a) / len(ready)
        for p in ready:
            p[2] = keep * p[2] + share_new

    def seed_demand(self, demand: float) -> None:
        self.d_hist = [(self.t, demand)]

    def step(self, demand: float, dt: float = 30.0) -> dict:
        self.t += dt
        if self.tr is not None:
            win = self.t - 30.0 - dt / 2          # the 1-min Prometheus window lags ~30 s
            self.d_hist = [(t0, v) for (t0, v) in self.d_hist if t0 >= win]
            prev = self.d_hist[0][1] if self.d_hist else demand    # demand ~30 s ago
            self.d_prev = prev
            self._rebalance(demand, self.d_hist[-1][1] if self.d_hist else demand, dt)   # growth this step
            raw = self._pod_p95(demand, ramp=demand - prev)
            self.raw_hist = [(t0, v) for (t0, v) in self.raw_hist if t0 >= win]
            p95 = max([raw] + [self.tr["lag"] * v for (_, v) in self.raw_hist])
            self.raw_hist.append((self.t, raw))
            self.d_hist.append((self.t, demand))
        else:
            p95 = self.p95_at(demand)
        cost = len(self.workers) * self.usd_h * dt / 3600
        self.cost_usd += cost
        return {"t": self.t, "demand": demand, "p95": p95, "risk": float(sla_risk(p95, self.sigma)),
                "violation": p95 > SLA, "cost_usd": cost, "pods": self.spec, "workers": len(self.workers)}


def simulate(state: dict, action: dict, horizon_s: int = 300, demand=None, step_s: int = 30,
             prices: dict | None = None) -> dict | None:
    """What-if: start from `state` (rps, replicas_spec, workers_ready, workers_joining, optional
    pods_server / pods_worker), apply `action` now (cooldowns are the caller's job), run `horizon_s`
    with `demand` = list of req/s per step (or constant state['rps']). Returns predicted p95 (max,
    end), SLA risk, expected seconds above the SLA, cost delta. None if the twin is not fitted."""
    twin = load()
    if twin is None or state.get("rps") is None or state.get("replicas_spec") is None:
        return None
    spec = int(state["replicas_spec"])
    workers = int(state.get("workers_ready") or 0)
    ps = state.get("pods_server", min(spec, NODE_MAX_PODS) if workers else spec)
    pw = state.get("pods_worker", spec - ps)
    usd = worker_usd_per_hour(prices)
    sim = TwinSim(pods_server=ps, pods_worker=pw, workers=workers, joining=int(state.get("workers_joining") or 0),
                  max_workers=state.get("max_workers", 2), cooldowns=False, usd_per_hour=usd or 0.0, twin=twin)
    w0 = len(sim.workers)
    status = sim.apply(action["action"], action.get("params") or {})
    then = action.get("then_replicas")     # node +1 plan: pods follow on the pass after the node is Ready
    ready0 = sim.workers_ready()
    n = max(1, int(horizon_s // step_s))
    path = list(demand) if demand is not None else []
    path = (path + [path[-1] if path else state["rps"]] * n)[:n]
    steps = []
    for x in path:
        if then and sim.workers_ready() > ready0 and sim.spec < then:
            sim.apply("scale_pods", {"replicas": then})
            then = None
        steps.append(sim.step(float(x), step_s))
    p95 = [s["p95"] for s in steps]
    risk = [s["risk"] for s in steps]
    return {"action": action["action"], "params": action.get("params") or {}, "apply": status,
            "then_replicas": action.get("then_replicas"),
            "horizon_s": n * step_s, "model": twin[2]["chosen"],
            "demand_max": round(max(path), 1), "p95_max_ms": round(max(p95) * 1000),
            "p95_end_ms": round(p95[-1] * 1000), "sla_risk_max": round(max(risk), 3),
            "violation_s_expected": round(sum(risk) * step_s), "pods_after": sim.spec,
            "workers_after": len(sim.workers),
            "capacity_rps_at_sla_end": None if sim.capacity_rps() is None else round(sim.capacity_rps(), 1),
            "usd_per_hour_delta": None if usd is None else round((len(sim.workers) - w0) * usd, 5),
            "usd_horizon": round(sim.cost_usd, 5)}


def what_if_line(sims: list[dict]) -> str:
    parts = []
    for s in sims:
        label = s["action"] + ("" if not s["params"] else " " + ",".join(f"{k}={v}" for k, v in s["params"].items()))
        if s.get("then_replicas"):
            label += f" (then pods -> {s['then_replicas']} when it is Ready)"
        parts.append(f"{label}: p95 max {s['p95_max_ms']} ms, SLA risk {s['sla_risk_max']:.2f}, "
                     f"~{s['violation_s_expected']} s above SLA, cost {s['usd_per_hour_delta']:+.4f} $/h"
                     if s["usd_per_hour_delta"] is not None else f"{label}: p95 max {s['p95_max_ms']} ms")
    return (f"digital twin ({sims[0]['model']} model, next {sims[0]['horizon_s']} s at up to "
            f"{sims[0]['demand_max']} req/s): " + "; ".join(parts))


# ============================ replay validation ============================

def replay() -> None:
    """Drive the twin with the measured demand of Day 4 a / a2 and the actions the agent really
    executed (at their real times); compare predicted vs measured p95 per loop pass, and the
    verifier's 'after' p95 (60 s after each action)."""
    twin = load()
    out = {}
    for run in ("a", "a2"):
        recs = [json.loads(line) for line in open(RESULTS / f"day4_{run}.jsonl")]
        t0 = ts(recs[0]["time"])
        st = recs[0]["state"]
        sim = TwinSim(pods_server=st["replicas_spec"], workers=0, t=t0, max_workers=1, cooldowns=False, twin=twin)
        passes, actions = [], []
        for i, r in enumerate(recs):
            t = ts(r["time"])
            if i:
                sim.step(r["demand"]["rps_1m"] or 0.0, t - sim.t)
            act = r.get("action") or {}
            dec = r["decision"]
            pred = sim.p95_at(r["demand"]["rps_1m"] or 0.0)
            passes.append({"t": r["time"][11:19], "demand": r["demand"]["rps_1m"], "p95": r["demand"]["p95"],
                           "pred": round(pred, 4), "pods": sim.spec, "pods_ready_by_node": sim.pods_by_node()})
            if act.get("status") == "success" and dec["action"] in ("scale_pods", "scale_nodes"):
                sim.apply(dec["action"], dec["params"])
                actions.append({"t": r["time"][11:19], "action": dec["action"], "params": dec["params"], "i": i})
        # verifier after-check: 60 s after each action = 2 passes later
        for a in actions:
            j = min(a["i"] + 2, len(passes) - 1)
            a.update(measured_p95_after=passes[j]["p95"], predicted_p95_after=passes[j]["pred"],
                     measured_before=passes[a["i"]]["p95"], predicted_before=passes[a["i"]]["pred"],
                     after_pass=passes[j]["t"])
        y = np.array([p["p95"] for p in passes])
        f = np.array([p["pred"] for p in passes])
        ramp = slice(0, 35)
        out[run] = {"passes": len(passes), "scores_all": scores(y, f), "scores_ramp_35": scores(y[ramp], f[ramp]),
                    "actions": actions, "timeline": passes}
        print(f"== {run}: {len(passes)} passes; all {out[run]['scores_all']}")
        print(f"   ramp (first 35 passes): {out[run]['scores_ramp_35']}")
        for a in actions:
            print(f"   {a['t']} {a['action']} {a['params']}: before meas {a['measured_before']:.3f} pred "
                  f"{a['predicted_before']:.3f}; after ({a['after_pass']}) meas {a['measured_p95_after']:.3f} "
                  f"pred {a['predicted_p95_after']:.3f}")
    REPLAY_FILE.write_text(json.dumps(out, indent=1))


# ============================ twin v2: transient terms ============================

V2_FILE = MODELS / "twin_v2.json"
V2_RESULT = RESULTS / "day6_twin_v2.json"
# connection lifetime (s) = RECONNECT_EVERY / requests per user per s (load-generator config, not fitted):
#   run a: keep-alive forever (no reconnect) -> None; a2: 20 requests at 349.4 req/s / 520 users = 0.672
#   req/s per user -> 29.8 s; trace nights (WAIT_MODE=throughput, 1 req/s per user): 20 s
CONN_LIFE = {"a": None, "a2": 20 / (349.4 / 520), "trace": 20.0}
# ordered simplest first: on a tie the simpler setting wins (strict < below)
V2_GRID = {"k_ramp": [0, 1, 2, 3, 4, 6, 8], "lag": [0, 0.5, 0.75, 0.9, 1.0],
           "warm_cap": [1.0, 0.75, 0.5, 0.25], "warm_s": [30, 60, 120]}


def replay_series(run: str, transient: dict | None, twin=None):
    """Measured vs predicted p95 per loop pass of a Day 4 run, driven by the measured demand and the
    actions the agent really executed at their real times."""
    twin = twin or load()
    recs = [json.loads(line) for line in open(RESULTS / f"day4_{run}.jsonl")]
    t0 = ts(recs[0]["time"])
    tr = None if transient is None else {**transient, "conn_life_s": CONN_LIFE[run]}
    sim = TwinSim(pods_server=recs[0]["state"]["replicas_spec"], workers=0, t=t0, max_workers=1, cooldowns=False,
                  twin=twin, transient=tr)
    y, f = [], []
    for i, r in enumerate(recs):
        d = r["demand"]["rps_1m"] or 0.0
        pred = sim.step(d, ts(r["time"]) - sim.t)["p95"] if i else sim.p95_at(d)
        if i == 0:
            sim.seed_demand(d)
        y.append(r["demand"]["p95"])
        f.append(pred)
        act = r.get("action") or {}
        dec = r["decision"]
        if act.get("status") == "success" and dec["action"] in ("scale_pods", "scale_nodes"):
            sim.apply(dec["action"], dec["params"])
    return np.array(y), np.array(f)


def steady_series(days=(8, 9), transient: dict | None = None, twin=None):
    """Night 3 validation days (8 pods, 4 + 4, never scaled), 15 s samples, demand = measured rate."""
    d = samples()
    d = d[(d.run == "night3") & (d.split == "val")].sort_values("timestamp")
    twin = twin or load()
    tr = None if transient is None else {**transient, "conn_life_s": CONN_LIFE["trace"]}
    sim = TwinSim(pods_server=4, pods_worker=4, workers=1, t=float(d.timestamp.iloc[0]), max_workers=1,
                  cooldowns=False, twin=twin, transient=tr)
    f = []
    for t, dem in zip(d.timestamp.values, d.demand.values):
        f.append(sim.step(float(dem), max(1.0, float(t) - sim.t))["p95"] if f else sim.p95_at(float(dem)))
        if len(f) == 1:
            sim.seed_demand(float(dem))
    return d.p95.values, np.array(f)


def fit_v2() -> None:
    """Calibrate the transient terms on Day 4 run a (all 79 passes, including the connection
    imbalance that v1 had to exclude), check once on a2, and check that steady load is not hurt
    (Night 3 validation days). Rule fixed in advance: lowest run-a p95 MAE on the grid."""
    import itertools
    twin = load()
    keys = list(V2_GRID)
    best, rows = None, []
    for vals in itertools.product(*V2_GRID.values()):
        tr = dict(zip(keys, vals))
        if tr["warm_cap"] == 1.0 and tr["warm_s"] != V2_GRID["warm_s"][0]:
            continue                       # no warm-up: warm_s is irrelevant
        y, f = replay_series("a", tr, twin)
        mae = float(np.abs(f - y).mean() * 1000)
        rows.append({**tr, "mae_ms": round(mae, 1)})
        if best is None or mae < best[1] - 1e-9:
            best = (tr, mae)
    tr = best[0]
    print("calibrated on run a:", tr, round(best[1], 1), "ms;", len(rows), "grid points")
    out = {"rule": "grid search, lowest p95 MAE on Day 4 run a (all passes; ties -> simpler setting); a2 = "
                   "check (not used for choosing); Night 3 val days = steady-load check",
           "grid": V2_GRID, "conn_life_s": CONN_LIFE, "chosen": tr, "grid_points": len(rows)}
    structure_only = {"k_ramp": 0, "lag": 0, "warm_cap": 1.0, "warm_s": 30}   # only connection balancing
    for name, tv in (("v1", None), ("v2_connections_only", structure_only), ("v2", tr)):
        res = {}
        for run in ("a", "a2"):
            y, f = replay_series(run, tv, twin)
            res[f"day4_{run}"] = scores(y, f)
            res[f"day4_{run}_ramp35"] = scores(y[:35], f[:35])
        y, f = steady_series(transient=tv, twin=twin)
        res["night3_val_steady"] = scores(y, f)
        out[name] = res
        print(name, json.dumps({k: (v["p95_mae_ms"], v["sla_violations_true"], v["sla_violations_pred"],
                                    v["sla_recall"], v["sla_precision"]) for k, v in res.items()}))
    # ablation: drop one term at a time from the chosen v2 (run a / a2 MAE)
    abl = {}
    for k, off in (("k_ramp", 0), ("lag", 0), ("warm_cap", 1.0)):
        tv = {**tr, k: off}
        abl[f"without_{k}"] = {r: round(float(np.abs(np.subtract(*replay_series(r, tv, twin)[::-1])).mean() * 1000), 1)
                               for r in ("a", "a2")}
    out["ablation_mae_ms"] = abl
    print("ablation", abl)
    for run in ("a", "a2"):
        y, f1 = replay_series(run, None, twin)
        _, f2 = replay_series(run, tr, twin)
        out[f"timeline_{run}"] = [{"i": i, "measured": round(float(a), 4), "v1": round(float(b), 4),
                                   "v2": round(float(c), 4)} for i, (a, b, c) in enumerate(zip(y, f1, f2))]
    MODELS.mkdir(exist_ok=True)
    V2_FILE.write_text(json.dumps({**tr, "conn_life_s": CONN_LIFE["trace"],
                                   "note": "twin v2 transient terms (fit_v2); conn_life_s for the live loadgen"}, indent=1))
    V2_RESULT.write_text(json.dumps(out, indent=1))


def load_v2() -> dict | None:
    return json.loads(V2_FILE.read_text()) if V2_FILE.exists() else None


def demo() -> None:
    state = {"rps": 160.0, "replicas_spec": 4, "workers_ready": 0, "workers_joining": 0}
    path = [160 + 6 * i for i in range(10)]
    sims = [simulate(state, a, 300, path) for a in
            ({"action": "wait"}, {"action": "scale_pods", "params": {"replicas": 5}},
             {"action": "scale_nodes", "params": {"delta": 1}, "then_replicas": 7})]
    for s in sims:
        print(s)
    print(what_if_line(sims))


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "fit"
    {"measure": measure, "fit": fit, "replay": replay, "demo": demo, "fit_v2": fit_v2}[cmd]()
