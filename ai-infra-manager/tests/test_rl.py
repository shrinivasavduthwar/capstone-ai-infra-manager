"""ml/rl.py: environment mechanics and baselines in the twin (fixed twin parameters, no training)."""
import numpy as np
import pytest

from ml import rl
from tests.test_twin import fixed  # noqa: F401  (fixture)


def test_day_allocation_never_reads_day8_or_night3_test_for_training():
    names = [e["name"] for e in rl.episodes("train")]
    assert not any(n in names for n in ("night3_day10", "night3_day11", "night3_day8", "night3_day9"))
    assert "night3_day0" not in names               # day 0 is only seasonal history
    assert [e["name"] for e in rl.episodes("night4", night4=True)][0] == "night4_day1"


def test_env_step_obs_and_reward(fixed):  # noqa: F811
    env = rl.InfraEnv(rl.episodes("val"), randomize=False)
    obs, _ = env.reset()
    assert obs.shape == (15,) and np.isfinite(obs).all()
    total, done, n = 0.0, False, 0
    while not done:
        obs, r, done, _, info = env.step(0)        # always wait
        total += r
        n += 1
    assert n == rl.DAY and total < 0


def test_refused_actions_are_counted(fixed):  # noqa: F811
    env = rl.InfraEnv(rl.episodes("val"), randomize=False)
    env.reset()
    env.step(2)                                     # pods +1: ok
    _, _, _, _, info = env.step(2)                  # within the 45 s pods-up cooldown
    assert info["status"].startswith("rejected") and env.w.refused == 1


@pytest.mark.parametrize("make", [rl.RulesPolicy, rl.HPAPolicy, rl.ThresholdPolicy, rl.AWSTargetTracking])
def test_baselines_run_inside_guardrails(make, fixed):  # noqa: F811
    r = rl.run_policy(make(), rl.episodes("val")[0])
    assert r["steps"] == rl.DAY and r["worker_hours"] is not None and r["worker_hours"] <= 1.0 + 1e-9
