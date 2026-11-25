"""All settings in one place, read from ai-infra-manager/.env (or the environment).

Usage:  from core.config import settings
Check:  python -m core.config      (prints the settings, hides the password)
"""

from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent      # ai-infra-manager/

Mode = Literal["manual", "recommend", "autonomous"]
ALLOWED_ACTIONS = ("scale_pods", "restart_pod", "rollback", "scale_nodes", "replace_node", "block_ip", "wait")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # Data sources
    prometheus_url: str = "http://localhost:9090"
    aws_region: str = "ap-south-1"
    server_name_tag: str = "capstone-server"

    # Cluster objects (shared names)
    k8s_namespace: str = "demo"
    k8s_deployment: str = "web"
    asg_name: str = "capstone-workers"
    audit_bucket: str

    # Database
    database_url: str

    # Guardrails
    mode: Mode = "recommend"
    dry_run: bool = False
    min_pods: int = 1
    max_pods: int = 10
    min_nodes: int = 0
    max_nodes: int = 2
    # Live demand forecast (ml/forecast_night3.py). "lstm_night3" = LSTM with time of day + seasonal
    # input (Night 3); "seasonal_naive" = the value one (compressed) day earlier. Needs one full day
    # of history in Prometheus, otherwise there is no forecast (reactive scaling only).
    # Since 2026-11-20 seasonal_naive: the LSTM's inputs include configuration-dependent features (server CPU busy,
    # p95) that shift when the agent itself moves / scales pods (controller-induced feature shift, measured on Day 7:
    # MAE 10.3 -> 16.5 on the same days; pipeline parity confirmed, ml/forecast_parity.py). lstm_night3 stays selectable.
    # Candidate c2 (2026-11-25): "lstm_demand_only" = plan c's demand-only LSTM (request rate + time of day only),
    # margins / trust gate calibrated on Night 3 validation only (ml/forecast_demand_only.py).
    forecaster: Literal["lstm_night3", "seasonal_naive", "lstm_demand_only"] = "seasonal_naive"
    # Candidate c1 (2026-11-25): how far ahead the forecast may request a WORKER (rules v2 step 2 and the twin
    # override's add-a-worker branch). None = the whole 10-min forecast (c0, unchanged). 180 s = the longest measured
    # request -> first web pod Ready on a new worker (129.7 s, Day 4; pilot1 78 s) + one 30-s loop pass, rounded up
    # to a whole minute. Pod targets, scale-down and the PPO features keep the 10-min forecast.
    node_forecast_horizon_s: float | None = None
    # Candidate c1b (2026-11-25): app copies while at least one web worker is Ready (rules v2 "full" target, the SLA
    # safety rule, the twin override). None = server_max_pods per Ready machine (c0 / c1: 8 with one worker).
    # 10 = the guardrail maximum; with no worker nothing changes (4 on the server).
    pods_with_worker: int | None = None
    # Live scaling policy (Day 7): hybrid_p1 = rules v2 + forecast own scale-up (+ twin safety override),
    # PPO owns worker removal (chosen on validation, confirmed on Night 4); rules_v2 = one setting away;
    # rules = the Day 4 capacity model (v1). Missing / failing PPO -> rules v2 for scale-down, said in the reasons.
    decision_policy: Literal["hybrid_p1", "rules_v2", "rules"] = "hybrid_p1"
    hybrid_model: str = "ml/models/rl_hybrid_p1_seed0.zip"
    # Backend API (Day 7): JWT_SECRET only from .env (never committed); empty = random per process
    jwt_secret: str = ""
    jwt_ttl_minutes: int = 720
    api_ws_poll_seconds: float = 1.0          # WebSocket event stream: how often new DB rows are pushed
    stratus_tick_seconds: float = 5.0         # dashboard live metrics from Prometheus (never more than 1 Hz)
    forecast_day_seconds: int = 3600         # one compressed day (Night 3: 60 min)
    forecast_day_origin_epoch: float = 0.0   # UTC epoch where a day starts (replays: TRACE_START)
    cooldown_seconds: int = 120              # recovery actions (rollback, restart_pod, replace_node)
    cooldown_scale_up_seconds: int = 45      # scale_pods up (core/cooldown.py has the rules)
    cooldown_scale_down_seconds: int = 240   # scale_pods down and scale_nodes -1
    cooldown_nodes_seconds: int = 120        # scale_nodes +1
    verify_after_seconds: int = 60
    # Day 7 fixes (fault regression 2026-11-19)
    # One active loop (core/actions.py lease): the loop CLI sets require_loop_lease; LOOP_LOCATION = where it runs
    loop_location: Literal["laptop", "cluster"] = "laptop"
    require_loop_lease: bool = False
    pass_budget_seconds: float = 30.0        # a pass should finish within one interval; overruns are logged
    collector_timeout_seconds: float = 15.0  # cost / security / forecast / anomaly: the pass never waits longer
    trivy_timeout_seconds: int = 600         # background Trivy scan time box (container killed after this)
    known_good_after_seconds: int = 300      # a revision is "known good" after this long healthy (rollback target)
    # Forecast trust gate (proactive scaling only when the forecaster is right NOW). Thresholds chosen on
    # Night 3 VALIDATION days (ml/forecast_night3.py `trust`), see experiments/results/day7_live.md.
    # per model: (max error_ratio = backtest MAE of the last 10 min / mean validation MAE,
    #             max pattern_dev = |last 10 min - same 10 min one day earlier| / level), both val p99 rounded up
    forecast_trust_thresholds: dict[str, tuple[float, float]] = {"lstm_night3": (2.2, 0.19),
                                                                  "seasonal_naive": (2.7, 0.19),
                                                                  # c2_demand_only_calibration.json (val p99)
                                                                  "lstm_demand_only": (2.4, 0.19)}

    # Monitoring thresholds: (warning, critical). A value >= threshold gets that status.
    # cores used / cores requested. 2026-11-25 (docs/agent_severity_review.md, fix M1): a copy at its measured
    # response-time limit uses ~2x its 200m request (capacity.csv), so 0.7 / 0.9 flagged light load as critical
    # (634 of 635 critical passes had p95 within the SLA). Now 80 % / 95 % of that ~2x. Display only: no decision
    # reads the monitoring status.
    th_cpu_util: tuple[float, float] = (1.6, 1.9)
    th_mem_util: tuple[float, float] = (0.80, 0.90)        # memory / (replicas x 256Mi limit)
    th_p95_latency: tuple[float, float] = (0.25, 0.30)     # seconds; SLA is 300 ms
    th_data_disk: tuple[float, float] = (0.70, 0.90)       # fullest /data / 200Mi emptyDir limit
    th_node_disk: tuple[float, float] = (0.80, 0.90)       # root disk used fraction
    th_node_cpu: tuple[float, float] = (0.80, 0.95)        # node CPU busy fraction
    th_login_fail_rate: tuple[float, float] = (0.5, 2.0)   # failures/s from one source IP
    pod_memory_limit_bytes: int = 256 * 1024 * 1024
    data_disk_limit_bytes: int = 200 * 1024 * 1024
    sla_p95_seconds: float = 0.30

    # Failure detection
    replica_dip_seconds: int = 60          # available < desired this long (no planned change) = failure
    new_pod_window_seconds: int = 120      # pods younger than this, created without a planned change
    planned_change_window_seconds: int = 180   # deployment spec changes within this window are planned
    recent_image_change_minutes: int = 30  # current ReplicaSet younger than this = "new image"
    node_join_grace_seconds: int = 300     # ASG instance without a k8s node for longer = missing

    # Measured capacity (run overload1, CLAUDE.md "Measured capacity"): ~52 req/s per pod within
    # the 300 ms SLA; the m7i-flex.large server saturates at 4 pods (~226 req/s).
    per_pod_rps: float = 52.0
    server_max_pods: int = 4
    target_utilisation: float = 0.7        # plan for 70% of measured capacity (headroom)
    pods_per_worker: int = 4               # ASSUMED (same as the server) until measured on Day 8
    cost_min_pods: int = 2                 # cost agent never proposes fewer (availability), >= min_pods
    idle_window_minutes: int = 10          # over-provisioned / idle must hold this long
    idle_node_cpu: float = 0.20            # worker CPU busy below this = idle
    experiment_namespaces: tuple[str, ...] = ("loadgen",)   # nodes running these are never "idle"
    # A worker labelled (and tainted NoSchedule) capstone/loadgen=true runs only Locust: web
    # cannot use it, and scale_nodes -1 / replace_node must never remove it.
    loadgen_node_label: str = "capstone/loadgen"
    price_cache_hours: float = 24.0

    # block_ip guardrails. Never block private, loopback, link-local, CGNAT, cluster or VPC
    # ranges, nor the operator's own ranges (also read live from capstone-sg ingress rules).
    # Documentation ranges (198.51.100.0/24 etc., used by faults.sh brute-force) ARE blockable.
    never_block_cidrs: tuple[str, ...] = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                                          "169.254.0.0/16", "100.64.0.0/10", "0.0.0.0/8", "224.0.0.0/4",
                                          "::1/128", "fc00::/7", "fe80::/10")
    operator_cidrs: tuple[str, ...] = ("49.36.32.0/24", "106.192.221.0/24")   # home + hotspot (setup.sh network)
    security_group_name: str = "capstone-sg"
    block_ip_max_ttl_minutes: int = 60
    block_ip_max_entries: int = 20
    block_ip_cooldown_seconds: int = 30
    blocklist_configmap: str = "web-blocklist"

    @model_validator(mode="after")
    def check_limits(self):
        if not (1 <= self.min_pods <= self.max_pods):
            raise ValueError("need 1 <= MIN_PODS <= MAX_PODS")
        if not (0 <= self.min_nodes <= self.max_nodes):
            raise ValueError("need 0 <= MIN_NODES <= MAX_NODES")
        return self


settings = Settings()


if __name__ == "__main__":
    for key, value in settings.model_dump().items():
        if key == "database_url":
            value = value.split("@")[-1]          # hide user:password
        elif key == "jwt_secret":
            value = "(set)" if value else "(not set)"   # never print secrets
        print(f"{key:22} {value}")
