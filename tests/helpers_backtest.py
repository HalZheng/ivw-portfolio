"""Shared fixtures for backtest tests."""

from __future__ import annotations

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from ivw.backtest import BacktestConfig
from ivw.config import ExecutionConfig, FeesConfig, ScheduleConfig, StrategyConfig


def sessions(start: str, end: str) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(xcals.get_calendar("XSHG").sessions_in_range(start, end))


def price_panel(
    start: str = "2025-12-01",
    end: str = "2026-04-30",
    seed: int = 7,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Two assets: A low vol, B high vol. Open differs from the same-day close."""
    index = sessions(start, end)
    rng = np.random.default_rng(seed)
    close = pd.DataFrame(index=index)
    close["A"] = 10.0 * np.cumprod(1.0 + rng.normal(0.0002, 0.0008, len(index)))
    close["B"] = 10.0 * np.cumprod(1.0 + rng.normal(0.0, 0.012, len(index)))
    close = close.round(3)
    open_ = close.shift(1).fillna(close.iloc[0]).copy()
    open_["A"] = (open_["A"] * 1.001).round(3)
    open_["B"] = (open_["B"] * 0.999).round(3)
    return close, open_


def empty_actions() -> pd.DataFrame:
    return pd.DataFrame(columns=["symbol", "ex_date", "record_date", "pay_date", "type", "cash_per_share", "ratio", "source"])


def make_config(
    *,
    start: str = "2026-01-05",
    end: str = "2026-04-30",
    lookback: int = 20,
    max_weight: float = 0.60,
    target_cash: float = 0.10,
    min_cash: float = 0.10,
    buffer: float = 0.002,
    lot: int = 100,
    min_trade: float = 0.005,
    fees_bps: float = 5.0,
    fees_min: float = 5.0,
    initial_cash: float = 1_000_000.0,
    slippage_bps: float = 0.0,
    benchmark: str | None = None,
    execute: str = "next_open",
    max_order_pct: float | None = None,
) -> BacktestConfig:
    return BacktestConfig(
        universe=("A", "B"),
        strategy=StrategyConfig(
            type="inverse_vol",
            lookback=lookback,
            max_weight=max_weight,
            cap_basis="invested",
            target_cash_weight=target_cash,
            min_cash_ratio=min_cash,
            execution_buffer=buffer,
        ),
        schedule=ScheduleConfig(every=1, unit="month", anchor="last", execute=execute, custom_dates=()),
        execution=ExecutionConfig(
            lot=lot,
            min_trade=min_trade,
            max_order_pct=max_order_pct,
        ),
        fees=FeesConfig(bps=fees_bps, minimum=fees_min),
        start=pd.Timestamp(start),
        end=pd.Timestamp(end),
        end_latest=False,
        initial_cash=initial_cash,
        benchmark=benchmark,
        risk_free=0.0,
        slippage_bps=slippage_bps,
        source="fixture",
        panel="",
        open_panel="",
        actions="",
        snapshot_dir="",
        db="",
        missing_sessions="fail",
        out="",
        config_hash="test",
    )
