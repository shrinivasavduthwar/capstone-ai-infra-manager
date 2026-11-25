"""Rules v2 scaling policy (Day 6 v2). Pure logic: observation dict in, one action out. No I/O.

Why (ml/rl2.py diagnose, twin v2, train + val episodes): rules v1 lost most SLA minutes because the
pods did not follow a Ready worker fast enough (target at 70 % of the per-pod capacity, one step at a
time) and because the worker was Ready only ~9 min before the demand exceeded the server (AWS-like
target tracking: ~15 min). AWS-like also scales in slowly. Rules v2 therefore:

  1. headroom: a node we pay for anyway runs its full pods. The server is always on, so its pods
     are free: keep server_max_pods there. On a Ready worker, pods follow at once (pods_mode "full"),
     or only as many as the demand needs at target_util (pods_mode "need")
  2. earlier node: request the worker when the demand projected over the node-join time
     (rps + trend x lookahead) OR the conservative forecast peak in the next 10 min exceeds
     node_up_frac x the server's planned capacity
  3. slower scale-down: remove the worker only when the last down_window_min minutes AND the forecast
     for the next 20 min stay below down_frac x the server's planned capacity
  4. safety: p95 above the SLA with room on the Ready nodes -> pods to what the nodes can run now

Observation keys: rps_1m, rps_5m, p95, forecast (monitoring forecast dict or None), spec, workers,
workers_ready, workers_joining, demand_window (list of rps_1m over the last down_window_min minutes),
in_cooldown (callable (action, params) -> bool).
"""
import math
from dataclasses import asdict, dataclass

from core.config import settings


@dataclass
class RulesV2Params:
    pods_mode: str = "full"        # "full" (4 per Ready node) | "need" (demand / (per_pod x target_util))
    target_util: float = 0.7
    node_up_frac: float = 0.6
    lookahead_s: float = 120.0     # node join (45 s measured) + pods + one loop pass, rounded up
    down_window_min: int = 20
    down_frac: float = 0.4
    max_workers: int = 1
    # candidate c1: forecast window for the WORKER request only (s). None = the whole 10-min forecast (c0).
    node_fc_horizon_s: float | None = None
    # candidate c1b: app copies while a worker is Ready (None = server_max_pods per Ready machine, c0 / c1)
    pods_with_worker: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)


class RulesV2:
    name = "rules_v2"

    def __init__(self, p: RulesV2Params | None = None):
        self.p = p or RulesV2Params()

    def server_cap(self) -> float:
        return settings.per_pod_rps * settings.server_max_pods

    def room(self, nodes_ready: int) -> int:
        """App copies the Ready machines run ("full"). c0 / c1: server_max_pods per Ready machine (as validated).
        c1b (pods_with_worker set): while at least one worker is Ready, that many copies (capped by max_pods);
        server only: unchanged. Measured in pilot1: the baselines' 6 copies on the server served more traffic at a
        lower p95 than our 4 at the spike (docs/candidates_offline.md section 4)."""
        base = settings.server_max_pods * nodes_ready
        if self.p.pods_with_worker is not None and nodes_ready >= 2:
            return int(min(settings.max_pods, max(base, self.p.pods_with_worker)))
        return base

    def pods_target(self, o: dict, nodes_ready: int, demand: float) -> int:
        full = self.room(nodes_ready)
        if self.p.pods_mode == "full":
            t = full
        else:
            need = math.ceil(demand / (settings.per_pod_rps * self.p.target_util))
            t = max(settings.server_max_pods, need)       # server pods are free
        return int(max(settings.min_pods, min(settings.max_pods, full, t)))

    def forecast_peak(self, o: dict, minutes: int) -> float | None:
        fc = o.get("forecast") or {}
        if not fc.get("usable"):
            return None
        rps = fc.get("rps") or []
        n = max(1, int(minutes * 60 / 15))               # forecast points are 15 s apart
        mae = fc.get("val_mae_at_peak") or 0.0
        return max(0.0, max(rps[:n]) - mae) if rps else fc.get("demand_peak_conservative")

    def node_forecast(self, o: dict, fc10: float | None) -> tuple[float | None, str]:
        """The forecast term of the worker request. c0 (node_fc_horizon_s None): the 10-min conservative peak, with
        the original reason text. c1: the conservative peak of the next node_fc_horizon_s only (the curve's first
        points minus the same validation margin); no curve recorded -> no forecast term (projection only)."""
        h = self.p.node_fc_horizon_s
        if h is None:
            return fc10, "forecast "
        fc = o.get("forecast") or {}
        if not fc.get("usable") or not fc.get("rps"):
            return None, f"forecast next {h:.0f} s "
        return self.forecast_peak(o, h / 60), f"forecast next {h:.0f} s "

    def decide(self, o: dict) -> tuple[str, dict, str]:
        p, cap = self.p, self.server_cap()
        rps, rps5 = o["rps_1m"], o.get("rps_5m") or o["rps_1m"]
        trend_per_s = (rps - rps5) / 120.0                # 1-min vs 5-min mean are ~2 min apart
        projected = rps + max(0.0, trend_per_s) * p.lookahead_s
        fc10 = self.forecast_peak(o, 10)
        planned = max(projected, fc10 or 0.0)
        fc_node, node_label = self.node_forecast(o, fc10)
        planned_node = max(projected, fc_node or 0.0)
        nodes_ready = 1 + o["workers_ready"]
        cool = o["in_cooldown"]

        # 4. safety first: SLA breached and the Ready nodes can run more pods
        room = self.room(nodes_ready)
        if o.get("p95") is not None and o["p95"] > settings.sla_p95_seconds and o["spec"] < room \
                and not cool("scale_pods", {"replicas": room}):
            return "scale_pods", {"replicas": room}, f"p95 {o['p95']:.3f} s above the SLA: pods -> {room} now"

        # 2. earlier node request
        if o["workers"] < p.max_workers and planned_node > p.node_up_frac * cap and not cool("scale_nodes", {"delta": 1}):
            return ("scale_nodes", {"delta": 1},
                    f"planned demand {planned_node:.0f} req/s (projected {projected:.0f}, {node_label}"
                    f"{'n/a' if fc_node is None else f'{fc_node:.0f}'}) > {p.node_up_frac:.0%} of the server's {cap:.0f}")

        # 1. pods follow the Ready nodes
        target = self.pods_target(o, nodes_ready, max(planned, rps))
        if target > o["spec"] and not cool("scale_pods", {"replicas": target}):
            return "scale_pods", {"replicas": target}, f"pods {o['spec']} -> {target} ({p.pods_mode}, {nodes_ready} Ready node(s))"

        # pods beyond what the Ready nodes can run (after a worker was removed): back to the server's
        if o["spec"] > room and not o["workers_joining"] and not cool("scale_pods", {"replicas": room}):
            return "scale_pods", {"replicas": room}, f"pods {o['spec']} -> {room}: only {nodes_ready} Ready node(s)"

        # 3. slow scale-down of the worker
        if o["workers"] and o["workers_ready"] == o["workers"]:
            window = o.get("demand_window") or []
            fc20 = self.forecast_peak(o, 20)
            calm = len(window) >= p.down_window_min * 2 and max(window) < p.down_frac * cap \
                and (fc20 is None or fc20 < p.down_frac * cap)
            if calm and not cool("scale_nodes", {"delta": -1}):
                return ("scale_nodes", {"delta": -1},
                        f"demand below {p.down_frac:.0%} of the server's {cap:.0f} req/s for {p.down_window_min} min"
                        + ("" if fc20 is None else f" and forecast {fc20:.0f} req/s for the next 20 min"))
        # pods down to what the remaining nodes need (only "need" mode, only when calm)
        if p.pods_mode == "need" and target < o["spec"] and o["workers"] == o["workers_ready"]:
            window = o.get("demand_window") or []
            if window and max(window) < 0.5 * o["spec"] * settings.per_pod_rps * p.target_util \
                    and not cool("scale_pods", {"replicas": target}):
                return "scale_pods", {"replicas": target}, f"pods {o['spec']} -> {target}: demand calm"
        return "wait", {}, "no change"
