"""The replay schedules (experiments/traces/night3_trace.json, night4_trace.json): real data,
whole compressed days, a flash sale at the same position every day, offered load within the
planned limits, and the day allocation (Night 3 / Night 4 / reserved for the final experiments) kept apart."""
import json
from pathlib import Path

import numpy as np
import pytest

TRACES = Path(__file__).parents[1] / "experiments" / "traces"
RAW3 = TRACES / "wikimedia_de_hourly_2026-11-02_2026-11-15.json"
RAW4 = TRACES / "wikimedia_de_hourly_2026-10-12T23_2026-10-24T22.json"
# Reserved for the FINAL experiments (Day 8): never used for training, tuning or pilots.
# 2026-11-14..17 (reserved on Day 3) and 2026-11-18..21 (reserved on Day 7).
DAY8_RESERVED = {f"2026-11-{d}" for d in range(14, 22)}
FINAL_PREFIXES = ("day8", "final")        # only trace files named like this may replay reserved days


def load(name):
    return json.loads((TRACES / f"{name}_trace.json").read_text())


@pytest.fixture(scope="module", params=["night3", "night4"])
def tr(request):
    return load(request.param)


def test_source_and_licence_recorded(tr):
    assert "wikimedia.org/api/rest_v1/metrics/pageviews" in tr["source_url"] and tr["licence"].startswith("CC0")


def test_raw_files_complete():
    assert len(json.loads(RAW3.read_text())["items"]) == 14 * 24
    items4 = json.loads(RAW4.read_text())["items"]
    assert len(items4) == 12 * 24 and items4[0]["timestamp"] == "2026101223"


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


def test_same_rules_and_day_frame_in_both_nights():
    a, b = load("night3"), load("night4")
    assert a["flash"] == b["flash"] and a["day_minutes"] == b["day_minutes"] and a["step_s"] == b["step_s"]
    pa = np.array(a["base_rps"]).reshape(12, 240).argmax(1)
    pb = np.array(b["base_rps"]).reshape(12, 240).argmax(1)
    assert abs(np.median(pa) - np.median(pb)) <= 5           # daily peak at the same compressed time (DST-aligned)


def test_day_allocation_is_disjoint():
    n3, n4 = set(load("night3")["days"]), set(load("night4")["days"])
    assert not n3 & n4 and not (n3 | n4) & DAY8_RESERVED      # Night 4 unseen; Day 8 days untouched


def test_reserved_days_are_the_eight_final_days():
    assert sorted(DAY8_RESERVED) == [f"2026-11-{d}" for d in range(14, 22)]


def test_no_non_final_trace_uses_reserved_days():
    """Every replay schedule (training, tuning, pilots, live tests) except the final experiments' own."""
    files = [f for f in TRACES.glob("*_trace.json") if not f.name.startswith(FINAL_PREFIXES)]
    assert {f.name for f in files} >= {"night3_trace.json", "night4_trace.json"}
    for f in files:
        used = set(json.loads(f.read_text())["days"]) & DAY8_RESERVED
        assert not used, f"{f.name} replays reserved final-experiment days {sorted(used)}"


def test_night3_splits_by_whole_days():
    days = load("night3")["days"]
    train, val, test = days[:8], days[8:10], days[10:]
    assert len(train) / len(days) == pytest.approx(0.67, abs=0.01) and not set(train) & set(test)
