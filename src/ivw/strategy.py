"""Inverse volatility target weights.

This module is the strategy layer: it never reads holdings, cash or fees.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .calendar import anchor_session, effective_date, signal_date
from .config import StrategyConfig, StrategySpec
from .data import MarketData, prepare_market_data, return_window
from .errors import fail


@dataclass(frozen=True)
class TargetResult:
    signal_date: pd.Timestamp
    effective_date: pd.Timestamp
    weights: dict[str, float]
    volatility_annualized: dict[str, float]
    prices: dict[str, float]


def cap_row(raw: pd.Series, max_weight: float) -> pd.Series:
    active = list(raw.index)
    output = pd.Series(0.0, index=raw.index, dtype=float)
    remaining = 1.0
    while active:
        block = raw[active].astype(float)
        denominator = float(block.sum())
        if denominator <= 0:
            fail("WEIGHT_SUM_INVALID", "raw weights sum to zero")
        normalized = block / denominator * remaining
        over = normalized[normalized > max_weight + 1e-12]
        if over.empty:
            output[active] = normalized
            break
        for symbol in over.index:
            output[symbol] = max_weight
            remaining -= max_weight
            active.remove(symbol)
    return output


def weights_from_vol(volatility: pd.Series, max_weight: float, cash: float) -> dict[str, float]:
    if (volatility <= 0).any():
        fail("VOL_TOO_LOW", "volatility must be positive")
    inverse = 1.0 / volatility
    raw = inverse / inverse.sum()
    capped = cap_row(raw, max_weight)
    risky = capped * (1.0 - cash)
    total = float(risky.sum()) + cash
    if abs(total - 1.0) > 1e-4:
        fail("WEIGHT_SUM_INVALID", f"target weights sum to {total:.6f}")
    result = {str(symbol): float(value) for symbol, value in risky.items()}
    result["CASH"] = float(cash)
    return result


def _allocation(vol: pd.Series, bond: str, fraction: float, cash: float) -> dict[str, float]:
    other = cap_row(1 / vol.drop(bond), .5 / (1 - fraction))
    invested = 1 - cash
    return {bond: invested * fraction, **(other * (invested * (1 - fraction))).to_dict(), "CASH": cash}


def _risk_limit(window: pd.DataFrame, strategy: StrategyConfig) -> float:
    covariance = window.cov().to_numpy() * 252
    vol = window.std()
    for pct in range(10, 51, 5):
        weights = _allocation(vol, strategy.bond, pct / 100, strategy.target_cash_weight)
        vector = pd.Series(weights).loc[window.columns].to_numpy()
        if vector @ covariance @ vector <= strategy.target_vol**2:
            return pct / 100
    return .5


def _limited_cap(data: MarketData, assets, day, strategy, window) -> float:
    """Replay only as far as needed for an unambiguous monthly cap."""
    limits = []
    step = strategy.bond_step
    while True:
        limits.append(_risk_limit(window, strategy))
        if not step:
            return limits[0]
        # The research series starts in Dec 2020. For shorter snapshots,
        # propagate both extremes rather than guessing the missing state.
        low, high = (.3, .3) if day <= pd.Timestamp("2020-12-31") else (.1, .5)
        for limit in reversed(limits):
            low = max(low - step, min(limit, low + step))
            high = max(high - step, min(limit, high + step))
        if high - low < 1e-10:
            return round(low, 12)
        day = anchor_session(day.replace(day=1) - pd.Timedelta(days=1), "month", "last")
        if day not in data.total_return.index:
            fail("INSUFFICIENT_HISTORY", f"need previous month-end {day.date()} for bond_step")
        window, _ = return_window(data, assets, day, strategy.lookback)


def portfolio_targets(data: MarketData, assets, day, strategy: StrategyConfig):
    window, annualized = return_window(data, assets, day, strategy.lookback)
    weights = weights_from_vol(annualized, strategy.max_weight, strategy.target_cash_weight)
    if strategy.type == "target_vol":
        limit = _limited_cap(data, assets, day, strategy, window)
        if weights[strategy.bond] > limit * (1 - strategy.target_cash_weight):
            weights = _allocation(annualized, strategy.bond, limit, strategy.target_cash_weight)
    return weights, annualized


def compute_targets(
    spec: StrategySpec,
    panel: pd.DataFrame,
    actions: pd.DataFrame,
    as_of: pd.Timestamp,
) -> TargetResult:
    signal = signal_date(spec.schedule, as_of)
    data = prepare_market_data(panel, actions, spec.universe, signal)
    weights, annualized = portfolio_targets(data, spec.universe, signal, spec.strategy)
    return TargetResult(
        signal_date=signal,
        effective_date=effective_date(spec.schedule, signal),
        weights=weights,
        volatility_annualized={str(k): float(v) for k, v in annualized.items()},
        prices={str(symbol): float(panel.loc[signal, symbol]) for symbol in spec.universe},
    )
