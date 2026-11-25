"""Fixes for the bugs the Day 7 fault regression found (2026-11-19, experiments/results/day7_live.md):

1. a Trivy scan inside the loop's collect step held one pass for 311 s -> scans run in the background
   (cached by digest, time-boxed), optional collectors are time-boxed, pass overruns are logged
2. a 5-min-late `rollback` (rollout undo) restored v2-broken after a reset -> rollback goes only TO a
   known-good image (recorded when a revision passes verification) and re-checks the live state
3. 300 failed logins inside one scrape were invisible to Prometheus rate()/increase() -> the app's login
   logs are read every pass into a per-IP sliding window
4. the forecaster added a worker at a steady 60 req/s off the daily pattern -> trust gate: proactive scaling
   only when the recent forecast error is low and demand follows the daily pattern
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from agents import loop as loop_mod
from agents import policy_v2 as pv
from agents import recovery, security
from core import actions
from core.config import settings
from core.db import KnownGood
from ml import forecast_night3 as f3
from tests.test_actions import STATE, run
from tests.test_actions import fake_world  # noqa: F401  (autouse fixture of that module, used explicitly here)
from tests.test_loop import env, obs, rows  # noqa: F401  (fixture)
from tests.test_policy_v2 import NOW, hybrid, inp  # noqa: F401  (fixture)

UTC = timezone.utc


# ============ 1. never block the loop ============

def test_image_scanner_never_waits_for_a_scan(tmp_path):
    started, release = threading.Event(), threading.Event()

    def slow_trivy(ref, key):
        started.set()
        release.wait(5)
        (tmp_path / f"{key.replace(':', '_').replace('/', '_')}.json").write_text(json.dumps({"Results": []}))
        return {"Results": []}

    sc = security.ImageScanner(runner=slow_trivy, cache_dir=tmp_path)
    t0 = time.perf_counter()
    data, how = sc.result("x/web@sha256:abc", "sha256:abc")
    assert time.perf_counter() - t0 < 0.5 and data is None and "pending" in how
    assert started.wait(2)
    data, how = sc.result("x/web@sha256:abc", "sha256:abc")          # still running: not started twice
    assert data is None and len(sc.futures) == 1
    release.set()
    sc.futures["sha256:abc"].result(5)
    data, how = sc.result("x/web@sha256:abc", "sha256:abc")
    assert data == {"Results": []} and how == "cache"


def test_stale_tag_cache_is_used_and_refreshed_in_the_background(tmp_path):
    calls = []
    sc = security.ImageScanner(runner=lambda ref, key: calls.append(key) or {}, cache_dir=tmp_path, max_age_hours=0)
    (tmp_path / "x_web_v1.json").write_text(json.dumps({"old": True}))
    data, how = sc.result("x/web:v1", "x/web:v1")
    assert data == {"old": True} and "refresh running in the background" in how
    sc.futures["x/web:v1"].result(5)
    assert calls == ["x/web:v1"]


def test_digest_cache_never_expires_and_tags_map_to_digests(tmp_path):
    sc = security.ImageScanner(runner=lambda ref, key: pytest.fail("must not scan"), cache_dir=tmp_path, max_age_hours=0)
    (tmp_path / "sha256_abc.json").write_text("{}")
    assert sc.result("x/web@sha256:abc", "sha256:abc") == ({}, "cache")
    sc.remember_digest("x/web:v1.1", "sha256:abc")
    assert sc.digests() == {"x/web:v1.1": "sha256:abc"}


def test_trivy_time_box_kills_the_container(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.setattr(security, "TRIVY_CACHE", tmp_path)
    killed = []

    def fake_run(cmd, **kw):
        if cmd[:2] == ["docker", "kill"]:
            killed.append(cmd[2])
            return SimpleNamespace(returncode=0)
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(security.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="time box"):
        security.run_trivy("x/web:v1", "x/web:v1", timeout_s=1)
    assert killed and killed[0].startswith("im-trivy-")


def test_a_slow_collector_does_not_hold_the_pass(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "collector_timeout_seconds", 0.3)
    gate = threading.Event()
    lp, _ = env["make"]("recommend")
    lp.run_once()                                                # warm-up (first pass loads models)
    fast = lp.collectors["security"]
    lp.collectors["security"] = lambda: (gate.wait(10), fast())[1]
    t0 = time.perf_counter()
    st = lp.run_once()
    assert time.perf_counter() - t0 < 5 and st["timings"]["collect_detail"]["security_obs"] < 1000
    err = st["errors"]["security_obs"]
    assert "timed out after 0 s" in err and "using the result from" in err
    assert st["security"].findings["posture_status"] == "critical"   # the previous pass's security result is used
    st = lp.run_once()                                           # the first call is still running: not restarted
    assert "still running from an earlier pass" in st["errors"]["security_obs"]
    gate.set()
    lp._inflight["security"].result(5)
    st = lp.run_once()
    assert "security_obs" not in st["errors"] and st["security"].findings["posture_status"] == "critical"


def test_a_failing_slow_collector_without_history_gives_no_result(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "collector_timeout_seconds", 0.2)
    lp, _ = env["make"]("recommend")
    gate = threading.Event()
    lp.collectors["cost"] = lambda: (gate.wait(5), {})[1]
    st = lp.run_once()
    gate.set()
    assert st["cost_obs"] is None and "no result" in st["errors"]["cost_obs"] and st["cost"].confidence == 0.0


def test_pass_overrun_is_logged(env, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(settings, "pass_budget_seconds", 0.0)
    lp, _ = env["make"]("recommend")
    st = lp.run_once()
    line = json.loads(env["out"].read_text().splitlines()[-1])
    assert line["overrun"]["budget_ms"] == 0.0 and line["overrun"]["over_ms"] > 0 and line["overrun"]["slowest"]
    assert "collect_detail" in line["timings"] and "security_obs" in line["timings"]["collect_detail"]
    loop_mod._print_pass(st, 1.0)
    assert "PASS OVERRUN" in capsys.readouterr().out


# ============ 2. rollback only to a known-good image, re-checked ============

GOOD, BROKEN, OLD = "s/web:v1.1", "s/web:v2-broken", "s/web:v1"


@pytest.mark.parametrize("params,state,result", [
    ({}, {"image": BROKEN, "known_good": [GOOD, OLD]}, GOOD),                       # newest known-good
    ({}, {"image": GOOD, "known_good": [GOOD, OLD]}, OLD),                          # never the running one
    ({"to_image": OLD, "from_image": BROKEN}, {"image": BROKEN, "known_good": [GOOD, OLD]}, OLD),
    ({}, {"image": BROKEN, "known_good": []}, "no known-good image"),
    ({"to_image": BROKEN}, {"image": GOOD, "known_good": [GOOD]}, "not a known-good image"),
    ({"from_image": BROKEN}, {"image": GOOD, "known_good": [GOOD, OLD]}, "stale rollback"),
    ({"to_image": GOOD}, {"image": GOOD, "known_good": [GOOD]}, "already runs"),
])
def test_rollback_target(params, state, result):
    if result.startswith("s/"):
        assert actions.rollback_target(params, state) == result
    else:
        with pytest.raises(actions.Rejected, match=result):
            actions.rollback_target(params, state)


class FakeApps:
    """Deployment + ReplicaSets; `live_image` is what the API returns at operation time."""
    def __init__(self, live_image, sets):
        self.live_image, self.sets, self.replaced = live_image, sets, []

    def read_namespaced_deployment(self, name, ns):
        tpl = SimpleNamespace(spec=SimpleNamespace(containers=[SimpleNamespace(image=self.live_image)]))
        return SimpleNamespace(spec=SimpleNamespace(template=tpl), metadata=SimpleNamespace(resource_version="77"))

    def list_namespaced_replica_set(self, ns, label_selector=None):
        def rs(rev, image):
            return SimpleNamespace(
                metadata=SimpleNamespace(annotations={"deployment.kubernetes.io/revision": str(rev)},
                                         owner_references=[SimpleNamespace(kind="Deployment", name=actions.DEP)]),
                spec=SimpleNamespace(template=SimpleNamespace(
                    metadata=SimpleNamespace(labels={"app": "web", "pod-template-hash": "h"}),
                    spec=SimpleNamespace(containers=[SimpleNamespace(image=image)]))))
        return SimpleNamespace(items=[rs(r, i) for r, i in self.sets])

    def replace_namespaced_deployment(self, name, ns, dep):
        self.replaced.append((dep.spec.template.spec.containers[0].image, dep.metadata.resource_version))


def test_do_rollback_goes_to_the_newest_revision_of_the_known_good_image(monkeypatch):
    fake = FakeApps(BROKEN, [(31, OLD), (33, GOOD), (34, BROKEN), (30, GOOD)])
    monkeypatch.setattr(actions, "apps_api", lambda: fake)
    msg = actions.do_rollback({"from_image": BROKEN}, {"image": BROKEN, "known_good": [GOOD, OLD]})
    assert fake.replaced == [(GOOD, "77")] and "revision 33" in msg and "known-good image s/web:v1.1" in msg


def test_day7_fault_b_replay_late_rollback_cannot_restore_the_broken_image(monkeypatch):
    """Live 2026-11-19: decision at 23:46 for v2-broken; a reset put v1.1 back at 23:51:07; the old rollback
    (rollout undo) then ran at 23:51:20 and went to the previous revision = v2-broken."""
    fake = FakeApps(GOOD, [(33, GOOD), (34, BROKEN), (35, GOOD)])
    monkeypatch.setattr(actions, "apps_api", lambda: fake)
    params = {"to_image": GOOD, "from_image": BROKEN}            # what the 23:46 decision proposed
    with pytest.raises(actions.Rejected, match="stale rollback"):
        actions.rollback_target(params, {"image": GOOD, "known_good": [GOOD]})       # execute()'s fresh state
    with pytest.raises(actions.Rejected, match="stale rollback"):                    # even if the state was read
        actions.do_rollback(params, {"image": BROKEN, "known_good": [GOOD]})         # before the reset
    assert fake.replaced == []
    with pytest.raises(actions.Rejected):                         # a bare {} rollback never goes to a non-good one
        actions.do_rollback({}, {"image": GOOD, "known_good": [GOOD]})
    assert fake.replaced == []


def test_execute_rollback_end_to_end_records_the_refusal(monkeypatch, fake_world):  # noqa: F811
    monkeypatch.setattr(actions, "get_state", lambda action=None: {**STATE, "image": GOOD, "known_good": [GOOD, OLD]})
    r = run("rollback", {"to_image": OLD, "from_image": BROKEN}, requested_by="agent", mode="autonomous")
    assert r.status == "rejected" and "stale rollback" in r.message and fake_world["calls"] == []
    r = run("rollback", {"to_image": OLD, "from_image": GOOD}, requested_by="agent", mode="autonomous")
    assert r.status == "success"


def test_recovery_rolls_back_to_known_good_and_names_what_it_saw():
    ctx = {"current_rs": "web-abc", "current_image": BROKEN, "previous_image": GOOD, "current_revision": "34",
           "current_rs_created": "2026-11-19T23:45:06+00:00", "image_changed_recently": True}
    crash = {"type": "crash_loop", "target": "web-abc-1", "severity": "critical",
             "evidence": {"restarts": 3, "last_exit_code": 1}, "first_seen": "2026-11-19T23:46:00+00:00"}
    [p] = recovery.propose([crash], {**ctx, "known_good": [GOOD, OLD]})
    assert p["action"] == "rollback" and p["params"] == {"to_image": GOOD, "from_image": BROKEN}
    [p] = recovery.propose([crash], {**ctx, "known_good": []})
    assert p["action"] == "wait" and "no known-good image" in " ".join(p["reasons"]) and p["followup"]
    [p] = recovery.propose([crash], {**ctx, "current_image": GOOD, "known_good": [GOOD]})   # only the running one
    assert p["action"] == "wait"


def test_loop_records_known_good_only_after_a_healthy_hold(env):  # noqa: F811
    w = env["world"]
    w.state["image"] = "x/web:v9"
    lp, clock = env["make"]("recommend")
    t = clock["t"]
    st = lp.run_once()
    assert st["known_good"]["healthy"] and not st["known_good"]["recorded"]
    clock["t"] = t + timedelta(seconds=settings.known_good_after_seconds - 30)
    assert not lp.run_once()["known_good"]["recorded"]
    w.demand["p95"] = 0.5                                         # an unhealthy pass resets the hold
    clock["t"] = t + timedelta(seconds=settings.known_good_after_seconds + 10)
    st = lp.run_once()
    assert not st["known_good"]["healthy"] and "above the SLA" in st["known_good"]["why"][0]
    w.demand["p95"] = 0.1
    clock["t"] = t + timedelta(seconds=settings.known_good_after_seconds + 40)
    assert not lp.run_once()["known_good"]["recorded"]
    clock["t"] = t + timedelta(seconds=2 * settings.known_good_after_seconds + 60)
    assert lp.run_once()["known_good"]["recorded"]
    assert "x/web:v9" in [r.image for r in rows(env, KnownGood)]


def test_loop_never_records_a_crashing_or_half_rolled_out_image(env):  # noqa: F811
    w = env["world"]
    w.observation, now = obs("crash_loop_new_image")
    w.state["image"] = "shrinivas02/web:v2-broken"
    lp, clock = env["make"]("recommend")
    for i in range(12):
        clock["t"] = now + timedelta(seconds=60 * i)
        st = lp.run_once()
        assert not st["known_good"]["healthy"]
    w.observation, _ = obs("live_normal")
    w.state.update(image="x/web:v3", replicas_updated=2)          # rollout still in progress
    for i in range(12):
        clock["t"] = now + timedelta(seconds=60 * (12 + i))
        assert "rollout not complete" in " ".join(lp.run_once()["known_good"]["why"])
    assert {r.image for r in rows(env, KnownGood)} == {"shrinivas02/web:v1"}


# ============ 3. brute force from the app's login logs, every pass ============

T0 = datetime(2026, 11, 19, 23, 58, 32, tzinfo=UTC)


def login_lines(n, ip, start, success=False, pod="web-1", step_ms=10):
    return "\n".join(
        'INFO:     10.42.0.1:1 - "POST /login HTTP/1.1" 401\n' + json.dumps(
            {"time": (start + timedelta(milliseconds=step_ms * i)).isoformat(), "event": "login", "username": "alice",
             "source_ip": ip, "success": success, "pod": pod}) for i in range(n))


def test_burst_inside_one_scrape_is_counted_exactly():
    """Day 7 fault f: 300 failures in ~3 s over 4 pods (65/76/77/82); Prometheus saw ~1."""
    w = security.LoginWindow()
    for pod, n in (("web-a", 65), ("web-b", 76), ("web-c", 77), ("web-d", 82)):
        w.ingest(pod, login_lines(n, "198.51.100.77", T0, pod=pod))
    counts = w.counts(T0 + timedelta(seconds=30))
    assert counts["198.51.100.77"] == {"failures": 300, "successes": 0}
    bf = {"prom_rate": {"198.51.100.77": 0.004}, "prom_increase": {"198.51.100.77": 1.09}, "log_counts": counts}
    findings, proposals = security.check_brute_force(bf)
    assert proposals and proposals[0]["action"] == "block_ip" and proposals[0]["params"]["ip"] == "198.51.100.77"
    assert any(f["kind"] == "brute_force" and f["severity"] == "critical" for f in findings)


def test_window_is_incremental_and_slides():
    w = security.LoginWindow()
    text = login_lines(40, "203.0.113.9", T0)
    assert w.ingest("web-1", text) == 40
    assert w.ingest("web-1", text) == 0                          # overlapping re-read: no double count
    assert 60 <= w.since_seconds("web-1", T0 + timedelta(seconds=30)) <= 90   # ~one interval + 60 s overlap
    assert w.since_seconds("web-2", T0) == security.BF_WINDOW_MINUTES * 60
    assert w.counts(T0 + timedelta(minutes=5))["203.0.113.9"]["failures"] == 40
    assert "203.0.113.9" not in w.counts(T0 + timedelta(minutes=11))


def test_events_of_a_replaced_pod_still_count():
    w = security.LoginWindow()
    w.ingest("web-old", login_lines(35, "203.0.113.9", T0))
    w.forget_pods(["web-new"])                                    # the pod is gone (counters reset in Prometheus)
    assert w.counts(T0 + timedelta(minutes=1))["203.0.113.9"]["failures"] == 35


def test_locust_typos_stay_below_the_ratio():
    w = security.LoginWindow()
    w.ingest("web-1", login_lines(40, "10.42.25.3", T0) + "\n" + login_lines(800, "10.42.25.3", T0, success=True))
    findings, proposals = security.check_brute_force({"log_counts": w.counts(T0 + timedelta(minutes=1))})
    assert proposals == [] and findings[0]["kind"] == "login_failures"


def test_collect_reads_every_pod_every_pass_without_prometheus(monkeypatch):
    pods = [SimpleNamespace(metadata=SimpleNamespace(name=n), status=SimpleNamespace(phase="Running"))
            for n in ("web-a", "web-b")]
    asked = []

    class Core:
        def list_namespaced_pod(self, ns, label_selector=None):
            return SimpleNamespace(items=pods)

        def read_namespaced_pod_log(self, name, ns, since_seconds=None):
            asked.append((name, since_seconds))
            return login_lines(150, "198.51.100.77", T0, pod=name)

    import core.metrics
    monkeypatch.setattr(core.metrics, "core_api", lambda: Core())
    monkeypatch.setattr(core.metrics, "prom_vector", lambda q: [])          # Prometheus sees nothing
    w = security.LoginWindow()
    out = security.collect_brute_force(window=w, now=T0 + timedelta(seconds=20))
    assert out["log_counts"]["198.51.100.77"]["failures"] == 300 and out["log_pods"] == ["web-a", "web-b"]
    assert {s for _, s in asked} == {600}
    out = security.collect_brute_force(window=w, now=T0 + timedelta(seconds=50))
    assert all(60 <= s < 120 for _, s in asked[2:])                          # later passes read ~one interval
    assert out["log_counts"]["198.51.100.77"]["failures"] == 300            # overlap not counted twice


# ============ 4. proactive scaling only when the forecaster is trustworthy ============

def periodic(n, level=120.0, day=f3.DAY):
    i = np.arange(n)
    return (level + 60 * np.sin(i / day * 2 * np.pi)).astype(np.float32)


def feats(rr):
    return np.column_stack([rr, rr / 100, np.full_like(rr, 0.13), np.full_like(rr, 0.5),
                            np.zeros_like(rr), np.ones_like(rr)]).astype(np.float32)


SEASONAL = lambda x, s: s                                         # noqa: E731
MARGINS = [6.0] * f3.N_OUT


def test_trust_check_on_the_learned_pattern():
    rr = periodic(f3.DAY + f3.N_OUT)
    t = f3.judge_trust(f3.trust_check(rr, feats(rr), SEASONAL, MARGINS), 2.2, 0.19)
    assert t["trusted"] and t["error_ratio"] == 0.0 and t["pattern_dev"] == 0.0


def test_steady_load_off_the_daily_pattern_is_not_trusted():
    """Day 7 fault phase: a steady 60 req/s where every trace day ramps up."""
    rr = periodic(f3.DAY + f3.N_OUT)
    rr[-f3.N_OUT:] = 60.0
    t = f3.judge_trust(f3.trust_check(rr, feats(rr), SEASONAL, MARGINS), 2.2, 0.19)
    assert not t["trusted"] and "not following the daily pattern" in t["why_untrusted"]
    assert "recent forecast error" in t["why_untrusted"]                    # and the backtest missed it


def test_too_little_history_is_not_trusted():
    rr = periodic(f3.DAY)
    t = f3.trust_check(rr, feats(rr), SEASONAL, MARGINS)
    assert t["trusted"] is False and "not enough history" in t["why_untrusted"]


def history(rr, end=datetime(2026, 11, 18, 12, 0, tzinfo=UTC)):
    t = end.timestamp() - 15 * np.arange(len(rr))[::-1]
    return pd.DataFrame({"timestamp": t, "request_rate": rr, "cpu_cores": rr / 100, "p95_latency": 0.13,
                         "node_cpu_busy": 0.5})


def test_predict_live_reports_trust(monkeypatch):
    monkeypatch.setattr(settings, "forecast_day_seconds", 3600)
    end = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    rr = periodic(f3.DAY + f3.N_OUT)
    ok = f3.predict_live(end, fetch=lambda e, steps: history(rr[-steps:]), model="seasonal_naive")
    assert ok["usable"] and ok["trusted"] and ok["error_ratio"] == 0.0
    rr2 = rr.copy()
    rr2[-f3.N_OUT:] = 60.0
    bad = f3.predict_live(end, fetch=lambda e, steps: history(rr2[-steps:]), model="seasonal_naive")
    assert bad["usable"] and bad["trusted"] is False and "daily pattern" in bad["why_untrusted"]


FC_UP = {"usable": True, "rps": [200.0] * 40, "val_mae_at_peak": 5.0, "demand_peak_conservative": 195.0}


def test_untrusted_forecast_means_reactive_only(hybrid):  # noqa: F811
    trusted = hybrid.decide(inp(rps=60.0, forecast={**FC_UP, "trusted": True}), NOW)
    assert trusted["action"] == "scale_nodes" and trusted["proactive"]
    why = "demand is not following the daily pattern (deviation 56% from the same time one day earlier, limit 19%)"
    out = hybrid.decide(inp(rps=60.0, forecast={**FC_UP, "trusted": False, "why_untrusted": why}), NOW)
    assert out["action"] == "wait" and not out["proactive"]
    assert any("forecast not trusted now: demand is not following the daily pattern" in f and "reactive only" in f
               for f in out["facts"])
    assert hybrid.features(hybrid.view(inp(rps=60.0, forecast={**FC_UP, "trusted": False}), NOW))[3] == 0.0


def test_reactive_scale_up_still_happens_when_untrusted(hybrid):  # noqa: F811
    out = hybrid.decide(inp(rps=160.0, rps5=160.0, forecast={**FC_UP, "trusted": False, "why_untrusted": "x"}), NOW)
    assert out["action"] == "scale_nodes" and not out["proactive"]
