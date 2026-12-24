"""Calendar coverage and year-end extension tests."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from ivw.calendar import (
    anchor_session,
    as_timestamp,
    calendar_status,
    effective_date,
    is_session,
    latest_signal_date,
    next_session,
    require_session,
    sessions_between,
    sessions_since,
    signal_date,
)
from ivw.config import ScheduleConfig
from ivw.errors import InvVolError


def _schedule(**kwargs) -> ScheduleConfig:
    base = dict(every=1, unit="month", anchor="last", execute="next_open", custom_dates=())
    base.update(kwargs)
    return ScheduleConfig(**base)


def test_year_end_next_session_uses_supplemental_holidays():
    # exchange-calendars 4.13.2 ends at 2026-12-31; the next session is 2027-01-04.
    assert next_session("2026-12-31").date() == date(2027, 1, 4)
    assert effective_date(_schedule(), pd.Timestamp("2026-12-31")).date() == date(2027, 1, 4)
    assert effective_date(_schedule(execute="close"), pd.Timestamp("2026-12-31")).date() == date(2026, 12, 31)


@pytest.mark.parametrize(
    "day,expected",
    [
        ("2027-01-01", False),  # 元旦
        ("2027-01-04", True),
        ("2027-02-05", False),  # 春节
        ("2027-02-12", False),
        ("2027-02-15", True),
        ("2027-04-05", False),  # 清明
        ("2027-05-03", False),  # 劳动节
        ("2027-06-09", False),  # 端午
        ("2027-09-15", False),  # 中秋
        ("2027-10-01", False),  # 国庆
        ("2027-10-08", True),
        ("2027-12-31", True),
        ("2028-01-03", True),  # 之后按周末推算
        ("2028-01-08", False),  # 周六
    ],
)
def test_supplemental_holiday_table(day, expected):
    assert is_session(day) is expected


def test_next_session_across_holiday_ranges():
    assert next_session("2027-02-04").date() == date(2027, 2, 15)
    assert next_session("2027-09-30").date() == date(2027, 10, 8)


def test_sessions_between_crosses_package_boundary():
    sessions = sessions_between(as_timestamp("2026-12-30"), as_timestamp("2027-01-05"))
    assert [str(day.date()) for day in sessions] == [
        "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05"
    ]
    assert sessions_since("2026-12-31", as_timestamp("2027-01-05")) == 2
    assert sessions_since("2027-01-05", as_timestamp("2027-01-04")) == 0


def test_period_anchors_in_extended_year():
    assert anchor_session(pd.Timestamp("2027-01-15"), "month", "last").date() == date(2027, 1, 29)
    assert anchor_session(pd.Timestamp("2027-02-10"), "month", "mid").date() == date(2027, 2, 15)
    assert latest_signal_date(_schedule(), "2027-01-30").date() == date(2027, 1, 29)
    assert latest_signal_date(_schedule(unit="quarter"), "2027-03-31").date() == date(2027, 3, 31)
    assert signal_date(_schedule(), "2027-01-29").date() == date(2027, 1, 29)
    assert signal_date(_schedule(custom_dates=("2027-01-04",)), "2027-01-04").date() == date(2027, 1, 4)


def test_invalid_calendar_inputs_still_fail():
    with pytest.raises(InvVolError, match="CALENDAR_OUT_OF_RANGE"):
        is_session("2000-01-01")
    with pytest.raises(InvVolError, match="NOT_SESSION"):
        require_session("2027-01-01")
    with pytest.raises(InvVolError, match="NOT_SIGNAL_DATE"):
        signal_date(_schedule(), "2027-01-15")
    with pytest.raises(InvVolError, match="NOT_SIGNAL_DATE"):
        signal_date(_schedule(custom_dates=("2027-01-04",)), "2027-01-05")
    with pytest.raises(InvVolError, match="NOT_IMPLEMENTED"):
        signal_date(_schedule(every=2), "2027-01-29")
    with pytest.raises(InvVolError, match="NOT_IMPLEMENTED"):
        anchor_session(pd.Timestamp("2027-01-15"), "week", "last")
    with pytest.raises(InvVolError, match="NOT_IMPLEMENTED"):
        anchor_session(pd.Timestamp("2027-01-15"), "month", "random")
    with pytest.raises(InvVolError, match="NOT_SIGNAL_DATE"):
        latest_signal_date(_schedule(custom_dates=("2027-01-04",)), "2027-01-03")


def test_signal_command_runs_on_year_end_session(tmp_path, capsys):
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    import pandas as pd
    from helpers_repo import make_repo

    from ivw.cli import main

    root = make_repo(tmp_path, capital=100_000.0, start="2025-12-01", periods=270, vary=True)
    panel_path = root / "examples" / "fixtures" / "panel.csv"
    panel = pd.read_csv(panel_path)
    if "2026-12-31" not in set(panel["date"]):
        panel.loc[len(panel)] = ["2026-12-31", 10.0, 10.0]
        panel.sort_values("date").to_csv(panel_path, index=False)
    assert main([
        "--root", str(root), "signal", "--preset", "test",
        "--as-of", "2026-12-31", "--source", "fixture",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["signal_date"] == "2026-12-31"
    assert payload["effective_date"] == "2027-01-04"


def test_calendar_status_warns_before_official_holidays_end():
    status = calendar_status(date(2026, 12, 24))
    assert status["supplemental_holidays_through"] == "2027-12-31"
    assert status["warning"] is None
    soon = calendar_status(date(2027, 12, 1))
    assert soon["days_until_official_holidays_end"] == 30
    assert "2027-12-31" in soon["warning"]
    expired = calendar_status(date(2028, 3, 1))
    assert "ended" in expired["warning"]
