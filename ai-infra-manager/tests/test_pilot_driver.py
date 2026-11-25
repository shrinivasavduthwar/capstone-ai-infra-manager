"""experiments/pilot.py driver options for the final protocol (no cluster): candidate settings on the loop, methods
without the warm-up day (SKIP_W), the measured tail, and that the pilot schedule is unchanged without them."""
import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(monkeypatch, **env):
    for k in ("METHODS", "SKIP_W", "TAIL_S", "TEST"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.syspath_prepend(str(ROOT / "experiments"))
    sys.modules.pop("pilot", None)
    return importlib.import_module("pilot")


def test_pilot_schedule_unchanged_by_default(monkeypatch):
    p = load(monkeypatch)
    starts, d, end = p.schedule(1000)
    assert p.METHODS == ["a", "b", "c"] and p.TAIL_S == 0 and not p.SKIP_W
    assert starts == {"a": 1000, "b": 1000 + 7500, "c": 1000 + 15000}            # 2 days + 300 s gap each
    assert all(d[m] == starts[m] + 3600 for m in starts) and end == 1000 + 22500


def test_validation_schedule_b_without_warmup_and_tail(monkeypatch):
    p = load(monkeypatch, METHODS="b,c0,c1,c1b", SKIP_W="b", TAIL_S="1200")
    starts, d, end = p.schedule(0)
    assert d["b"] == 0 and starts["b"] == -3600                    # b starts at D: Locust plays D at once
    assert starts["c0"] == 3600 + 1200 + 300 and d["c0"] == starts["c0"] + 3600
    total = (3600 + 1200 + 300) + 3 * (3600 + 3600 + 1200 + 300)
    assert end == total and total / 3600 == pytest.approx(8.67, abs=0.01)   # 8 h 40 (protocol section 8)


def test_candidate_settings_on_the_loop(monkeypatch):
    p = load(monkeypatch)
    assert [p.kind(m) for m in ("a", "b", "c", "c0", "c1", "c1b")] == ["a", "b", "c", "c", "c", "c"]
    assert p.cand_env("c1b") == [{"name": "NODE_FORECAST_HORIZON_S", "value": "180"}, {"name": "PODS_WITH_WORKER", "value": "10"}]
    assert p.cand_env("c1") == [{"name": "NODE_FORECAST_HORIZON_S", "value": "180"}, {"name": "PODS_WITH_WORKER", "$patch": "delete"}]
    assert p.cand_env("c0") == p.cand_env(None) == p.cand_env("c") == [
        {"name": "NODE_FORECAST_HORIZON_S", "$patch": "delete"}, {"name": "PODS_WITH_WORKER", "$patch": "delete"}]


def test_candidate_env_names_are_real_settings():
    from core.config import Settings
    for name in ("NODE_FORECAST_HORIZON_S", "PODS_WITH_WORKER"):
        assert name.lower() in Settings.model_fields


def test_test_mode_caps_the_tail(monkeypatch):
    p = load(monkeypatch, TEST="1", TAIL_S="1200", METHODS="b,c1", SKIP_W="b")
    assert (p.W_S, p.D_S, p.TAIL_S) == (240, 480, 120)


def test_validation_trace_days_and_tail():
    t = json.loads((ROOT / "experiments" / "traces" / "validation_trace.json").read_text())
    assert t["days"] == ["2026-11-10", "2026-11-11"] and t["tail"]["steps"] == 80
    assert len(t["target_rps"]) == 2 * 240 + 80 and t["spike"]["day_index"] == 1


# ---------------- the fixed selection rule (experiments/final_select.py) ----------------

def rep(**ms):
    return {"methods": {m: {"D_tail": {"sla_violation_s": v[0], "web_worker_usd": v[1], "web_worker_hours": v[1] / 0.0923,
                                       "p95_max_ms": v[2]}} for m, v in ms.items()}}


def test_selection_lowest_cost_with_sla_no_worse_than_b():
    from experiments.final_select import select
    r = select(rep(b=(30, 0.070, 200), c0=(15, 0.071, 240), c1=(30, 0.062, 245), c1b=(45, 0.055, 190)))
    assert r["choice"] == "c1"                                   # c1b is cheaper but its SLA is worse than b's


def test_selection_three_percent_tie_goes_to_lower_p95_max():
    from experiments.final_select import select
    r = select(rep(b=(0, 0.070, 200), c0=(0, 0.071, 240), c1=(0, 0.0620, 245), c1b=(0, 0.0635, 205)))
    assert r["choice"] == "c1b" and "tie-break" in r["steps"][-1]    # 0.0635 is within 3 % of 0.0620
    r = select(rep(b=(0, 0.070, 200), c0=(0, 0.071, 240), c1=(0, 0.0620, 245), c1b=(0, 0.0640, 205)))
    assert r["choice"] == "c1"                                   # 0.0640 - 0.0620 > 3 % of 0.0620


def test_selection_none_eligible():
    from experiments.final_select import select
    assert select(rep(b=(0, 0.07, 200), c0=(30, 0.07, 240), c1=(30, 0.06, 245), c1b=(60, 0.06, 190)))["choice"] == "c1"
    assert select(rep(b=(0, 0.07, 200), c0=(30, 0.07, 240), c1=(45, 0.06, 245), c1b=(60, 0.06, 190)))["choice"] == "c0"


def test_selection_missing_candidate_is_not_eligible():
    from experiments.final_select import select
    r = select(rep(b=(0, 0.07, 200), c0=(0, 0.071, 240), c1=(0, 0.062, 245)))         # c1b did not complete
    assert r["choice"] == "c1" and r["candidates"]["c1b"] is None


def test_report_does_not_charge_the_boundary_worker_still_listed_at_d_start():
    import pandas as pd
    from experiments.pilot_report import window_metrics
    # D starts: the W worker is terminating (listed 2, desired 1) for 4 samples; later the method adds a worker
    inst = [2, 2, 2, 2, 1, 1, 1, 2, 2, 2]
    des = [1, 1, 1, 1, 1, 1, 2, 2, 2, 2]
    x = pd.DataFrame({"time": [f"t{i}" for i in range(10)], "asg_instances": inst, "asg_desired": des,
                      "replicas_spec": [3] * 10, "p95": [0.1] * 10, "rps": [50] * 10, "errors_5xx": [0] * 10})
    m = window_metrics(x, [], 0.0923)
    assert m["web_worker_hours"] == round(3 * 15 / 3600, 3)            # only the method's own worker (3 samples)
    x2 = x.assign(asg_instances=[1, 1, 1, 1, 1, 1, 1, 2, 2, 2])        # b: no boundary worker -> same result
    assert window_metrics(x2, [], 0.0923)["web_worker_hours"] == m["web_worker_hours"]


@pytest.mark.parametrize("manifest", ["deploy/pilot/pilot-job.yaml", "deploy/planb/planb-job.yaml"])
def test_teardown_account_may_evict_wherever_a_drain_meets_pods(manifest):
    """Every apply of these manifests REPLACES the Roles' rules, so the eviction rights must live in the files
    (pilot1 action 6560: ai-manager; valtest 2026-11-25 action 9517: loadgen; boundary drains: demo)."""
    import yaml
    import re
    text = re.sub(r"\$\{\w+\}", "x", (ROOT / manifest).read_text())   # envsubst placeholders
    docs = [d for d in yaml.safe_load_all(text) if d and d.get("kind") == "Role"
            and d["metadata"]["name"] == "ai-manager-planb"]
    evict = {d["metadata"]["namespace"] for d in docs
             if any("pods/eviction" in r.get("resources", []) and "create" in r.get("verbs", []) for r in d["rules"])}
    assert evict >= {"demo", "loadgen", "ai-manager"}
