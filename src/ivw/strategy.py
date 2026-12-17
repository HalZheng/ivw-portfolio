"""Inverse volatility target weights.

This module is the strategy layer: it never reads holdings, cash or fees.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .calendar import anchor_session, effective_date, signal_date
from .config import BOND_STRATEGIES, StrategyConfig, StrategySpec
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
    seed = pd.Timestamp("2020-12-31")
    if strategy.type == "bond_fusion" and day < seed:
        seed = pd.Timestamp("2014-12-31")
    while True:
        limits.append(_risk_limit(window, strategy))
        if not step:
            return limits[0]
        # Replay from the research seed or propagate both extremes until they agree.
        low, high = (.3, .3) if day <= seed else (.1, .5)
        for limit in reversed(limits):
            low = max(low - step, min(limit, low + step))
            high = max(high - step, min(limit, high + step))
        if high - low < 1e-10:
            return round(low, 12)
        day = anchor_session(day.replace(day=1) - pd.Timedelta(days=1), "month", "last")
        if day not in data.total_return.index:
            fail("INSUFFICIENT_HISTORY", f"need previous month-end {day.date()} for bond_step")
        window, _ = return_window(data, assets, day, strategy.lookback)


def _fusion_weights(
    data: MarketData, assets, day, strategy: StrategyConfig, window: pd.DataFrame, adaptive_bond: float,
) -> dict[str, float]:
    history = data.total_return.loc[:day, list(assets)]
    ewma = history.pct_change(fill_method=None).ewm(halflife=40).std().iloc[-1]
    daily_vol = window.std()
    cash = strategy.target_cash_weight
    bond = strategy.bond

    anchor_score = (history.iloc[-1] / history.iloc[-121] - 1) / (daily_vol * np.sqrt(120))
    anchor_vol = ewma * (1 + .2 * np.tanh(anchor_score))
    anchor_vol[bond] *= 4
    anchor_bond = weights_from_vol(anchor_vol, strategy.max_weight, cash)[bond]
    bond_weight = .75 * anchor_bond + .25 * adaptive_bond

    non_bonds = history.columns.drop(bond)
    relative_score = (
        (history[non_bonds].iloc[-1] / history[non_bonds].iloc[-61] - 1)
        / (daily_vol[non_bonds] * np.sqrt(60))
    )
    relative_tilt = 1 + .2 * np.tanh(relative_score - relative_score.median())
    ewma[non_bonds] = (ewma[non_bonds] * relative_tilt) ** 1.5
    return _allocation(ewma, bond, bond_weight / (1 - cash), cash)


def portfolio_targets(data: MarketData, assets, day, strategy: StrategyConfig):
    if strategy.type == "bond_fusion" and data.total_return.index.searchsorted(day, side="right") < 121:
        fail("INSUFFICIENT_HISTORY", "bond_fusion needs 121 closes for its 120-day anchor")
    window, annualized = return_window(data, assets, day, strategy.lookback)
    weights = weights_from_vol(annualized, strategy.max_weight, strategy.target_cash_weight)
    if strategy.type in BOND_STRATEGIES:
        limit = _limited_cap(data, assets, day, strategy, window)
        if weights[strategy.bond] > limit * (1 - strategy.target_cash_weight):
            weights = _allocation(annualized, strategy.bond, limit, strategy.target_cash_weight)
        if strategy.type == "bond_fusion":
            weights = _fusion_weights(data, assets, day, strategy, window, weights[strategy.bond])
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
