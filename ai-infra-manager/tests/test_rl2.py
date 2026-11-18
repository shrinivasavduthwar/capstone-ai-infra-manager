"""ml/rl2.py: RL v2 environment (masks, randomisation, hybrid safety) with fixed twin parameters."""
import numpy as np
import pytest

from ml import rl, rl2
from tests.test_twin import fixed  # noqa: F401  (fixture)

TR = {"k_ramp": 3.0, "lag": 1.0, "warm_cap": 1.0, "warm_s": 30, "conn_life_s": 20.0}


@pytest.fixture
def v2(fixed, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rl2, "twin_v2", lambda: dict(TR))
    monkeypatch.setattr(rl2, "NOMINAL", None)
    return fixed


def test_masks_respect_guardrails_and_cooldowns(v2):
    env = rl2.InfraEnvV2(rl.episodes("val"), seed=0, randomize=False)
    env.reset()
    m = env.action_masks()
    assert m[0] and not m[5]                       # wait ok; no worker to remove
    assert m[4]                                    # node +1 allowed
    env.step(4)                                    # request the worker
    assert not env.action_masks()[4]               # max 1 worker
    env.step(2)                                    # pods +1
    assert not env.action_masks()[2]               # pods-up cooldown (45 s) after a 30 s step


def test_masked_invalid_action_does_nothing(v2):
    env = rl2.InfraEnvV2(rl.episodes("val"), seed=0, randomize=False)
    env.reset()
    w = env.w
    spec = w.sim.spec
    env.step(5)                                    # nodes-1 with no worker: masked, ignored
    assert w.sim.spec == spec and w.refused == 0 and w.executed == 0


def test_obs_shape_and_reward_weights(v2):
    env = rl2.InfraEnvV2(rl.episodes("train"), seed=1, randomize=True)
    obs, _ = env.reset()
    assert obs.shape == (rl2.Features.n,) and np.isfinite(obs).all()
    assert 2 * rl2.R_SLA > 5 * rl2.R_COST * 0.0923     # one SLA minute costs more than 5 worker-hours


def test_injected_spikes_and_warp():
    rng = np.random.default_rng(0)
    d = np.full(120, 100.0)
    s = rl2.inject_spikes(d, rng)
    assert s.max() > 125 and s.min() == 100 and len(s) == 120
    assert len(rl2.warp(d, 1.25)) < 120 < len(rl2.warp(d, 0.8))


def test_hybrid_never_removes_worker_when_server_alone_would_breach(v2):
    env = rl2.InfraEnvV2(rl.episodes("val"), seed=0, hybrid=True, randomize=False)
    env.reset()
    w = env.w
    w.sim.apply("scale_nodes", {"delta": 1})
    w.sim.t += 100                                  # worker Ready, cooldowns over
    w.hist.extend([400.0] * 10)                     # far above what 4 server pods hold
    assert not rl2.safe_to_remove_worker(w)
    assert not rl2.mask_hybrid(w, rules_acted=False)[1]


def test_sweep_penalty_mapping():
    # x worker-hours per SLA minute: 2 violating steps cost as much as x hours of one worker
    for x in rl2.SWEEP_X:
        assert 2 * rl2.sla_weight(x) == pytest.approx(x * rl2.R_COST * rl2.WORKER_USD_H)
    t = {"sla_violation_min": 1.0, "severity": 0.0, "worker_usd": 0.0, "actions": 0, "pod_hours": 0.0}
    assert rl2.penalty_reward(t, 10) == pytest.approx(-10 * rl2.R_COST * rl2.WORKER_USD_H)


def test_sweep_winner_only_for_rl_picks(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(rl2, "RESULTS", tmp_path)
    monkeypatch.setattr(rl2, "MODELS", tmp_path)
    assert rl2.sweep_winner() is None                         # no sweep result
    f = tmp_path / "day6v2_sweep_val.json"
    seeds = {"hybrid_p1": {"chosen_seed": 1}}
    f.write_text(json.dumps({"selection": {"chosen": "rules_v2"}, "seeds": seeds}))
    assert rl2.sweep_winner() is None                         # rules won: nothing added
    f.write_text(json.dumps({"selection": {"chosen": "hybrid_p1"}, "seeds": seeds}))
    assert rl2.sweep_winner() is None                         # model file missing
    (tmp_path / "rl_hybrid_p1_seed1.zip").write_bytes(b"")
    name, path, hyb = rl2.sweep_winner()
    assert (name, path.name, hyb) == ("hybrid_p1", "rl_hybrid_p1_seed1.zip", True)
