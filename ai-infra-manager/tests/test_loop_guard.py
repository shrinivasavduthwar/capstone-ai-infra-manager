"""One active agent loop (laptop OR cluster, never both): control ConfigMap + Lease in core/actions.py."""
import pytest

from agents import loop as loop_mod
from core import actions
from core.config import settings
from tests.test_actions import STATE, run
from tests.test_actions import fake_world  # noqa: F401  (autouse fixture)


@pytest.mark.parametrize("control,location,ok", [
    (None, "laptop", True),                          # no ConfigMap yet (before the in-cluster deploy) = laptop
    (None, "cluster", False),
    ({"loop_location": "cluster"}, "cluster", True),
    ({"loop_location": "cluster"}, "laptop", False),
    ({"loop_location": "none"}, "laptop", False),
    ({"loop_location": "none"}, "cluster", False),
    ({"loop_location": "both"}, "laptop", False),    # anything else: nobody runs
])
def test_only_the_configured_location_may_run(control, location, ok):
    assert actions.loop_location_allowed(control, location)[0] is ok


def test_lease_rules():
    assert actions.lease_decision(None, "laptop/a/1", 1000)[0]
    assert actions.lease_decision({"holder": "laptop/a/1", "renew": 990, "duration": 90}, "laptop/a/1", 1000)[0]
    ok, why = actions.lease_decision({"holder": "cluster/p/7", "renew": 990, "duration": 90}, "laptop/a/1", 1000)
    assert not ok and "held by cluster/p/7" in why
    ok, why = actions.lease_decision({"holder": "cluster/p/7", "renew": 800, "duration": 90}, "laptop/a/1", 1000)
    assert ok and "expired" in why                   # a crashed loop's lease runs out after 90 s


def test_agent_actions_need_a_fresh_lease(monkeypatch, fake_world):  # noqa: F811
    monkeypatch.setattr(settings, "require_loop_lease", True)
    monkeypatch.setattr(actions, "_LEASE", {"holder": None, "until": 0.0})
    r = run("scale_pods", {"replicas": 4}, requested_by="agent")
    assert r.status == "rejected" and "active-loop lease" in r.message and fake_world["calls"] == []
    assert run("scale_pods", {"replicas": 4}, requested_by="human").status == "success"   # humans unaffected
    monkeypatch.setattr(actions, "_LEASE", {"holder": "laptop/a/1", "until": 1e12})
    r = run("scale_pods", {"replicas": 5}, requested_by="agent")   # past the guard (only the 45-s cooldown left)
    assert "lease" not in r.message and "cooldown" in r.message


class CountingLoop:
    mode, dry_run, passes = "autonomous", False, 0

    def run_once(self):
        self.passes += 1
        return {}


def test_idle_loop_runs_no_pass(capsys):
    lp, t = CountingLoop(), {"now": 0.0}
    answers = iter([{"ok": False, "why": "held by cluster/p/7"}, {"ok": False, "why": "held by cluster/p/7"},
                    {"ok": True, "why": "lease free"}, {"ok": True, "why": "lease renewed"}])
    loop_mod.run(lp, 30, end=120, now=lambda: t["now"], sleep=lambda s: t.update(now=t["now"] + s),
                 report=lambda st, sec: None, guard=lambda: next(answers))
    out = capsys.readouterr().out
    assert lp.passes == 2
    assert out.count("IDLE (not the active loop)") == 1 and "ACTIVE again" in out


def test_the_loop_cli_turns_the_guard_on():
    src = (loop_mod.__file__)
    text = open(src).read()
    assert "settings.require_loop_lease = True" in text and "guard=lambda: acquire_loop_lease" in text
