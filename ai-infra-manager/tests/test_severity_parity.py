"""Agent severity fixes (2026-11-25, docs/agent_severity_review.md M1 + S1) change DISPLAY ONLY.

Proof on RECORDED passes: the 128 loop passes of pilot1 (experiments/results/pilot_pilot1/db_loop_passes.csv, read
only) are replayed through the real DecisionAgent (hybrid_p1) twice, in order, with fresh agents:
  A. the statuses as recorded (monitoring / security critical, the old calibration)
  B. the statuses the fixed agents give (monitoring from the new CPU limits, security = threats only + posture apart)
with every finding the decision reads (forecast, anomaly, proposals, vetoes, demand, state) identical. Every decision
(action, params, reasons) must be identical. Plus the new statuses themselves on the live fixtures.
"""
import copy
import csv
import json
from datetime import datetime
from pathlib import Path

import pytest

from agents import decision as dec
from agents import monitoring, security
from core.config import settings
from core.schemas import AgentReport

ROOT = Path(__file__).resolve().parents[1]
PASSES = ROOT / "experiments" / "results" / "pilot_pilot1" / "db_loop_passes.csv"
SEC_OBS = json.loads((Path(__file__).parent / "fixtures" / "security_obs_live.json").read_text())


def recorded():
    csv.field_size_limit(10 ** 9)
    with PASSES.open() as f:
        return [(datetime.fromisoformat(r["ts"].replace(" ", "T").replace("+00", "+00:00")), json.loads(r["summary"]))
                for r in csv.DictReader(f)]


def inp_of(s: dict, variant: str) -> dict:
    mon, sec = s.get("monitoring") or {}, s.get("security") or {}
    mon_status = mon.get("status") if variant == "A" else "normal"
    sec_status = sec.get("status") if variant == "A" else "normal"
    sec_findings = {"proposals": [{"action": a, "params": p, "confidence": 0.9} for a, p in sec.get("proposals") or []],
                    "vetoes": [], "counts": sec.get("counts")}
    if variant == "B":
        sec_findings.update(posture_status="critical", posture_counts=sec.get("counts"))
    rep = lambda agent, status="normal", findings=None: AgentReport(agent=agent, status=status, confidence=1.0,  # noqa: E731
                                                                    findings=findings or {"proposals": [], "vetoes": []})
    return {"monitoring": rep("monitoring", mon_status, {"proposals": [], "forecast": mon.get("forecast"),
                                                         "anomaly_score": mon.get("anomaly"), "problems": mon.get("problems")}),
            "failure": rep("failure"), "recovery": rep("recovery"), "cost": rep("cost"),
            "security": rep("security", sec_status, sec_findings),
            "demand": s["demand"], "state": s["state"], "prices": {"worker_usd_per_hour": 0.0923}}


@pytest.mark.skipif(not PASSES.exists() or not (ROOT / settings.hybrid_model).exists(),
                    reason="recorded pilot1 passes or the PPO model not present")
def test_decisions_on_recorded_passes_are_unchanged():
    passes = recorded()
    assert len(passes) == 128
    assert sum((s.get("monitoring") or {}).get("status") != "normal" for _, s in passes) > 0     # A really differs
    assert all((s.get("security") or {}).get("status") == "critical" for _, s in passes)
    out = {}
    for variant in ("A", "B"):
        agent = dec.DecisionAgent(policy="hybrid_p1", mode="autonomous")
        out[variant] = []
        for ts, s in passes:
            d, _ = agent.decide(inp_of(s, variant), ts)
            out[variant].append((d.action, d.params, d.reasons))
    for i, (a, b) in enumerate(zip(out["A"], out["B"])):
        assert a == b, (i, a, b)
    assert {a for a, _, _ in out["A"]} - {"wait"}                         # the replay exercised real (non-wait) decisions


def test_monitoring_cpu_limits_follow_the_measured_headroom():
    assert settings.th_cpu_util == (1.6, 1.9)
    assert monitoring.level(1.06, settings.th_cpu_util) == "normal"        # the live run's light load
    assert monitoring.level(1.7, settings.th_cpu_util) == "warning"
    assert monitoring.level(1.95, settings.th_cpu_util) == "critical"      # at the measured ~2x limit


def test_security_status_is_threats_only_and_posture_is_apart():
    r = security.evaluate(copy.deepcopy(SEC_OBS))
    assert r.status == "normal"                                              # no attack happening
    assert r.findings["posture_status"] == "critical"                        # the admin IAM user, still reported
    crit = [x for x in r.findings["findings"] if x["severity"] == "critical"]
    assert [(x["target"], x["category"]) for x in crit] == [("user:shrinivas-admin", "posture")]
    assert r.findings["vetoes"] == [] and r.proposed_action is None


def test_brute_force_still_makes_security_critical():
    obs = copy.deepcopy(SEC_OBS)
    bf = obs["brute_force"]                         # as tests/test_security.py attack(): 300 failures in the logs
    bf["prom_rate"] = {"198.51.100.77": 0.16}
    bf["prom_increase"] = {"198.51.100.77": 159.0}
    bf["log_counts"] = {"198.51.100.77": {"failures": 300, "successes": 0}}
    r = security.evaluate(obs)
    assert any(x["kind"] == "brute_force" and x["category"] == "threat" for x in r.findings["findings"])
    assert r.status == "critical" and r.findings["threat_counts"].get("critical", 0) >= 1
    assert r.proposed_action["action"] == "block_ip"                         # the response is unchanged
