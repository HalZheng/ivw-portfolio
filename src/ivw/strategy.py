"""Inverse volatility target weights.

This module is the strategy layer: it never reads holdings, cash or fees.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .calendar import effective_date, signal_date
from .config import StrategySpec
from .data import prepare_market_data, return_window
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


def compute_targets(
    spec: StrategySpec,
    panel: pd.DataFrame,
    actions: pd.DataFrame,
    as_of: pd.Timestamp,
) -> TargetResult:
    signal = signal_date(spec.schedule, as_of)
    data = prepare_market_data(panel, actions, spec.universe, signal)
    _, annualized = return_window(data, spec.universe, signal, spec.strategy.lookback)
    weights = weights_from_vol(
        annualized,
        spec.strategy.max_weight,
        spec.strategy.target_cash_weight,
    )
    return TargetResult(
        signal_date=signal,
        effective_date=effective_date(spec.schedule, signal),
        weights=weights,
        volatility_annualized={str(k): float(v) for k, v in annualized.items()},
        prices={str(symbol): float(panel.loc[signal, symbol]) for symbol in spec.universe},
    )
