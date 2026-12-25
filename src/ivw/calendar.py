"""Trading calendar and schedule helpers.

``exchange-calendars`` ships holiday tables only through the year its wheel was
built for (4.13.2 ends at 2026-12-31).  To avoid a hard failure at year end,
dates after the package's ``last_session`` are derived from a local supplemental
holiday table plus the weekday rule:

* Dates covered by ``SUPPLEMENTAL_CLOSURES`` are market holidays (weekday
  closures within the listed ranges).
* Otherwise Mon-Fri are sessions and Sat/Sun are closed.
* ``SUPPLEMENTAL_HOLIDAYS_THROUGH`` marks the last date for which official SSE
  holiday arrangements are built in; ``calendar_status`` warns before that date
  so next year's official notice can be added.
"""

from __future__ import annotations

from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from .config import ScheduleConfig
from .errors import fail


# 上交所 2027 年部分节假日休市安排（上证函〔2026〕4229号，2026-12-23 发布）。
# 每项为 (休市首日, 休市末日) 闭区间；区间内的工作日即法定休市日，周末本就休市。
# 每年官方安排公布后，把新一年的区间追加到这里并更新下面的覆盖截止日。
SUPPLEMENTAL_CLOSURES: tuple[tuple[str, str], ...] = (
    ("2027-01-01", "2027-01-03"),  # 元旦
    ("2027-02-05", "2027-02-13"),  # 春节
    ("2027-04-03", "2027-04-05"),  # 清明节
    ("2027-05-01", "2027-05-05"),  # 劳动节
    ("2027-06-09", "2027-06-09"),  # 端午节
    ("2027-09-15", "2027-09-15"),  # 中秋节
    ("2027-10-01", "2027-10-07"),  # 国庆节
)
SUPPLEMENTAL_HOLIDAYS_THROUGH = date(2027, 12, 31)
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
MARKET_CLOSE_HOUR = 15


def shanghai_now() -> pd.Timestamp:
    """Current time in Asia/Shanghai, the single timezone used for XSHG sessions."""
    return pd.Timestamp.now(tz=SHANGHAI_TZ)


def shanghai_today() -> date:
    return shanghai_now().date()


@lru_cache(maxsize=1)
def _calendar():
    return xcals.get_calendar("XSHG")


@lru_cache(maxsize=1)
def _supplemental_closed_dates() -> pd.DatetimeIndex:
    parts = [pd.date_range(start, end, freq="D") for start, end in SUPPLEMENTAL_CLOSURES]
    return pd.DatetimeIndex(np.concatenate([p.to_numpy() for p in parts])) if parts else pd.DatetimeIndex([])


@lru_cache(maxsize=1)
def _supplemental_closed_set() -> frozenset[pd.Timestamp]:
    return frozenset(_supplemental_closed_dates())


def _extended_sessions(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    """Weekday sessions after the package calendar, minus supplemental holidays."""
    if end < start:
        return pd.DatetimeIndex([])
    days = pd.date_range(start, end, freq="D")
    days = days[days.weekday < 5]
    return days[~days.isin(_supplemental_closed_dates())]


def as_timestamp(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_localize(None)
    return stamp.normalize()


def is_session(value: str | date | datetime | pd.Timestamp) -> bool:
    stamp = as_timestamp(value)
    cal = _calendar()
    if stamp < cal.first_session:
        fail("CALENDAR_OUT_OF_RANGE", f"{stamp.date()} outside XSHG calendar")
    if stamp <= cal.last_session:
        return bool(cal.is_session(stamp))
    return stamp.weekday() < 5 and stamp not in _supplemental_closed_set()


def require_session(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = as_timestamp(value)
    if not is_session(stamp):
        fail("NOT_SESSION", f"{stamp.date()} is not an XSHG trading session")
    return stamp


def previous_session(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = as_timestamp(value)
    day = stamp - pd.Timedelta(days=1)
    while not is_session(day):
        day -= pd.Timedelta(days=1)
    return day


def require_market_closed(
    value: str | date | datetime | pd.Timestamp,
    *,
    now: pd.Timestamp | None = None,
) -> pd.Timestamp:
    """Reject future dates and today's session before 15:00 Asia/Shanghai."""
    stamp = as_timestamp(value)
    current = pd.Timestamp(now) if now is not None else shanghai_now()
    if current.tzinfo is None:
        current = current.tz_localize(SHANGHAI_TZ)
    today = current.date()
    if stamp.date() > today:
        fail("CONFIG_INVALID", f"date {stamp.date()} is in the future (today {today} Asia/Shanghai)")
    if stamp.date() == today and current.hour < MARKET_CLOSE_HOUR and is_session(stamp):
        fail(
            "NOT_CLOSED",
            f"market has not closed yet on {stamp.date()} (Asia/Shanghai close 15:00); "
            "wait until after 15:00 or use the previous closed session",
        )
    return stamp


def next_session(value: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    stamp = require_session(value)
    cal = _calendar()
    if stamp < cal.last_session:
        return as_timestamp(cal.next_session(stamp))
    day = stamp + pd.Timedelta(days=1)
    while not is_session(day):
        day += pd.Timedelta(days=1)
    return day


def sessions_between(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    start, end = as_timestamp(start), as_timestamp(end)
    if end < start:
        return pd.DatetimeIndex([])
    cal = _calendar()
    parts: list[pd.DatetimeIndex] = []
    if start <= cal.last_session:
        parts.append(
            cal.sessions_in_range(max(start, cal.first_session), min(end, cal.last_session))
        )
    if end > cal.last_session:
        parts.append(_extended_sessions(max(start, cal.last_session + pd.Timedelta(days=1)), end))
    if not parts:
        return pd.DatetimeIndex([])
    return pd.DatetimeIndex(np.concatenate([part.to_numpy() for part in parts]))


def sessions_since(day: str, as_of: pd.Timestamp) -> int:
    """Count exchange sessions after a quote date through the valuation date."""
    start = as_timestamp(day) + pd.Timedelta(days=1)
    cal = _calendar()
    if as_of < cal.first_session:
        fail("CALENDAR_OUT_OF_RANGE", f"{as_of.date()} outside XSHG calendar")
    return len(sessions_between(max(start, cal.first_session), as_of)) if start <= as_of else 0


def _period_sessions(stamp: pd.Timestamp, unit: str) -> pd.DatetimeIndex:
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
    return sessions_between(start, end)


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


def calendar_status(as_of: date | None = None, warn_days: int = 60) -> dict:
    """Report calendar coverage and warn before official holiday data runs out."""
    cal = _calendar()
    today = as_timestamp(as_of or shanghai_today())
    through = as_timestamp(SUPPLEMENTAL_HOLIDAYS_THROUGH)
    days_left = (through - today).days
    warning = None
    if days_left <= warn_days:
        if days_left < 0:
            warning = (
                f"XSHG official holiday table ended {through.date()}; "
                "dates after that assume Mon-Fri sessions only, add the new SSE notice to calendar.py"
            )
        else:
            warning = (
                f"XSHG official holiday table ends {through.date()} ({days_left} days left); "
                "dates after that assume Mon-Fri sessions only, add the new SSE notice to calendar.py"
            )
    return {
        "package_last_session": cal.last_session.date().isoformat(),
        "supplemental_holidays_through": through.date().isoformat(),
        "days_until_official_holidays_end": days_left,
        "warning": warning,
    }
