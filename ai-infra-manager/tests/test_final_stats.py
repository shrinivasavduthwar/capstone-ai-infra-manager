"""experiments/final_stats.py: mean / sd / bootstrap CI per method, paired differences vs b, fault recovery,
exclusions; checked on synthetic numbers and on the real pilot1 + valtest files."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from experiments import final_stats as fs
from experiments import pilot_report

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "experiments" / "results"


def row(method, rep, sla, wh, p95=200.0, window="D_tail"):
    r = {"run": "final", "entry": f"{method}@{rep}", "method": fs.group(method), "candidate": method, "repeat": rep,
         "window": window}
    r.update({k: 0 for k in fs.METRICS})
    r.update(sla_violation_s=sla, web_worker_hours=wh, p95_max_ms=p95)
    return r


ROWS = [row("a", "r1", 45, 0.70), row("a", "r2", 30, 0.72), row("a", "r3", 60, 0.69),
        row("b", "r1", 0, 0.68), row("b", "r2", 15, 0.70), row("b", "r3", 0, 0.66),
        row("c1", "r1", 0, 0.60), row("c1", "r2", 0, 0.63), row("c1", "r3", 15, 0.58)]


def test_mean_sd_and_bootstrap_ci_per_method():
    pm = fs.per_method(ROWS)["D_tail"]
    c = pm["c"]["web_worker_hours"]
    assert c["n"] == 3 and c["values"] == {"r1": 0.60, "r2": 0.63, "r3": 0.58}
    assert c["mean"] == round(np.mean([0.60, 0.63, 0.58]), 4) and c["sd"] == round(np.std([0.60, 0.63, 0.58], ddof=1), 4)
    lo, hi = c["ci95"]
    assert 0.58 <= lo <= c["mean"] <= hi <= 0.63                   # n = 3: within [min, max]
    assert fs.per_method(ROWS)["D_tail"]["c"]["web_worker_hours"]["ci95"] == c["ci95"]   # fixed seed
    assert pm["c"]["candidates"] == ["c1"]


def test_paired_differences_vs_b_same_trace():
    pd_ = fs.paired(ROWS)["D_tail"]
    assert set(pd_) == {"a-b", "c-b"}
    d = pd_["c-b"]["web_worker_hours"]
    assert d["values"] == {"r1": -0.08, "r2": -0.07, "r3": -0.08} and d["mean"] == round(np.mean([-0.08, -0.07, -0.08]), 4)
    assert pd_["c-b"]["sla_violation_s"]["values"] == {"r1": 0, "r2": -15, "r3": 15}
    # a repeat without a valid b run is not paired
    p2 = fs.paired([r for r in ROWS if not (r["method"] == "b" and r["repeat"] == "r2")])["D_tail"]
    assert p2["c-b"]["web_worker_hours"]["n"] == 2


def test_bootstrap_needs_two_values():
    assert fs.bootstrap_ci([1.0]) is None and fs.bootstrap_ci([2.0, 2.0]) == [2.0, 2.0]
    assert fs.summary({"r1": 5})["sd"] is None


def fake_run(tmp_path: Path, ok_c=True) -> Path:
    """A run dir with b@r1 and c1@r1 (D + tail) + a fault phase: brute-force ours recovered at 25 s, plain not."""
    d = tmp_path / "pilot_final"
    d.mkdir()
    t0 = pd.Timestamp("2026-11-27T03:10:00Z")
    rows = []
    for i, (m, ph) in enumerate([(m, ph) for m in ("b@r1", "c1@r1") for ph in ["D"] * 240 + ["tail"] * 80]):
        rows.append({"time": (t0 + pd.Timedelta(seconds=15 * i)).isoformat(), "method": m, "phase": ph,
                     "p95": 0.4 if (m == "b@r1" and i < 4) else 0.15, "rps": 50, "errors_5xx": 0,
                     "replicas_spec": 3, "replicas_available": 3, "asg_instances": 2 if (m == "c1@r1" and 100 < i % 320 < 140) else 1,
                     "asg_desired": 1})
    ft = t0 + pd.Timedelta(hours=3)
    for i in range(160):
        rows.append({"time": (ft + pd.Timedelta(seconds=15 * i)).isoformat(), "method": "faults", "phase": "fault",
                     "p95": 0.5 if 8 <= i < 12 else 0.15, "rps": 60, "errors_5xx": 0, "replicas_spec": 4,
                     "replicas_available": 3 if 8 <= i < 10 else 4, "asg_instances": 2, "asg_desired": 2})
    pd.DataFrame(rows).to_csv(d / "planb_samples.csv", index=False)
    evs = [{"time": t0.isoformat(), "event": "start_state", "method": "b@r1", "ok": True},
           {"time": t0.isoformat(), "event": "start_state", "method": "c1@r1", "ok": ok_c, "web_replicas": 5},
           {"time": (ft + pd.Timedelta(seconds=120)).isoformat(), "event": "fault_start", "slot": "brute-force/plain"},
           {"time": (ft + pd.Timedelta(seconds=720)).isoformat(), "event": "fault_not_recovered", "slot": "brute-force/plain", "ttr_s": None},
           {"time": (ft + pd.Timedelta(seconds=1200)).isoformat(), "event": "fault_start", "slot": "brute-force/ours"},
           {"time": (ft + pd.Timedelta(seconds=1800)).isoformat(), "event": "fault_recovered", "slot": "brute-force/ours", "ttr_s": 25.0},
           {"time": (ft + pd.Timedelta(seconds=1900)).isoformat(), "event": "fault_slot_skipped", "slot": "stop-node/ours", "reason": "time"}]
    (d / "planb_events.jsonl").write_text("\n".join(json.dumps(e) for e in evs) + "\n")
    return d


def test_run_dir_faults_and_exclusions(tmp_path):
    d = fake_run(tmp_path)
    out = fs.build([d])
    b = out["per_method"]["D_tail"]["b"]
    assert b["sla_violation_s"]["values"] == {"r1": 60} and b["sla_violation_s_excl_first120"]["values"] == {"r1": 0}
    assert out["per_method"]["D_tail"]["c"]["web_worker_hours"]["values"] == {"r1": round(39 * 15 / 3600, 3)}
    f = out["faults"]
    assert f["pilot_final:brute-force/ours"]["ttr_s"] == 25.0 and f["pilot_final:brute-force/ours"]["status"] == "recovered"
    assert f["pilot_final:brute-force/plain"]["status"] == "not recovered (> 600 s)"
    assert f["pilot_final:brute-force/plain"]["sla_s_10min"] == 60 and f["pilot_final:brute-force/plain"]["unavailable_pod_s_10min"] == 30
    assert f["pilot_final:stop-node/ours"]["status"] == "not run: time"
    (tmp_path / "x").mkdir()
    d2 = fake_run(tmp_path / "x", ok_c=False)
    o2 = fs.build([d2])
    assert "c1@r1" not in {r["entry"] for r in o2["rows"]} and "start state" in o2["excluded"]["pilot_final:c1@r1"]
    o3 = fs.build([d], {"b@r1": "loop down 7 min"})
    assert o3["excluded"] == {"pilot_final:b@r1": "loop down 7 min"} and "c-b" not in o3["paired_vs_b"].get("D_tail", {})
    fs.write(out, tmp_path / "s.json")
    assert (tmp_path / "s.csv").read_text().count("\n") > 10


@pytest.mark.skipif(not (RES / "pilot_valtest").exists(), reason="pilot results not present")
def test_on_pilot1_and_valtest_matches_the_report_code():
    dirs = [RES / "pilot_pilot1", RES / "pilot_valtest"]
    out = fs.build(dirs)
    rep = pilot_report.build(dirs[0])
    for m in ("a", "b", "c"):
        r = out["per_method"]["D"][fs.group(m)]
        assert r["sla_violation_s"]["values"]["pilot_pilot1"] == rep["methods"][m]["sla_violation_s"]
        assert r["web_worker_hours"]["values"]["pilot_pilot1"] == rep["methods"][m]["web_worker_hours"]
    assert out["per_method"]["D"]["c"]["candidates"] == ["c", "c1b"]
    assert set(out["paired_vs_b"]["D"]) == {"a-b", "c-b"} and out["paired_vs_b"]["D"]["c-b"]["sla_violation_s"]["n"] == 2
    assert set(out["per_method"]["D_tail"]) == {"b", "c"}          # only valtest has the tail
    assert out["faults"] == {} and out["excluded"] == {}


def test_make_figures_draws_methods_paired_and_faults(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_figures", ROOT / "scripts" / "make_figures.py")
    mf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mf)
    monkeypatch.setattr(mf, "FIG", tmp_path)
    d = fake_run(tmp_path)
    st = fs.build([d])
    st["paired_vs_b"] = fs.paired(ROWS)
    st["per_method"] = fs.per_method(ROWS)
    mf.stats_figures(json.loads(json.dumps(st, default=str)), "final", "D_tail", "Final runs")
    for n in ("final_methods", "final_paired", "final_faults"):
        assert (tmp_path / f"{n}.png").stat().st_size > 5000 and (tmp_path / f"{n}.csv").exists()
    faults = (tmp_path / "final_faults.csv").read_text()
    assert "brute-force" in faults and "not recovered" in faults
