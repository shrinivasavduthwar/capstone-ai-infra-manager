"""Forecaster training/serving parity (like the PPO feature-parity test): for the same recorded data, the LIVE
path (forecast_night3.predict_live, fed through a fake Prometheus fetch) must build exactly the model inputs the
OFFLINE evaluation path builds (windows() on a load()-style frame): same 120 x 6 features (time of day aligned
to forecast_day_origin_epoch), same 40 seasonal values, same outputs.

The Day 7 replay (python -m ml.forecast_parity, experiments/results/forecast_parity_day7.json) runs the same
comparison on the real measured data: max difference 0.0 for every input, 0.005 req/s for the outputs."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest
import torch

from core.config import settings
from ml import forecast_night3 as f3

START = 1795117182                     # Day 7 TRACE_START (not a multiple of the day length: alignment matters)


def recorded(n=f3.DAY + f3.N_OUT + 200, seed=0):
    rng = np.random.default_rng(seed)
    i = np.arange(n)
    rr = 120 + 60 * np.sin(i / f3.DAY * 2 * np.pi) + rng.normal(0, 5, n)
    return pd.DataFrame({"timestamp": START + 15 * i, "request_rate": rr, "cpu_cores": rr / 90 + rng.normal(0, .02, n),
                         "p95_latency": 0.12 + rng.normal(0, .005, n), "node_cpu_busy": 0.3 + rr / 400})


def offline_frame(df):
    d = df.copy()
    d["p95_latency"] = d["p95_latency"].clip(upper=2.0)
    pos = (np.arange(len(d)) % f3.DAY) / f3.DAY
    d["sin"], d["cos"] = np.sin(2 * np.pi * pos), np.cos(2 * np.pi * pos)
    return d


def tiny_model():
    torch.manual_seed(1)
    net = f3.Net(seasonal=True)
    net.eval()
    meta = {"mu": [100.0, 1.0, 0.1, 0.5, 0.0, 0.0], "sd": [50.0, 0.5, 0.05, 0.2, 0.7, 0.7], "rs": 30.0, "seasonal": True}
    return net, meta


@pytest.mark.parametrize("model", ["lstm_night3", "seasonal_naive"])
def test_live_inputs_equal_offline_inputs(model, monkeypatch):
    monkeypatch.setattr(settings, "forecast_day_origin_epoch", float(START))
    monkeypatch.setattr(settings, "forecast_day_seconds", f3.DAY * 15)
    df = recorded()
    off = offline_frame(df)
    net, meta = tiny_model()
    ts = np.arange(f3.DAY + f3.N_OUT, len(df) - f3.N_OUT, 23)
    x_off, _, s_off = f3.windows(off, ts)
    p_off = s_off if model == "seasonal_naive" else f3.predict(net, meta, x_off, s_off)
    cap = []
    real = f3.predict
    monkeypatch.setattr(f3, "predict", lambda n, m, x, s: cap.append((x.copy(), s.copy())) or real(n, m, x, s))
    for k, t in enumerate(ts):
        end = datetime.fromtimestamp(float(df["timestamp"][t]), timezone.utc)

        def fetch(e, steps):                                  # what Prometheus returns for [end - steps*15, end]
            rows = df[(df["timestamp"] <= e.timestamp()) & (df["timestamp"] > e.timestamp() - 15 * steps)]
            return rows.reset_index(drop=True)
        cap.clear()
        r = f3.predict_live(end, fetch=fetch, model=model, loader=tiny_model)
        assert r["usable"]
        assert np.allclose(r["rps"], p_off[k], atol=0.01)
        if model == "lstm_night3":
            x_live, s_live = cap[0]                           # first call = the forecast (second = trust backtest)
            assert np.allclose(x_live[0], x_off[k], atol=1e-5), "model inputs differ (alignment / window / features)"
            assert np.allclose(s_live[0], s_off[k], atol=1e-5), "seasonal input differs"


def test_time_of_day_follows_the_origin(monkeypatch):
    """Shifting forecast_day_origin_epoch by a quarter day shifts sin/cos accordingly (a wrong origin = wrong
    time of day, the failure mode this test guards against)."""
    df = recorded()
    end = datetime.fromtimestamp(float(df["timestamp"].iloc[-1]), timezone.utc)
    cap = []
    real = f3.predict
    monkeypatch.setattr(f3, "predict", lambda n, m, x, s: cap.append(x.copy()) or real(n, m, x, s))
    monkeypatch.setattr(settings, "forecast_day_seconds", f3.DAY * 15)
    for origin in (START, START + f3.DAY * 15 // 4):
        monkeypatch.setattr(settings, "forecast_day_origin_epoch", float(origin))
        cap.clear()
        f3.predict_live(end, fetch=lambda e, steps: df.tail(steps).reset_index(drop=True), model="lstm_night3",
                        loader=tiny_model)
        pos = ((df["timestamp"].iloc[-1] - origin) % (f3.DAY * 15)) / (f3.DAY * 15)
        assert cap[0][0, -1, 4] == pytest.approx(np.sin(2 * np.pi * pos), abs=1e-5)
        assert cap[0][0, -1, 5] == pytest.approx(np.cos(2 * np.pi * pos), abs=1e-5)
