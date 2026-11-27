"""Dry run of the final runs of 2026-11-27 (docs/final_run_checklist.md), no cluster, no AWS, no reserved day:
the 9-run order and schedule, each run's trace block and start, the 20-min tail, the window, the fault phase
(order, injection-to-recovery logic, skip rules, stop handling) and the trace builder on substitute days."""
import importlib
import json
import subprocess
import types
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
TRACES = ROOT / "experiments" / "traces"
DAY = 3600


def load(monkeypatch, **env):
    for k in ("METHODS", "SKIP_W", "TAIL_S", "TEST", "FAULTS", "FAULT_END"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.syspath_prepend(str(ROOT / "experiments"))
    sys.modules.pop("pilot", None)
    return importlib.import_module("pilot")


@pytest.fixture
def final(monkeypatch):
    p = load(monkeypatch)
    methods = p.final_methods("c1")
    return load(monkeypatch, METHODS=methods, SKIP_W="a,b", TAIL_S="1200", FAULTS="1")


@pytest.fixture(scope="module")
def dry(tmp_path_factory):
    sys.path.insert(0, str(TRACES))
    import build_final_trace as bft
    out = tmp_path_factory.mktemp("trace") / "final_dry.json"
    bft.main(["--dry-run", str(out)])
    return bft, json.loads(out.read_text())


# ---------------- order, entries, schedule ----------------

def test_final_order_is_the_protocols(final):
    assert final.METHODS == ["a@r1", "b@r1", "c1@r1", "c1@r2", "b@r2", "a@r2", "b@r3", "c1@r3", "a@r3"]
    assert [final.kind(m) for m in final.METHODS] == ["a", "b", "c", "c", "b", "a", "b", "c", "a"]
    assert final.cand_env("c1@r2") == final.cand_env("c1")
    with pytest.raises(SystemExit):
        final.final_methods("c9")


def test_bad_entry_lists_are_refused_before_anything_changes(final):
    with pytest.raises(SystemExit):
        final.check_entries(["a@r1", "a@r1"])                  # samples of two runs would merge in the report
    with pytest.raises(SystemExit):
        final.check_entries(["a@r1", "b"])
    with pytest.raises(SystemExit):
        final.check_entries(["x@r1"])
    final.check_entries(final.METHODS)


def test_schedule_lengths_and_total(final):
    starts, d, end = final.schedule(0)
    for m in final.METHODS:
        nxt = d[m] + DAY + 1200 + 300
        if final.method(m) in ("a", "b"):
            assert starts[m] == d[m] - DAY                     # no W: Locust starts at the block's D
        else:
            assert d[m] == starts[m] + DAY                     # c: one W day before D
    assert end == 6 * (DAY + 1200 + 300) + 3 * (2 * DAY + 1200 + 300) == 56700      # 15 h 45 (protocol option B)


def test_pilot_sh_runs_total_matches_the_driver(final):
    out = subprocess.run(["bash", "experiments/pilot.sh", "runs-total", ",".join(final.METHODS), "a,b", "3600", "3600", "1200"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    assert int(out) == final.schedule(0)[2]


def test_every_run_plays_its_own_block_d_and_tail(final, dry):
    """Locust TRACE_START = trace start - block offset: at D start Locust is at the block's day 1, the tail ends inside
    the block's day 2 (first 20 min), and the next run never starts before the tail is over."""
    _, plan = dry
    starts, d, _ = final.schedule(1_000_000)
    for m in final.METHODS:
        off = final.trace_offset(m, plan)
        r = final.repeat(m)
        assert off == plan["repeats"][r]["offset_s"]
        locust0 = starts[m] - off
        pos_d = d[m] - locust0
        assert pos_d == off + DAY                              # block day 1 = D
        k = int(pos_d // 15)
        assert plan["days"][k // 240] == plan["repeats"][r]["d"]
        pos_tail_end = d[m] + DAY + 1200 - locust0
        assert pos_tail_end == off + 2 * DAY + 1200 <= off + 3 * DAY
        assert plan["days"][int((pos_tail_end - 15) // 15) // 240] == plan["repeats"][r]["tail_from"]
    with pytest.raises(SystemExit):
        final.trace_offset("a@r4", plan)


def test_whole_day_fits_the_window(final):
    """Start 03:00Z (+10 min to the first trace start), 9 runs, the fault phase, then safe state + teardown Job
    (~10 min) and collect / verify / pilot_aws remove (~45 min) by 22:30Z."""
    import faultcmp
    t0 = datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc).timestamp()
    runs_end = t0 + 600 + final.schedule(0)[2] - 300
    assert datetime.fromtimestamp(runs_end, timezone.utc).strftime("%H:%M") == "18:50"
    fault_end = runs_end + faultcmp.typical_s()
    assert faultcmp.typical_s() == 9120                        # pilot.sh budget: typical + 1200 s
    assert fault_end + 600 + 2700 <= datetime(2026, 11, 27, 22, 30, tzinfo=timezone.utc).timestamp()


# ---------------- the final trace (builder on substitute days) ----------------

def test_dry_run_trace_structure(dry):
    _, t = dry
    assert len(t["target_rps"]) == len(t["flash_rps"]) == len(t["spike_rps"]) == 3 * 3 * 240
    assert t["days"] == ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-18", "2026-11-19", "2026-11-20",
                         "2026-11-14", "2026-11-15", "2026-11-16"]
    assert {r: v["offset_s"] for r, v in t["repeats"].items()} == {"r1": 0, "r2": 3 * DAY, "r3": 6 * DAY}
    x, sp, fl = (np.asarray(t[k]).reshape(3, 3, 240) for k in ("target_rps", "spike_rps", "flash_rps"))
    assert (sp[:, [0, 2]] == 0).all() and (sp[:, 1].max(axis=1) == 120).all()
    assert int(np.argmax(sp[0, 1] > 0)) == int(18 / 24 * 240) + 1                # D hour 18.0
    assert all(int(np.argmax(fl[b, k] > 0)) == int(12.5 / 24 * 240) + 1 for b in range(3) for k in range(3))
    assert x.max() <= 330
    assert np.allclose(x[0, 2], x[1, 0]) and np.allclose(x[0, 0], x[2, 2])        # 11-18 and 11-16 identical


def test_dry_run_reads_no_reserved_hour_and_never_writes_the_final_file(dry, tmp_path):
    bft, t = dry
    hours, t0 = bft.hourly(True)
    assert not {h.strftime("%Y-%m-%d") for h in hours} & bft.RESERVED
    assert t0.strftime("%Y-%m-%d") == "2026-11-07" and not bft.complete(hours, t0)
    assert t["dry_run"]["substitute_days"][0] == "2026-11-07" and t["downloaded"] is None
    with pytest.raises(SystemExit):
        bft.main(["--dry-run", str(bft.OUT)])


def test_real_build_refuses_without_the_download_or_with_a_gap(tmp_path, monkeypatch, dry):
    bft, _ = dry
    monkeypatch.setattr(bft, "RAW", tmp_path / "missing.json")
    with pytest.raises(SystemExit, match="download"):
        bft.build(False)
    hours, t0 = bft.hourly(True)
    hours.pop([h for h in sorted(hours) if h >= t0][5])
    assert len(bft.complete(hours, t0)) == 1


# ---------------- fault phase ----------------

@pytest.fixture
def fc(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "experiments"))
    sys.modules.pop("faultcmp", None)
    return importlib.import_module("faultcmp")


def st(image="shrinivas02/web:v1.1", spec=4, avail=4, upd=4, oom=0, probe=None):
    return {"image": image, "spec": spec, "available": avail, "updated": upd, "stale": False, "oom": oom, "probe": probe}


def test_observer_broken_deploy(fc):
    o = fc.Observer("broken-deploy", 0)
    assert o.feed(1, st()) is None                            # before the patch lands: not "recovered"
    o.feed(5, st("shrinivas02/web:v2-broken", upd=1))
    assert o.feed(40, st("shrinivas02/web@sha256:eee53af7dee7f1a5")) == 40   # rollback to the v1.1 digest
    p = fc.Observer("broken-deploy", 0)
    for t in range(5, 600, 5):
        p.feed(t, st("shrinivas02/web:v2-broken", upd=1))
    assert p.ttr is None


def test_observer_memory_leak_needs_3_clean_minutes(fc):
    o = fc.Observer("memory-leak", 0)
    o.feed(5, st("shrinivas02/web:v1-leaky"))
    o.feed(60, st(oom=2))                                     # rolled back, but an OOM count is still on a pod
    o.feed(70, st(oom=3))                                     # a new OOM -> the clean stretch restarts
    assert o.streak == 70
    o.feed(200, st(oom=3))
    assert o.ttr is None and o.pending_confirm(200)
    assert o.feed(250, st(oom=3)) == 70


def test_observer_stop_node_and_brute_force(fc):
    o = fc.Observer("stop-node", 0)
    assert o.feed(30, st()) is None                           # node not NotReady yet: no dip, no recovery
    o.feed(60, st(avail=2))
    assert o.feed(141, st()) == 141
    b = fc.Observer("brute-force", 0)
    b.feed(10, st(probe=200))
    assert b.feed(25, st(probe=403)) == 25


class FakeCluster:
    """Ours recovers at the measured Day 4 / Day 7 times; plain Kubernetes recovers only from a stopped node."""
    OURS = {"broken-deploy": 45, "memory-leak": 86, "stop-node": 141, "brute-force": 25}

    def __init__(self, clock, can_stop=True, fail=None):
        self.clock, self.can_stop, self.fail = clock, can_stop, fail
        self.where, self.mode, self.calls, self.cur = "none", None, [], None

    def loop(self, where): self.where = where
    def loop_mode(self, mode, cand): self.mode = (mode, cand)
    def locust_steady(self, rps, stop_at): self.calls.append(("locust", rps))
    def web(self, image, pods): self.calls.append(("web", pods))
    def ensure_worker(self, timeout): pass
    def spread(self): pass
    def wait_web(self, timeout): return True
    def can_stop_node(self): return self.can_stop
    def active_blocks(self): return {}

    def inject(self, fault, start):
        if fault == self.fail:
            raise RuntimeError("boom")
        self.cur = (fault, "ours" if self.where == "cluster" else "plain", start)
        self.calls.append(("inject", fault, self.cur[1], self.mode))
        return {"fault": fault}

    def reset(self, fault, pods, timeout):
        self.cur = None

    def state(self, probe=False):
        if not self.cur:
            return st()
        f, cond, t0 = self.cur
        dt = self.clock[0] - t0
        rec = self.OURS[f] if cond == "ours" else (373 if f == "stop-node" else None)
        ok = rec is not None and dt >= rec
        if f == "brute-force":
            return st(probe=403 if ok else 200)
        if f == "stop-node":
            return st() if ok or dt < 50 else st(avail=2)
        bad = "shrinivas02/web:v2-broken" if f == "broken-deploy" else "shrinivas02/web:v1-leaky"
        return st() if ok else st(bad, upd=2)


def run(fc, end_in=None, **kw):
    clock = [1000.0]
    cl = FakeCluster(clock, **kw)
    evs = []
    sleep = lambda s: clock.__setitem__(0, clock[0] + s)        # noqa: E731
    res = fc.run_phase(cl, lambda **e: evs.append(e), 1000 + (end_in or 20000), "c1", clock=lambda: clock[0], sleep=sleep)
    return res, cl, evs, clock[0] - 1000


def test_fault_phase_all_slots_in_order_with_recovery_times(fc):
    res, cl, evs, took = run(fc)
    assert [(c[1], c[2]) for c in cl.calls if c[0] == "inject"] == fc.SLOTS
    assert fc.SLOTS[0] == ("brute-force", "plain") and fc.SLOTS[1] == ("brute-force", "ours")   # block TTL
    assert all(c[3] == ("autonomous", "c1") for c in cl.calls if c[0] == "inject")
    ttr = {k: v["ttr_s"] for k, v in res.items()}
    # polled every 5 s: a recovery at 86 s reads as 90 s (resolution stated in the checklist)
    assert ttr["brute-force/ours"] == 25 and ttr["broken-deploy/ours"] == 45 and ttr["memory-leak/ours"] == 90
    assert ttr["stop-node/ours"] == 145 and ttr["stop-node/plain"] == 375      # first polls after 141 / 373 s
    assert ttr["broken-deploy/plain"] is None and ttr["memory-leak/plain"] is None and ttr["brute-force/plain"] is None
    assert took <= fc.typical_s() + 600                        # every slot observes the full 10 min
    assert evs[-1]["event"] == "fault_phase_end" and cl.where == "none"


def test_fault_phase_skips_the_last_pair_first_when_time_runs_short(fc):
    res, _, evs, took = run(fc, end_in=fc.WARMUP_S + 6 * 900 + 1000)
    assert {k for k, v in res.items() if "skipped" in v} == {"stop-node/ours", "stop-node/plain"}
    assert all("ttr_s" in res[f"{f}/{c}"] for f, c in fc.SLOTS[:6])
    res, _, _, _ = run(fc, end_in=fc.typical_s())             # the planned budget: nothing skipped
    assert not any("skipped" in v for v in res.values())


def test_fault_phase_without_stop_permission_and_with_a_failing_injection(fc):
    res, _, _, _ = run(fc, can_stop=False)
    assert res["stop-node/ours"]["skipped"].startswith("no ec2:StopInstances")
    res, _, evs, _ = run(fc, fail="memory-leak")
    assert "error" in res["memory-leak/plain"] and "error" in res["memory-leak/ours"]
    assert res["stop-node/plain"]["ttr_s"] == 375              # the phase went on


def test_fault_phase_stops_at_once_on_sigterm(fc):
    clock = [0.0]

    def sleep(s):
        clock[0] += s
        if clock[0] > 2000:
            raise fc.Stopped()
    with pytest.raises(fc.Stopped):
        fc.run_phase(FakeCluster(clock), lambda **e: None, 99999, "c1", clock=lambda: clock[0], sleep=sleep)


def test_test_mode_exercises_every_fault_type_within_its_budget(fc):
    fc.configure(True)
    try:
        assert {f for f, _ in fc.SLOTS} == {"brute-force", "broken-deploy", "memory-leak", "stop-node"}
        assert fc.SLOTS[0] == ("brute-force", "plain") and ("brute-force", "ours") in fc.SLOTS[1:]
        assert all(c == "ours" for f, c in fc.SLOTS if f != "brute-force")
        assert fc.typical_s() + 900 < 4200                                  # pilot.sh test fault budget
        res, cl, evs, took = run(fc, end_in=4200)
        assert not any("skipped" in v for v in res.values()) and took < 4200
    finally:
        sys.modules.pop("faultcmp", None)


# ---------------- launcher and permissions ----------------

def test_launcher_ships_the_fault_code_and_the_job_gets_its_settings():
    sh = (ROOT / "experiments" / "pilot.sh").read_text()
    assert "--from-file=faultcmp.py=experiments/faultcmp.py" in sh and "${FAULT_END}" in sh
    job = (ROOT / "deploy" / "pilot" / "pilot-job.yaml").read_text()
    for v in ("FAULTS", "FAULT_END", "FAULT_C"):
        assert f'{{name: {v}, value: "${{{v}}}"}}' in job
    assert "resourceNames: [web-blocklist], verbs: [get]" in job


def test_aws_script_removes_the_fault_permission_too():
    s = (ROOT / "scripts" / "pilot_aws.sh").read_text()
    assert "ec2:StopInstances" in s and "aws:ResourceTag/aws:autoscaling:groupName" in s
    assert "delete-role-policy --role-name capstone-ec2-role --policy-name capstone-pilot-faults" in s


# ---------------- the driver's run() end to end, every cluster / AWS call stubbed, fake clock ----------------

def test_driver_run_end_to_end_offline(monkeypatch, dry, tmp_path):
    _, plan = dry
    p = load(monkeypatch, METHODS=",".join(f"{'c1' if m == 'c' else m}@{r}" for m, r in
                                         [("a", "r1"), ("b", "r1"), ("c", "r1"), ("c", "r2"), ("b", "r2"), ("a", "r2"),
                                          ("b", "r3"), ("c", "r3"), ("a", "r3")]),
             SKIP_W="a,b", TAIL_S="1200", FAULTS="1", TRACE_START="1000000", TEARDOWN_AT_END="0")
    now = [1000000.0 - 600]
    calls = []

    class FakeTime:
        @staticmethod
        def time():
            return now[0]

    def wait_abs(t):
        now[0] = max(now[0], t)

    def rec(name):
        return lambda *a, **k: calls.append((name, a, k, now[0]))
    monkeypatch.setattr(p, "time", FakeTime)
    monkeypatch.setattr(p, "wait_abs", wait_abs)
    monkeypatch.setattr(p.json, "load", lambda f: plan)
    monkeypatch.setattr(p, "open", lambda *a, **k: None, raising=False)
    for name in ("web_patch", "set_locust", "loop_configure", "loop_location", "loop_recommend", "tt_on", "tt_off",
                 "hpa", "save_locust_log", "start_state"):
        monkeypatch.setattr(p, name, rec(name))
    monkeypatch.setattr(p, "ensure_one_web_worker", lambda: "i-web")
    monkeypatch.setattr(p, "extra_sample", lambda k: {})
    monkeypatch.setattr(p, "threshold", lambda stop: None)
    monkeypatch.setattr(p, "fault_phase", lambda c: calls.append(("fault_phase", (c,), {}, now[0])) or "finished")
    monkeypatch.setattr(p, "web_settled", lambda t: True)
    monkeypatch.setattr(p, "remove_worker_retry", lambda iid, seg: True)
    samples = []
    monkeypatch.setattr(p.planb, "sample", lambda seg, off: samples.append({"seg": seg["id"], "t": now[0]}) or
                        p.planb.SAMPLES.append({}))
    for name in ("save", "safe_state", "remove_worker"):
        monkeypatch.setattr(p.planb, name, lambda *a, **k: None)
    monkeypatch.setattr(p.planb, "web_worker_ids", lambda: ([], {}))
    monkeypatch.setattr(p.planb, "ev", lambda **e: calls.append(("ev", (), e, now[0])))
    monkeypatch.setattr(p, "ev", lambda **e: calls.append(("ev", (), e, now[0])))
    monkeypatch.setattr(p.signal if hasattr(p, "signal") else __import__("signal"), "signal", lambda *a: None)

    p.run()

    evs = [c[2] for c in calls if c[0] == "ev"]
    assert evs[-1] == {"event": "driver_end", "reason": "finished"}
    starts, d, _ = p.schedule(1000000)
    locust = [(c[1][0], c[3]) for c in calls if c[0] == "set_locust"]
    assert len(locust) == 9
    for (trace_start, at), m in zip(locust, p.METHODS):
        assert trace_start == starts[m] - plan["repeats"][p.repeat(m)]["offset_s"]       # its own block
        assert at <= (starts[m] if p.kind(m) == "c" else d[m])                          # Locust set before it plays
    switched = [(c[0], c[1][0] if c[1] else None) for c in calls if c[0] in ("tt_on", "hpa", "loop_location")]
    assert switched.count(("loop_location", "cluster")) == 3 and switched.count(("tt_on", None)) == 6
    assert [c[1][1] for c in calls if c[0] == "loop_configure"] == ["c1@r1", "c1@r2", "c1@r3"]
    assert len([c for c in calls if c[0] == "start_state"]) == 9
    assert [c for c in calls if c[0] == "fault_phase"][0][1] == ("c1",)
    assert calls[[c[0] for c in calls].index("fault_phase")][3] >= d["a@r3"] + 3600 + 1200   # after the last tail
    per = {}
    for s in samples:
        per[s["seg"]] = per.get(s["seg"], 0) + 1
    for m in p.METHODS:
        assert per[f"{m}-D"] == 240 and per[f"{m}-tail"] == 80                          # 60 + 20 min of 15-s samples
        assert per.get(f"{m}-W", 0) == (240 if p.kind(m) == "c" else 0)


# ---------------- boundary removal: settle first, retry (val1: c0 / c1 drain 404 kept the W worker into D) ----------

class R:
    def __init__(self, status, message=""):
        self.status, self.message, self.action_id = status, message, 1


def boundary_stubs(monkeypatch, p, results, in_asg=True):
    acts, evs = [], []
    monkeypatch.setattr(p.planb, "act", lambda a, prm, by="x": acts.append((a, prm, by)) or results.pop(0))
    monkeypatch.setattr(p.planb, "web_worker_ids", lambda: (["i-w"], {"asg_instances": ["i-w", "i-lg"] if in_asg else ["i-lg"]}))
    monkeypatch.setattr(p, "web_settled", lambda t: evs.append(("settled", t)) or True)
    monkeypatch.setattr(p, "ev", lambda **e: evs.append(e))
    monkeypatch.setattr(p.STOP, "wait", lambda s: False)
    return acts, evs


def test_removal_retries_after_the_val1_drain_404(monkeypatch):
    p = load(monkeypatch)
    acts, evs = boundary_stubs(monkeypatch, p, [R("failed", "NotFoundException: (404) pods web-x not found"), R("success")])
    assert p.remove_worker_retry("i-w", "c0@r1-boundary") is True
    assert len(acts) == 2 and acts[0] == ("scale_nodes", {"delta": -1, "instance_id": "i-w"}, "teardown")
    assert ("settled", 60) in evs                                    # web let settle between attempts
    assert [e.get("event") for e in evs if isinstance(e, dict)] == ["worker_remove_retry", "worker_removed"]


def test_removal_never_decrements_twice_and_reports_a_final_failure(monkeypatch):
    p = load(monkeypatch)
    acts, evs = boundary_stubs(monkeypatch, p, [], in_asg=False)      # already gone from the ASG
    assert p.remove_worker_retry("i-w", "x") is True and acts == []
    p = load(monkeypatch)
    acts, evs = boundary_stubs(monkeypatch, p, [R("failed")] * 3)
    assert p.remove_worker_retry("i-w", "x") is False and len(acts) == 3
    assert evs[-1]["event"] == "worker_remove_failed"


def test_boundary_scales_web_down_before_d_and_drains_only_when_settled(monkeypatch, dry):
    """In the end-to-end driver: for every c run, web -> 3 happens PRE_S before D (inside W), and the worker removal
    comes after a settle check, at D."""
    _, plan = dry
    p = load(monkeypatch, METHODS="c1b@r1", SKIP_W="a,b", TAIL_S="1200", TRACE_START="1000000", TEARDOWN_AT_END="0")
    now = [1000000.0 - 600]
    calls = []

    class FakeTime:
        @staticmethod
        def time():
            return now[0]
    monkeypatch.setattr(p, "time", FakeTime)
    monkeypatch.setattr(p, "wait_abs", lambda t: now.__setitem__(0, max(now[0], t)))
    monkeypatch.setattr(p.json, "load", lambda f: plan)
    monkeypatch.setattr(p, "open", lambda *a, **k: None, raising=False)
    for name in ("set_locust", "loop_configure", "loop_location", "loop_recommend", "tt_on", "tt_off", "hpa",
                 "save_locust_log", "start_state"):
        monkeypatch.setattr(p, name, lambda *a, _n=name, **k: calls.append((_n, now[0])))
    monkeypatch.setattr(p, "web_patch", lambda **k: calls.append((f"web_patch {k}", now[0])))
    monkeypatch.setattr(p, "web_settled", lambda t: calls.append((f"settled {t}", now[0])) or True)
    monkeypatch.setattr(p, "remove_worker_retry", lambda iid, seg: calls.append((f"remove {iid} {seg}", now[0])) or True)
    monkeypatch.setattr(p, "ensure_one_web_worker", lambda: "i-web")
    monkeypatch.setattr(p, "extra_sample", lambda k: {})
    monkeypatch.setattr(p.planb, "sample", lambda seg, off: p.planb.SAMPLES.append({}))
    for name in ("save", "safe_state"):
        monkeypatch.setattr(p.planb, name, lambda *a, **k: None)
    monkeypatch.setattr(p.planb, "web_worker_ids", lambda: (["i-web"], {"asg_instances": ["i-web"]}))
    monkeypatch.setattr(p, "ev", lambda **e: None)
    monkeypatch.setattr(p.planb, "ev", lambda **e: None)
    import signal
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    p.run()
    starts, d, _ = p.schedule(1000000)
    td = d["c1b@r1"]
    names = [c[0] for c in calls]
    i3 = names.index("web_patch {'replicas': 3}")
    assert td - p.PRE_S <= calls[i3][1] < td                          # inside W, PRE_S before D
    assert names[i3 + 1] == f"settled {p.PRE_S - 15}"
    j = names.index("remove i-web c1b@r1-boundary")
    assert calls[j][1] >= td and names[j - 1] == "settled 30" and names[j + 1] == "start_state"


# ---------------- finaltest 2026-11-26 findings ----------------

def test_ours_brute_force_never_sees_the_plain_attack_in_its_login_window(fc):
    res, cl, evs, _ = run(fc)
    starts = {e["slot"]: e for e in evs if e.get("event") == "fault_slot_start"}
    assert not [e for e in evs if e.get("event") == "fault_wait"]          # full timing: already > 660 s apart
    fc.configure(True)
    fc.SLOTS = [("brute-force", "plain"), ("brute-force", "ours")]        # back to back: the wait must apply
    try:
        res, cl, evs, _ = run(fc)
        w = [e for e in evs if e.get("event") == "fault_wait"]
        assert len(w) == 1 and w[0]["slot"] == "brute-force/ours" and w[0]["wait_s"] > 0
        inj = [c for c in cl.calls if c[0] == "inject"]
        assert inj[0][1:3] == ("brute-force", "plain") and inj[1][1:3] == ("brute-force", "ours")
    finally:
        sys.modules.pop("faultcmp", None)
    assert starts


# ---------------- finaltest2 2026-11-26 finding ----------------

def test_no_ours_slot_runs_while_the_plain_attack_is_in_the_login_window(fc):
    fc.configure(True)                              # finaltest2 order: bf plain, then broken-deploy/ours at once
    try:
        res, cl, evs, _ = run(fc)
        w = [e for e in evs if e.get("event") == "fault_wait"]
        assert w and w[0]["slot"] == "broken-deploy/ours"
        starts = {e["slot"]: e["time"] if "time" in e else None for e in evs if e.get("event") == "fault_start"}
        inj = [c for c in cl.calls if c[0] == "inject"]
        assert [c[1:3] for c in inj] == fc.SLOTS
        assert not [e for e in evs if e.get("event") in ("fault_slot_error", "fault_contaminated")]
        assert starts
    finally:
        sys.modules.pop("faultcmp", None)


def test_ours_slots_start_after_login_clear(fc):
    fc.configure(True)
    try:
        clock = [1000.0]
        cl = FakeCluster(clock)
        evs = []
        sleep = lambda s: clock.__setitem__(0, clock[0] + s)        # noqa: E731
        ev = lambda **e: evs.append(dict(e, t=clock[0]))           # noqa: E731
        fc.run_phase(cl, ev, 1000 + 20000, "c1", clock=lambda: clock[0], sleep=sleep)
        st_ = {e["slot"]: e["t"] for e in evs if e.get("event") == "fault_start"}
        for sid, t in st_.items():
            if sid.endswith("/ours"):
                assert t >= st_["brute-force/plain"] + fc.LOGIN_CLEAR_S
    finally:
        sys.modules.pop("faultcmp", None)


def test_brute_force_with_the_attacker_already_blocked_is_a_slot_error(fc):
    clock = [1000.0]

    class Blocked(FakeCluster):
        def active_blocks(self): return {fc.ATTACKER: "2026-11-26T19:21:14Z"}
    cl = Blocked(clock)
    evs = []
    sleep = lambda s: clock.__setitem__(0, clock[0] + s)        # noqa: E731
    res = fc.run_phase(cl, lambda **e: evs.append(e), 1000 + 20000, "c1", clock=lambda: clock[0], sleep=sleep)
    assert "contaminated" in res["brute-force/plain"]["error"] and "contaminated" in res["brute-force/ours"]["error"]
    assert not [c for c in cl.calls if c[0] == "inject" and c[1] == "brute-force"]
    assert res["broken-deploy/ours"]["recovered"]


def test_brute_force_whose_logins_were_refused_is_flagged_contaminated(fc):
    clock = [1000.0]

    class Refused(FakeCluster):
        def inject(self, fault, start):
            d = super().inject(fault, start)
            return {"logins": 300, "status_401": 0} if fault == "brute-force" else d
    cl = Refused(clock)
    evs = []
    sleep = lambda s: clock.__setitem__(0, clock[0] + s)        # noqa: E731
    res = fc.run_phase(cl, lambda **e: evs.append(e), 1000 + 20000, "c1", clock=lambda: clock[0], sleep=sleep)
    assert res["brute-force/ours"]["contaminated"] and res["brute-force/plain"]["contaminated"]
    assert {e["slot"] for e in evs if e.get("event") == "fault_contaminated"} == {"brute-force/plain", "brute-force/ours"}
    assert "contaminated" not in res["broken-deploy/ours"]


# ---------------- 2026-11-27 corrections (before any final result) ----------------

class _LeakPB:
    """Fake planb for K8sCluster.inject('memory-leak'): the Deployment's image and pod restarts over a fake clock."""

    def __init__(self, clock, rollback_at=None):
        self.clock, self.rollback_at, self.image = clock, rollback_at, "shrinivas02/web:v1.1"
        self.restarts = 0

    def web_patch(self, image=None, replicas=None):
        if image:
            self.image = image

    def wait_until(self, fn, timeout, every=5):
        return True

    def k8s(self):
        pb = self

        class C:
            def container(self):
                return types.SimpleNamespace(image=pb.image, restart_count=pb.restarts,
                                             last_state=types.SimpleNamespace(terminated=types.SimpleNamespace(
                                                 reason="OOMKilled" if pb.restarts else "Completed")))

            def AppsV1Api(self):
                return types.SimpleNamespace(read_namespaced_deployment=lambda *a: self.deploy())

            def deploy(self):
                if pb.rollback_at is not None and pb.clock[0] >= pb.rollback_at:
                    pb.image = "shrinivas02/web:v1.1"
                return types.SimpleNamespace(
                    spec=types.SimpleNamespace(replicas=4, template=types.SimpleNamespace(
                        spec=types.SimpleNamespace(containers=[types.SimpleNamespace(image=pb.image)]))),
                    status=types.SimpleNamespace(available_replicas=4, updated_replicas=4, observed_generation=1),
                    metadata=types.SimpleNamespace(generation=1))

            def CoreV1Api(self):
                p = types.SimpleNamespace(status=types.SimpleNamespace(container_statuses=[self.container()]))
                return types.SimpleNamespace(list_namespaced_pod=lambda *a, **k: types.SimpleNamespace(items=[p]))
        return C()


def _leak(fc, monkeypatch, rollback_at=None):
    clock = [1000.0]
    pb = _LeakPB(clock, rollback_at)
    calls = []

    def get(url, params=None, timeout=None):
        calls.append(clock[0])
        assert pb.image == "shrinivas02/web:v1-leaky"                      # never leaks into the restored v1.1
        if len(calls) % 12 == 0:
            pb.restarts += 1                                               # an OOM restart every 12 calls
        return types.SimpleNamespace(status_code=200)
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=get))
    monkeypatch.setattr(fc.time, "time", lambda: clock[0])
    monkeypatch.setattr(fc.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    d = fc.K8sCluster(pb, None).inject("memory-leak", 1000.0)
    return d, calls, clock[0]


def test_memory_leak_repeats_for_the_whole_window_without_a_rollback(fc, monkeypatch):
    d, calls, end = _leak(fc, monkeypatch)
    assert d["stopped"] == "observation window ended" and end >= 1000 + fc.OBSERVE_S - 15
    assert d["leak_calls"] == len(calls) >= fc.OBSERVE_S - 20                # one call a second, all window
    assert d["restarts"] >= 2 and d["oom_reached"]                         # repeated OOMs (plain)


def test_memory_leak_stops_the_moment_the_image_is_rolled_back(fc, monkeypatch):
    d, calls, end = _leak(fc, monkeypatch, rollback_at=1100.0)
    assert d["stopped"] == "image changed to shrinivas02/web:v1.1"
    assert max(calls) < 1100 and end < 1102                                 # no call after the rollback


def test_fault_slots_and_window_can_be_overridden_for_a_standalone_phase(fc):
    order = "brute-force/plain,brute-force/ours,memory-leak/plain,memory-leak/ours,broken-deploy/ours,stop-node/ours"
    try:
        fc.configure(True, order, "600")
        assert fc.SLOTS == [tuple(x.split("/")) for x in order.split(",")] and fc.OBSERVE_S == 600
        res, cl, evs, took = run(fc, end_in=fc.typical_s() + 1200)
        assert [(c[1], c[2]) for c in cl.calls if c[0] == "inject"] == fc.SLOTS
        assert not any("skipped" in v or "error" in v for v in res.values())
        assert all(v.get("ttr_s") is not None for k, v in res.items() if k.endswith("/ours"))
        st_ = [e for e in evs if e.get("event") == "fault_wait"]
        assert [e["slot"] for e in st_] == ["brute-force/ours"] and st_[0]["wait_s"] <= 60   # 600-s window: short wait
        for bad in ("memory-leak/maybe", "disk/ours", ""):
            with pytest.raises(ValueError):
                fc.parse_slots(bad)
        with pytest.raises(ValueError):
            fc.configure(True, None, "60")
    finally:
        sys.modules.pop("faultcmp", None)


def test_pilot_sh_has_a_standalone_fault_job_and_passes_the_overrides():
    sh = (ROOT / "experiments" / "pilot.sh").read_text()
    job = (ROOT / "deploy" / "pilot" / "pilot-job.yaml").read_text()
    assert "  faults)" in sh and "METHODS=none FAULTS=1" in sh and "TEARDOWN=${TEARDOWN:-1}" in sh
    assert "${FAULT_SLOTS} ${FAULT_OBSERVE_S}" in sh and "faultcmp.py typical" in sh
    assert '"${FAULT_SLOTS}"' in job and '"${FAULT_OBSERVE_S}"' in job


def test_fault_setup_requests_a_worker_at_once_when_none_is_listed(fc):
    calls = []

    class PB:
        def __init__(self, ids):
            self.ids = ids

        def web_worker_ids(self):
            return self.ids, {}

        def wait_until(self, fn, timeout, every=5):
            calls.append(("wait", timeout))
            return True

    class PL:
        def ensure_one_web_worker(self):
            calls.append(("launch",))
    fc.K8sCluster(PB([]), PL()).ensure_worker(600)
    assert calls == [("launch",)]                                         # finaltest: waited 600 s first
    calls.clear()
    fc.K8sCluster(PB(["i-new"]), PL()).ensure_worker(600)
    assert calls == [("wait", 600)]                                       # a joining replacement: wait for it


# ---------------- 2026-11-28 driver tidy-up: safe-state removal (final run 15:26:26Z drain 404) ----------------

def planb_stubs(monkeypatch, pb, results, ids=("i-w",)):
    acts, evs = [], []
    monkeypatch.setattr(pb, "act", lambda a, prm, by="x": acts.append((a, prm, by)) or results.pop(0))
    monkeypatch.setattr(pb, "web_worker_ids", lambda: (list(ids), {"asg_instances": list(ids) + ["i-lg"]}))
    monkeypatch.setattr(pb, "web_settled", lambda t: evs.append(("settled", t)) or True)
    monkeypatch.setattr(pb, "ev", lambda **e: evs.append(e))
    monkeypatch.setattr(pb.STOP, "wait", lambda s: False)
    return acts, evs


def test_safe_state_removal_retries_like_the_boundary_and_logs_removed_only_on_success(monkeypatch):
    p = load(monkeypatch)
    pb = p.planb
    acts, evs = planb_stubs(monkeypatch, pb, [R("failed", "NotFoundException: (404) pods web-x not found"), R("success")])
    assert pb.remove_worker("i-w", "safe_state") is True
    assert len(acts) == 2 and ("settled", 60) in evs
    names = [e.get("event") for e in evs if isinstance(e, dict)]
    assert names == ["worker_remove_retry", "worker_removed"]


def test_a_failed_removal_is_never_logged_as_removed(monkeypatch):
    p = load(monkeypatch)
    pb = p.planb
    acts, evs = planb_stubs(monkeypatch, pb, [R("failed")] * 3)
    assert pb.remove_worker("i-w", "safe_state") is False and len(acts) == 3
    names = [e.get("event") for e in evs if isinstance(e, dict)]
    assert "worker_removed" not in names and names[-1] == "worker_remove_failed"
    acts, evs = planb_stubs(monkeypatch, pb, [])
    assert pb.remove_worker(None, "setup") is True and acts == []
    assert [e.get("event") for e in evs if isinstance(e, dict)] == ["worker_remove_skipped"]


def test_safe_state_lets_web_settle_before_draining(monkeypatch):
    p = load(monkeypatch)
    pb = p.planb
    order = []
    acts, evs = planb_stubs(monkeypatch, pb, [R("success")])
    monkeypatch.setattr(pb, "web_patch", lambda **k: order.append(("web_patch", k.get("replicas"))))
    monkeypatch.setattr(pb, "web_settled", lambda t: order.append(("settled", t)) or True)
    real_act = pb.act
    monkeypatch.setattr(pb, "act", lambda a, prm, by="x": order.append(("act", a)) or real_act(a, prm, by))

    class Apps:
        def patch_namespaced_deployment_scale(self, *a, **k):
            return None

    class Core:
        def list_namespaced_pod(self, *a, **k):
            return types.SimpleNamespace(items=[])
    monkeypatch.setattr(pb, "k8s", lambda: types.SimpleNamespace(AppsV1Api=Apps, CoreV1Api=Core))
    pb.safe_state("finished")
    assert order.index(("web_patch", 3)) < order.index(("settled", 60)) < order.index(("act", "scale_nodes"))
    names = [e.get("event") for e in evs if isinstance(e, dict)]
    assert "worker_removed" in names and "safe_state_error" not in names


def test_pilot_boundary_uses_the_shared_removal(monkeypatch):
    p = load(monkeypatch)
    seen = {}
    monkeypatch.setattr(p.planb, "remove_worker", lambda iid, seg, tries=3, **k: seen.update(iid=iid, seg=seg, tries=tries, **k) or True)
    assert p.remove_worker_retry("i-w", "c1b@r1-boundary") is True
    assert seen["iid"] == "i-w" and seen["tries"] == 3 and seen["settle"] is p.web_settled and seen["emit"] is p.ev
