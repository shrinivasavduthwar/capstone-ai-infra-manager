"""pilot_report.agent_actions: db_actions.csv timestamps ('YYYY-MM-DD HH:MM:SS+00', space) against window bounds
from planb_samples.csv ('YYYY-MM-DDTHH:MM:SS+00:00', T). As strings ' ' < 'T', which put pilot1's method-c actions
under b (docs/pilot_diagnosis.md section 5)."""
import pandas as pd

from experiments.pilot_report import agent_actions


def _rows():
    return pd.DataFrame([
        # pilot1-like rows: the same day as the window bounds, space-separated, Postgres "+00" offset
        {"ts": "2026-11-23 01:07:12+00", "action": "scale_pods", "requested_by": "agent", "status": "success"},
        {"ts": "2026-11-23 01:20:00.5+00", "action": "scale_nodes", "requested_by": "agent", "status": "success"},
        {"ts": "2026-11-23 01:30:00+00", "action": "scale_pods", "requested_by": "experiment", "status": "success"},
        {"ts": "2026-11-23 02:07:04+00", "action": "scale_nodes", "requested_by": "agent", "status": "failed"},
    ])


def test_space_timestamps_fall_inside_T_window():
    got = agent_actions(_rows(), "2026-11-23T01:00:00.000238+00:00", "2026-11-23T02:00:00+00:00")
    assert got == {"scale_nodes success": 1, "scale_pods success": 1}


def test_space_timestamps_not_counted_in_earlier_T_window():
    # String comparison put '2026-11-23 01:07:12' inside [..T00:00, ..T00:59] because ' ' < 'T'.
    assert agent_actions(_rows(), "2026-11-23T00:00:00+00:00", "2026-11-23T00:59:59+00:00") == {}


def test_bounds_are_inclusive_and_empty_frame():
    assert agent_actions(_rows(), "2026-11-23T02:07:04+00:00", "2026-11-23T02:07:04+00:00") == {"scale_nodes failed": 1}
    assert agent_actions(_rows().iloc[0:0], "2026-11-23T00:00:00+00:00", "2026-11-23T03:00:00+00:00") == {}
