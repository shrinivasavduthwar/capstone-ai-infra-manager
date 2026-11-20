"""Monitoring agent: turns one metrics snapshot into normal / warning / critical.

Read-only. Thresholds come from core.config (th_* settings).
`forecast` (ml/forecast.py, LSTM, next 10 min) and `anomaly_score` (ml/anomaly.py, Isolation
Forest) are filled when the loop passes them in (Day 5). An anomaly is listed in `problems` as
evidence only: it never changes the status and never triggers an action by itself.

    evaluate(snapshot, forecast=None, anomaly=None) -> AgentReport     pure function, used by tests
    run() -> AgentReport                  takes a live snapshot first
"""

from core.config import settings
from core.schemas import AgentReport

RANK = {"normal": 0, "warning": 1, "critical": 2}


def level(value: float | None, thresholds: tuple[float, float]) -> str | None:
    if value is None:
        return None                                   # no data: not judged
    warning, critical = thresholds
    return "critical" if value >= critical else "warning" if value >= warning else "normal"


def derived_values(snap: dict) -> dict[str, float | None]:
    """The values that get a status, all as fractions or seconds."""
    replicas = snap.get("replicas") or 0
    memory = snap.get("memory_bytes")
    disk = snap.get("data_disk_max_bytes")
    logins = snap.get("login_failures_by_ip") or {}
    return {
        "cpu_util": snap.get("cpu_util"),
        "mem_util": memory / (replicas * settings.pod_memory_limit_bytes) if memory and replicas else None,
        "p95_latency": snap.get("p95_latency"),
        "data_disk": disk / settings.data_disk_limit_bytes if disk is not None else None,
        "node_disk": snap.get("node_disk_used_frac"),
        "node_cpu": snap.get("node_cpu_busy"),
        "login_fail_rate_max": max(logins.values(), default=None) if logins else None,
    }


THRESHOLDS = {
    "cpu_util": "th_cpu_util", "mem_util": "th_mem_util", "p95_latency": "th_p95_latency",
    "data_disk": "th_data_disk", "node_disk": "th_node_disk", "node_cpu": "th_node_cpu",
    "login_fail_rate_max": "th_login_fail_rate",
}
INFO_ONLY = ("cpu_cores", "request_rate", "memory_bytes", "net_rx_bytes", "net_tx_bytes",
             "replicas", "replicas_spec", "restarts", "worker_nodes", "ec2_server_cpu")


FORECAST_KEYS = ("model", "usable", "why", "made_at", "horizon_s", "rps_now", "rps_peak", "peak_in_s",
                 "demand_peak_conservative", "val_mae_at_peak", "complete", "fresh",
                 "trusted", "why_untrusted", "backtest_mae", "error_ratio", "pattern_dev")


def summarize_forecast(fc: dict | None) -> dict | None:
    return None if not fc else {k: fc.get(k) for k in FORECAST_KEYS if k in fc}


def evaluate(snap: dict, forecast: dict | None = None, anomaly: dict | None = None) -> AgentReport:
    values = derived_values(snap)
    judged = {}
    for name, key in THRESHOLDS.items():
        th = getattr(settings, key)
        judged[name] = {"value": values[name], "status": level(values[name], th),
                        "warning": th[0], "critical": th[1]}
    statuses = [m["status"] for m in judged.values() if m["status"]]
    overall = max(statuses, key=RANK.get, default="normal")

    logins = snap.get("login_failures_by_ip") or {}
    findings = {
        "metrics": judged,
        "info": {k: snap.get(k) for k in INFO_ONLY},
        "top_login_failure_ip": max(logins, key=logins.get) if logins else None,
        "problems": [f"{n}={m['value']:.3g} is {m['status']} (warning {m['warning']}, critical {m['critical']})"
                     for n, m in judged.items() if m["status"] in ("warning", "critical")],
        "missing": [n for n, m in judged.items() if m["status"] is None],
        "source_errors": snap.get("errors") or {},
        "forecast": summarize_forecast(forecast),            # ml/forecast.py (LSTM, 10 min ahead)
        "anomaly_score": anomaly,                            # ml/anomaly.py (Isolation Forest)
        "snapshot_ts": snap.get("ts"),
    }
    if anomaly and anomaly.get("anomalous"):
        unusual = ", ".join(f"{k}={v}" for k, v in (anomaly.get("unusual_features") or {}).items()) or "no single feature"
        findings["problems"].append(f"anomaly score {anomaly['score']} above {anomaly['threshold']} "
                                    f"(evidence only; unusual: {unusual})")
    # Confidence = share of thresholded metrics that actually had data.
    confidence = round(len(statuses) / len(judged), 2)
    return AgentReport(agent="monitoring", status=overall, findings=findings,
                       proposed_action=None, confidence=confidence)


def run(snapshot: dict | None = None) -> AgentReport:
    if snapshot is None:
        from core.metrics import get_current_metrics
        snapshot = get_current_metrics()
    return evaluate(snapshot)
