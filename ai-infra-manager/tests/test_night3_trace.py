"""The Night 3 replay schedule (experiments/traces/night3_trace.json): real data, whole compressed
days, a flash sale at the same position every day, offered load within the planned limits."""
import json
from pathlib import Path

import numpy as np
import pytest

TRACE = Path(__file__).parents[1] / "experiments" / "traces" / "night3_trace.json"
RAW = Path(__file__).parents[1] / "experiments" / "traces" / "wikimedia_de_hourly_2026-11-02_2026-11-15.json"


@pytest.fixture(scope="module")
def tr():
    return json.loads(TRACE.read_text())


def test_source_and_licence_recorded(tr):
    assert "wikimedia.org/api/rest_v1/metrics/pageviews" in tr["source_url"] and tr["licence"].startswith("CC0")
    items = json.loads(RAW.read_text())["items"]
    assert len(items) == 14 * 24 and items[0]["timestamp"] == "2026110200"


def test_whole_days_of_different_real_dates(tr):
    per_day = tr["day_minutes"] * 60 // tr["step_s"]
    assert len(tr["target_rps"]) == len(tr["days"]) * per_day == 12 * 240
    assert len(set(tr["days"])) == 12                      # 12 different real days, none repeated


def test_flash_sale_same_position_every_day(tr):
    per_day = tr["day_minutes"] * 60 // tr["step_s"]
    flash = np.array(tr["flash_rps"]).reshape(len(tr["days"]), per_day) > 0
    assert (flash == flash[0]).all() and 5 <= flash[0].sum() <= 12        # ~2.5 min = 10 steps


def test_offered_load_limits(tr):
    rps = np.array(tr["target_rps"])
    assert 250 <= rps.max() <= 310            # "daily peak around 300", never far above
    assert rps.min() >= tr["min_rps"]
    base = np.array(tr["base_rps"]).reshape(12, 240)
    assert (base.argmax(1) > 180).all()       # every real day peaks in the evening (after 18:00 trace time)


def test_splits_by_whole_days(tr):
    days = tr["days"]
    train, val, test = days[:8], days[8:10], days[10:]
    assert len(train) / len(days) == pytest.approx(0.67, abs=0.01) and not set(train) & set(test)
