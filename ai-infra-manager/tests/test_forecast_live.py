"""Live forecaster (ml/forecast_night3.predict_live) with fake Prometheus history: one compressed
day of history required, idle/out-of-range history refused, seasonal naive = yesterday's values."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
import torch

from agents import decision as dec
from ml import forecast_night3 as f3
from tests.test_decision import FC, decide, inputs, text, with_ml

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def history(n=240, level=120.0, end=NOW, step=15):
    t = end.timestamp() - step * np.arange(n)[::-1]
    rps = level + 60 * np.sin(np.arange(n) / 240 * 2 * np.pi)          # a daily shape
    return pd.DataFrame({"timestamp": t, "request_rate": rps, "cpu_cores": rps / 100,
                         "p95_latency": 0.13, "node_cpu_busy": 0.5})


def fetch_of(df):
    return lambda end, steps: df


def tiny_model():
    torch.manual_seed(0)
    net = f3.Net(seasonal=True)
    net.eval()
    meta = {"mu": [0.0] * len(f3.FEATS), "sd": [1.0] * len(f3.FEATS), "rs": 1.0, "seasonal": True}
    return net, meta


@pytest.mark.parametrize("model", ["lstm_night3", "seasonal_naive"])
def test_less_than_one_day_of_history_means_no_forecast(model):
    r = f3.predict_live(NOW, fetch=fetch_of(history(n=180)), model=model, loader=tiny_model)
    assert r["usable"] is False and "less than one compressed day" in r["why"] and "reactive only" in r["why"]


def test_idle_history_is_outside_the_trained_range():
    idle = history().assign(request_rate=0.0, cpu_cores=0.0)        # measured case: 0 req/s for an hour
    r = f3.predict_live(NOW, fetch=fetch_of(idle), model="lstm_night3", loader=tiny_model)
    assert r["usable"] is False and "below the range" in r["why"]


def test_stale_history_means_no_forecast():
    old = history(end=datetime(2026, 11, 18, 11, 50, tzinfo=timezone.utc))
    r = f3.predict_live(NOW, fetch=fetch_of(old), model="seasonal_naive")
    assert r["usable"] is False and "not fresh" in r["why"]


def test_seasonal_naive_repeats_yesterday():
    h = history()
    r = f3.predict_live(NOW, fetch=fetch_of(h), model="seasonal_naive")
    assert r["usable"] and r["model"] == "seasonal_naive"
    assert r["rps"] == pytest.approx(list(h["request_rate"].iloc[:40].round(2)), abs=0.01)


def test_lstm_forecast_is_finite_with_margin():
    r = f3.predict_live(NOW, fetch=fetch_of(history()), model="lstm_night3", loader=tiny_model)
    assert r["usable"] and len(r["rps"]) == 40 and np.isfinite(r["rps"]).all()
    assert r["demand_peak_conservative"] == pytest.approx(max(0, r["rps_peak"] - r["val_mae_at_peak"]), abs=0.01)


def test_decision_says_reactive_only_without_history():
    fc = {"usable": False, "model": "lstm_night3",
          "why": "less than one compressed day of history (180 of 240 samples, 45 of 60 min): no forecast, reactive only"}
    d, _ = decide(with_ml(inputs(rps=100.0, rps5=95.0, p95=0.15, spec=3), fc))
    assert "forecast not used: less than one compressed day" in text(d) and "reactive only" in text(d)


def test_decision_names_the_live_model():
    d, _ = decide(with_ml(inputs(rps=100.0, rps5=95.0, p95=0.15, spec=3), {**FC, "model": "seasonal_naive"}))
    assert "forecast (seasonal naive)" in text(d)


def test_live_default_is_seasonal_naive_with_its_own_validation_gate():
    """2026-11-20: live forecaster = seasonal_naive (controller-induced feature shift in the LSTM); each model's
    trust thresholds must equal its Night 3 VALIDATION calibration (experiments/results/forecast_trust_calibration.json)."""
    import json
    from core.config import settings
    cal = json.loads((f3.ROOT / "experiments" / "results" / "forecast_trust_calibration.json").read_text())
    assert settings.forecaster == "seasonal_naive"
    for model, (ratio, dev) in settings.forecast_trust_thresholds.items():
        if model == "lstm_demand_only":       # candidate c2: its own validation file (tests/test_candidates.py)
            continue
        assert (ratio, dev) == (cal[model]["chosen"]["max_error_ratio"], cal[model]["chosen"]["max_pattern_dev"])


def test_lstm_stays_selectable(monkeypatch):
    from core.config import settings
    monkeypatch.setattr(settings, "forecaster", "lstm_night3")
    r = f3.predict_live(NOW, fetch=fetch_of(history()), loader=tiny_model)
    assert r["usable"] and r["model"] == "lstm_night3"
