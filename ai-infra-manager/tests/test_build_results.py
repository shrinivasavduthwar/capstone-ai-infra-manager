"""scripts/build_results.py: the Results page data comes from the result files only, and the final headline is honest."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_results", ROOT / "scripts" / "build_results.py")
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)


@pytest.fixture(scope="module")
def final():
    f = br.final_block()
    if f is None:
        pytest.skip("no final_stats.json")
    return f


def test_final_numbers_are_the_stats_file_numbers(final):
    s = json.loads((ROOT / "experiments/results/pilot_final/final_stats.json").read_text())
    for w in ("D", "D_tail"):
        for m in ("a", "b", "c"):
            for k in br.METRICS:
                assert final["windows"][w]["per_method"][m][k] == s["per_method"][w][m][k]
        assert final["windows"][w]["paired"]["c-b"]["web_worker_usd"] == s["paired_vs_b"][w]["c-b"]["web_worker_usd"]
    assert final["badge"] == "Final runs (3 repeats, reserved days)" and final["repeats"] == 3


def test_final_headline_mentions_sla_cost_spread_pods_and_nodes(final):
    for w in ("D", "D_tail"):
        h = final["windows"][w]["headline"]
        assert "matched HPA + ASG on SLA" in h
        assert "lower worker cost" in h and "varied a lot across repeats" in h
        assert "far fewer pod changes" in h and "more node changes" in h


def test_headline_rules_follow_the_numbers():
    def stat(v):
        return {"mean": v, "sd": 0, "values": {"r1": v, "r2": v, "r3": v}}
    per = {m: {k: stat(1.0) for k in br.METRICS} for m in ("a", "b", "c")}
    per["c"]["web_worker_usd"] = stat(1.2)
    per["c"]["pod_changes"] = stat(5.0)
    per["b"]["pod_changes"] = stat(4.0)
    per["c"]["sla_violation_s"] = stat(30.0)
    paired = {"c-b": {"sla_violation_s": {"mean": 29.0, "values": {"r1": 29, "r2": 29, "r3": 29}}}}
    h = br.final_headline(per, paired, "D", [0.2, 0.2, 0.2])
    assert "more time over the target" in h and "higher worker cost" in h and "more pod changes" in h
    assert "the same node changes" in h


def test_older_runs_are_pilot1_and_val1():
    runs = {r["run"]: r for r in br.older_runs()}
    assert set(runs) == {"pilot1", "val1"}
    assert runs["val1"]["methods"] == ["b", "c0", "c1", "c1b"] and "D_tail" in runs["val1"]["windows"]


def test_final_faults_come_from_the_stats_file_and_mark_not_recovered():
    ff = br.final_faults()
    if ff is None:
        pytest.skip("no final_stats.json")
    s = json.loads((ROOT / "experiments/results/pilot_final/final_stats.json").read_text())["faults"]
    assert {f["fault"] for f in ff["faults"]} == {"brute-force", "broken-deploy", "memory-leak", "stop-node"}
    for f in ff["faults"]:
        for c in ("ours", "plain"):
            r = s[f"pilot_final:{f['fault']}/{c}"]
            assert f[c]["ttr_s"] == r.get("ttr_s") and f[c]["sla_s_10min"] == r["sla_s_10min"]
            assert f[c]["recovered"] == (r["status"] == "recovered")
            assert f[c]["replay"] == f"final_{f['fault'].replace('-', '_')}_{c}"
            if not f[c]["recovered"]:
                assert f[c]["ttr_s"] is None
        assert all(a["action"] != "scale_pods" for a in f["ours"]["actions"])
