"""Trading calendar and schedule helpers."""

from __future__ import annotations

from datetime import date, datetime
from functools import lru_cache

import exchange_calendars as xcals
import pandas as pd

from .config import ScheduleConfig
from .errors import fail


@lru_cache(maxsize=1)
def _calendar():
    return xcals.get_calendar("XSHG")


def as_timestamp(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_localize(None)
    return stamp.normalize()


def is_session(value: str | date | datetime | pd.Timestamp) -> bool:
    stamp = as_timestamp(value)
    cal = _calendar()
    if stamp < cal.first_session or stamp > cal.last_session:
        fail("CALENDAR_OUT_OF_RANGE", f"{stamp.date()} outside XSHG calendar")
    return bool(cal.is_session(stamp))


def require_session(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = as_timestamp(value)
    if not is_session(stamp):
        fail("NOT_SESSION", f"{stamp.date()} is not an XSHG trading session")
    return stamp


def next_session(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = require_session(value)
    if stamp == _calendar().last_session:
        fail("CALENDAR_OUT_OF_RANGE", f"update exchange-calendars for sessions after {stamp.date()}")
    return as_timestamp(_calendar().next_session(stamp))


def sessions_between(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    return _calendar().sessions_in_range(start, end)


def sessions_since(day: str, as_of: pd.Timestamp) -> int:
    """Count exchange sessions after a quote date through the valuation date."""
    start = as_timestamp(day) + pd.Timedelta(days=1)
    cal = _calendar()
    if as_of < cal.first_session or as_of > cal.last_session:
        fail("CALENDAR_OUT_OF_RANGE", f"{as_of.date()} outside XSHG calendar")
    return len(sessions_between(max(start, cal.first_session), as_of)) if start <= as_of else 0


def _period_sessions(stamp: pd.Timestamp, unit: str) -> pd.DatetimeIndex:
    cal = _calendar()
    if unit == "month":
        start = stamp.replace(day=1)
        end = start + pd.offsets.MonthEnd(0)
    elif unit == "quarter":
        start = stamp.to_period("Q").start_time.normalize()
        end = stamp.to_period("Q").end_time.normalize()
    elif unit == "year":
        start = stamp.replace(month=1, day=1)
        end = stamp.replace(month=12, day=31)
    else:
        fail("NOT_IMPLEMENTED", f"schedule.unit={unit} is not implemented")
    return cal.sessions_in_range(start, end)


def anchor_session(stamp: pd.Timestamp, unit: str, anchor: str) -> pd.Timestamp:
    sessions = _period_sessions(stamp, unit)
    if len(sessions) == 0:
        fail("CALENDAR_OUT_OF_RANGE", f"no sessions in period for {stamp.date()}")
    if anchor == "first":
        return as_timestamp(sessions[0])
    if anchor == "last":
        return as_timestamp(sessions[-1])
    if anchor == "mid":
        middle = sessions[sessions.day <= 15]
        if len(middle) == 0:
            fail("CONFIG_INVALID", "no session on or before the 15th")
        return as_timestamp(middle[-1])
    fail("NOT_IMPLEMENTED", f"schedule.anchor={anchor} is not implemented")


def latest_signal_date(schedule: ScheduleConfig, as_of) -> pd.Timestamp:
    stamp = as_timestamp(as_of)
    if schedule.custom_dates:
        past = [as_timestamp(d) for d in schedule.custom_dates if as_timestamp(d) <= stamp]
        if not past:
            fail("NOT_SIGNAL_DATE", "no signal on or before valuation date")
        return max(past)
    current = anchor_session(stamp, schedule.unit, schedule.anchor)
    if current <= stamp:
        return current
    freq = {"month": "M", "quarter": "Q", "year": "Y"}[schedule.unit]
    return anchor_session(stamp.to_period(freq).start_time - pd.Timedelta(days=1),
                          schedule.unit, schedule.anchor)


def signal_date(schedule: ScheduleConfig, as_of: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = require_session(as_of)
    if schedule.custom_dates:
        allowed = {as_timestamp(item) for item in schedule.custom_dates}
        if stamp not in allowed:
            fail("NOT_SIGNAL_DATE", f"{stamp.date()} is not a configured custom signal date")
        return stamp
    if schedule.every != 1:
        fail("NOT_IMPLEMENTED", "schedule.every != 1 is not implemented in this skeleton")
    expected = anchor_session(stamp, schedule.unit, schedule.anchor)
    if stamp != expected:
        fail(
            "NOT_SIGNAL_DATE",
            f"{stamp.date()} is not the configured signal date ({expected.date()}); "
            f"rerun with --as-of {expected.date()}",
        )
    return stamp


def effective_date(schedule: ScheduleConfig, signal: pd.Timestamp) -> pd.Timestamp:
    if schedule.execute == "close":
        return signal
    return next_session(signal)
