"""Market data loading, total return, and quality checks."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path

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
    output = pd.DataFrame(index=panel.index)
    for symbol in panel.columns:
        close = panel[symbol].astype(float)
        if close.isna().any() or (close <= 0).any():
            fail("DATA_INVALID", f"{symbol} has missing or non-positive close")
        events = _map_action_sessions(
            actions[actions["symbol"].astype(str) == str(symbol)], panel.index
        )
        div_by_date = (
            events[events["type"].astype(str) == "cash_dividend"]
            .groupby("session")["cash_per_share"]
            .sum()
            .to_dict()
            if not events.empty
            else {}
        )
        ratio_by_date = (
            events[events["type"].astype(str) == "split"]
            .groupby("session")["ratio"]
            .prod()
            .to_dict()
            if not events.empty
            else {}
        )
        values = [float(close.iloc[0])]
        for position in range(1, len(close)):
            day = close.index[position]
            previous = close.iloc[position - 1]
            dividend = float(div_by_date.get(day, 0.0))
            ratio = float(ratio_by_date.get(day, 1.0))
            values.append(values[-1] * (float(close.iloc[position]) * ratio + dividend) / float(previous))
        output[symbol] = values
    return output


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
    if len(window) < lookback or window.isna().any().any():
        fail("INSUFFICIENT_HISTORY", f"need {lookback} valid returns, got gaps")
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


def data_hash(path: str | Path) -> str:
    return sha256_file(path)[:16]
