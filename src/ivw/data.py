"""Market data loading, total return, and quality checks."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from .errors import fail

ACTION_COLUMNS = [
    "symbol",
    "ex_date",
    "record_date",
    "pay_date",
    "type",
    "cash_per_share",
    "ratio",
    "source",
]


@dataclass(frozen=True)
class MarketData:
    panel: pd.DataFrame
    actions: pd.DataFrame
    total_return: pd.DataFrame


def load_panel(path: str | Path) -> pd.DataFrame:
    file = Path(path)
    if not file.exists():
        fail("DATA_MISSING", f"panel not found: {file}")
    panel = pd.read_csv(file, index_col="date", parse_dates=True)
    panel.index = pd.DatetimeIndex(panel.index).normalize()
    if panel.empty:
        fail("DATA_MISSING", "panel is empty")
    if not panel.index.is_monotonic_increasing or not panel.index.is_unique:
        fail("DATA_INVALID", "panel dates must be sorted and unique")
    return panel.sort_index()


def load_actions(path: str | Path) -> pd.DataFrame:
    file = Path(path)
    if not file.exists():
        return pd.DataFrame(columns=ACTION_COLUMNS)
    actions = pd.read_csv(file)
    if actions.empty:
        return pd.DataFrame(columns=ACTION_COLUMNS)
    for column in ACTION_COLUMNS:
        if column not in actions.columns:
            actions[column] = None
    actions["ex_date"] = pd.to_datetime(actions["ex_date"]).dt.normalize()
    return actions


def _map_action_sessions(events: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Move each ex-date to the first session on or after it.

    An ETF can be suspended on its ex-date (for example a split day). Ignoring
    that case would drop the adjustment and create a fake price jump.
    """
    if events.empty:
        return events.assign(session=pd.Series(dtype="datetime64[ns]"))
    mapped = events.copy()
    mapped["ex_date"] = pd.to_datetime(mapped["ex_date"]).dt.normalize()
    positions = index.searchsorted(mapped["ex_date"])
    mapped["session"] = [
        index[position] if position < len(index) else pd.NaT for position in positions
    ]
    # Actions before the panel start cannot be applied meaningfully.
    mapped = mapped[mapped["ex_date"] >= index[0]]
    return mapped.dropna(subset=["session"])


def build_total_return(panel: pd.DataFrame, actions: pd.DataFrame) -> pd.DataFrame:
    """Rebuild total-return indices from raw closes and corporate actions.

    Vectorised: each day's factor is
    ``(close_t * split_ratio_t + cash_dividend_t) / close_{t-1}``, and the
    index is the cumulative product from the first close.  Equivalent to the
    day-by-day loop but avoids rebuilding a Python list on every signal date.
    """
    output = pd.DataFrame(index=panel.index)
    for symbol in panel.columns:
        close = panel[symbol].astype(float)
        if close.isna().any() or (close <= 0).any():
            fail("DATA_INVALID", f"{symbol} has missing or non-positive close")
        if close.empty:
            output[symbol] = close
            continue
        events = _map_action_sessions(
            actions[actions["symbol"].astype(str) == str(symbol)], panel.index
        )
        if events.empty:
            output[symbol] = close
            continue
        div_by_date = (
            events[events["type"].astype(str) == "cash_dividend"]
            .groupby("session")["cash_per_share"]
            .sum()
            .to_dict()
        )
        ratio_by_date = (
            events[events["type"].astype(str) == "split"]
            .groupby("session")["ratio"]
            .prod()
            .to_dict()
        )
        ratio = pd.Series(1.0, index=close.index)
        for day, value in ratio_by_date.items():
            ratio.loc[day] = ratio.loc[day] * float(value)
        dividend = pd.Series(0.0, index=close.index)
        for day, value in div_by_date.items():
            dividend.loc[day] = dividend.loc[day] + float(value)
        factor = (close * ratio + dividend) / close.shift(1)
        factor.iloc[0] = 1.0
        output[symbol] = float(close.iloc[0]) * factor.cumprod()
    return output


UNCOVERED_JUMP_THRESHOLD = 0.30


def uncovered_price_jumps(
    panel: pd.DataFrame,
    actions: pd.DataFrame | None,
    symbols: list[str] | tuple[str, ...] | None = None,
    *,
    threshold: float = UNCOVERED_JUMP_THRESHOLD,
) -> list[dict[str, Any]]:
    """Find extreme raw-price jumps with no corporate action mapped to that session.

    A split or share conversion drops the unadjusted close by roughly 1/ratio
    in a single day. If the event is missing from the seed, the backtest books
    that mechanical drop as a real crash. Scan the whole history, not just the
    recent check window, because a stale seed can sit undetected for years.
    """
    if panel.empty:
        return []
    cols = [str(item) for item in (symbols or panel.columns) if str(item) in panel.columns]
    events = (
        _map_action_sessions(
            actions[actions["symbol"].astype(str).isin(cols)], panel.index
        )
        if actions is not None and not actions.empty
        else pd.DataFrame(columns=[*ACTION_COLUMNS, "session"])
    )
    covered = {
        symbol: set(events.loc[events["symbol"].astype(str) == symbol, "session"])
        for symbol in cols
    }
    jumps: list[dict[str, Any]] = []
    for symbol in cols:
        returns = panel[symbol].pct_change(fill_method=None)
        extreme = returns[returns.abs() >= threshold]
        for day, value in extreme.items():
            if day not in covered.get(symbol, set()):
                jumps.append({"symbol": symbol, "date": day, "return": float(value)})
    return jumps


def prepare_market_data(
    panel: pd.DataFrame,
    actions: pd.DataFrame,
    assets: list[str] | tuple[str, ...],
    as_of: pd.Timestamp,
) -> MarketData:
    for symbol in assets:
        if symbol not in panel.columns:
            fail("DATA_MISSING", f"panel missing {symbol}")
    if as_of not in panel.index:
        coverage = (
            f"; data covers {panel.index.min().date()} to {panel.index.max().date()}"
            if len(panel.index)
            else ""
        )
        fail("DATA_MISSING_SIGNAL", f"panel has no bar on {as_of.date()}{coverage}")
    if panel.loc[as_of, list(assets)].isna().any():
        fail("DATA_MISSING_SIGNAL", "signal-day close is missing")
    total_return = build_total_return(panel[list(assets)], actions)
    return MarketData(panel=panel, actions=actions, total_return=total_return)


def return_window(
    data: MarketData,
    assets: list[str] | tuple[str, ...],
    as_of: pd.Timestamp,
    lookback: int,
) -> tuple[pd.DataFrame, pd.Series]:
    returns = data.total_return[list(assets)].pct_change(fill_method=None)
    window = returns.loc[:as_of].tail(lookback)
    minimum = max(20, lookback // 2)
    if len(window) < lookback:
        fail(
            "INSUFFICIENT_HISTORY",
            f"need {lookback} valid returns through {as_of.date()}, got {len(window)}",
        )
    if window.isna().any().any():
        fail(
            "INSUFFICIENT_HISTORY",
            f"need {lookback} valid returns through {as_of.date()}, got gaps",
        )
    if (window.count() < minimum).any():
        fail("INSUFFICIENT_HISTORY", f"need at least {minimum} valid returns")
    volatility = window.std(ddof=1)
    annualized = volatility * math.sqrt(252.0)
    if (annualized < 0.005).any():
        bad = [symbol for symbol, value in annualized.items() if value < 0.005]
        fail("VOL_TOO_LOW", f"annualized volatility below 0.5%: {', '.join(bad)}")
    return window, annualized


def sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _actions_through(
    actions: pd.DataFrame | None,
    stamp: pd.Timestamp,
    symbols: list[str] | tuple[str, ...],
    start: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """Normalize and filter corporate actions to what a signal through ``stamp`` consumes."""
    if actions is None or actions.empty:
        return pd.DataFrame(columns=ACTION_COLUMNS)
    frame = actions.copy()
    if "type" not in frame.columns and "event_type" in frame.columns:
        frame = frame.rename(columns={"event_type": "type"})
    for column in ACTION_COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    frame = frame[ACTION_COLUMNS].copy()
    frame["symbol"] = frame["symbol"].astype(str)
    frame = frame[frame["symbol"].isin({str(symbol) for symbol in symbols})]
    ex_date = pd.to_datetime(frame["ex_date"], errors="coerce").dt.normalize()
    mask = ex_date.notna() & (ex_date <= stamp)
    if start is not None:
        mask &= ex_date >= start
    frame = frame[mask].copy()
    frame["ex_date"] = ex_date[mask].dt.strftime("%Y-%m-%d")
    for column in ("cash_per_share", "ratio"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    for column in ("record_date", "pay_date", "source"):
        frame[column] = frame[column].fillna("").astype(str)
    frame["type"] = frame["type"].fillna("").astype(str)
    frame = frame.sort_values(
        ["symbol", "ex_date", "type", "cash_per_share", "ratio", "source"],
        na_position="first",
    ).reset_index(drop=True)
    return frame


def market_fingerprint(
    panel: pd.DataFrame,
    actions: pd.DataFrame | None,
    as_of: pd.Timestamp,
    symbols: list[str] | tuple[str, ...],
) -> str:
    """Fingerprint only the market rows and actions consumed through ``as_of``.

    Appending later closes, rolling a snapshot forward or editing actions after
    the signal date must not change a signal-day fingerprint, so the hash is
    computed from ``panel.loc[:as_of, symbols]`` and actions whose ex-date is
    within the panel window and on or before ``as_of``.
    """
    stamp = pd.Timestamp(as_of).normalize()
    columns = [str(symbol) for symbol in symbols if str(symbol) in panel.columns]
    frame = panel.loc[:stamp, columns].sort_index().copy()
    frame.index = pd.DatetimeIndex(frame.index).strftime("%Y-%m-%d")
    text = frame.to_csv(float_format="%.6f")
    start = pd.Timestamp(frame.index[0]) if len(frame) else None
    events = _actions_through(actions, stamp, symbols, start)
    if not events.empty:
        text += "\n" + events.to_csv(index=False, float_format="%.6f")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
