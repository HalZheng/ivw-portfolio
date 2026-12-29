"""Inverse volatility target weights.

This module is the strategy layer: it never reads holdings, cash or fees.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .calendar import anchor_session, effective_date, signal_date
from .config import (
    BOND_STRATEGIES,
    FUSION_STRATEGIES,
    GOLD_ETF,
    NASDAQ_ETF,
    StrategyConfig,
    StrategySpec,
)
from .macro import erp_percentile_q
from .data import MarketData, prepare_market_data, return_window
from .errors import InvVolError, fail


@dataclass(frozen=True)
class TargetResult:
    signal_date: pd.Timestamp
    effective_date: pd.Timestamp
    weights: dict[str, float]
    volatility_annualized: dict[str, float]
    prices: dict[str, float]
    bond_cap: float | None = None
    bond_cap_replay_start: pd.Timestamp | None = None
    bond_cap_replay_months: int = 0


@dataclass(frozen=True)
class CapReplay:
    cap: float
    start: pd.Timestamp
    months: int
    seed: pd.Timestamp
    seed_value: float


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
    if cash > 0:
        result["CASH"] = float(cash)
    return result


def _allocation(vol: pd.Series, bond: str, fraction: float, cash: float) -> dict[str, float]:
    other = cap_row(1 / vol.drop(bond), .5 / (1 - fraction))
    invested = 1 - cash
    result = {bond: invested * fraction, **(other * (invested * (1 - fraction))).to_dict()}
    if cash > 0:
        result["CASH"] = cash
    return result


def _risk_limit(window: pd.DataFrame, strategy: StrategyConfig) -> float:
    covariance = window.cov().to_numpy() * 252
    vol = window.std()
    for pct in range(10, 51, 5):
        weights = _allocation(vol, strategy.bond, pct / 100, strategy.target_cash_weight)
        vector = pd.Series(weights).loc[window.columns].to_numpy()
        if vector @ covariance @ vector <= strategy.target_vol**2:
            return pct / 100
    return .5


def _seed_dates(strategy: StrategyConfig) -> tuple[pd.Timestamp, ...]:
    dates = [pd.Timestamp(strategy.cap_seed_date)]
    if strategy.cap_legacy_seed_date:
        dates.append(pd.Timestamp(strategy.cap_legacy_seed_date))
    return tuple(dates)


def _cap_seed(strategy: StrategyConfig, day: pd.Timestamp) -> pd.Timestamp:
    seed = pd.Timestamp(strategy.cap_seed_date)
    if strategy.cap_legacy_seed_date:
        legacy = pd.Timestamp(strategy.cap_legacy_seed_date)
        if day < seed:
            seed = legacy
    return seed


def _limited_cap_detail(
    data: MarketData, assets, day, strategy, window,
) -> tuple[float, CapReplay | None]:
    """Replay only as far as needed for an unambiguous monthly cap."""
    limits = []
    step = strategy.bond_step
    start_day = day
    seed = _cap_seed(strategy, day)
    while True:
        limits.append(_risk_limit(window, strategy))
        if not step:
            return limits[0], None
        # Replay from the configured seed or propagate both extremes until they agree.
        low, high = ((strategy.cap_seed_value, strategy.cap_seed_value)
                     if day <= seed else (.1, .5))
        for limit in reversed(limits):
            low = max(low - step, min(limit, low + step))
            high = max(high - step, min(limit, high + step))
        if high - low < 1e-10:
            return round(low, 12), CapReplay(round(low, 12), day, len(limits), seed,
                                             strategy.cap_seed_value)
        previous = anchor_session(day.replace(day=1) - pd.Timedelta(days=1), "month", "last")
        if previous not in data.total_return.index:
            fail(
                "INSUFFICIENT_HISTORY",
                f"bond_step replay needs month-end {previous.date()} "
                f"({len(limits)} months back from {start_day.date()}, seed {seed.date()}); "
                "extend the market history or set strategy.cap_seed_date closer to the data",
            )
        day = previous
        try:
            window, _ = return_window(data, assets, day, strategy.lookback)
        except InvVolError as exc:
            fail(
                exc.code,
                f"bond_step replay at {day.date()} "
                f"({len(limits)} months back from {start_day.date()}, seed {seed.date()}): {exc.message}",
            )


def _limited_cap(data: MarketData, assets, day, strategy, window) -> float:
    return _limited_cap_detail(data, assets, day, strategy, window)[0]


def _fusion_weights(
    data: MarketData, assets, day, strategy: StrategyConfig, window: pd.DataFrame, adaptive_bond: float,
) -> dict[str, float]:
    history = data.total_return.loc[:day, list(assets)]
    returns = history.pct_change(fill_method=None)
    ewma = returns.ewm(halflife=40).std().iloc[-1]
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
    daily = returns[non_bonds].iloc[1:]
    if strategy.type == "nasdaq_guard":
        vol = daily[NASDAQ_ETF].tail(60 + 250).rolling(60).std()
        # Exclude today's volatility; an incomplete reference window gives no tilt.
        threshold = vol.shift().rolling(250).quantile(.75).iloc[-1]
        if vol.iloc[-1] <= threshold:
            ewma[NASDAQ_ETF] *= .70
    weights = _allocation(ewma, bond, bond_weight / (1 - cash), cash)
    if strategy.type == "bond_fusion":
        return weights
    return _guard(weights, daily, bond, strategy.type, strategy.hot_cash_weight,
                  seed_dates=_seed_dates(strategy))


def _hot(daily):
    return (daily.tail(60).std() / daily.tail(120).std()).mean() > 1.2


def _guard(weights, daily, bond, kind, hot_cash=0.1, seed_dates=()):
    hist = daily.tail(120)
    corr = hist.tail(90).corr()
    if kind == "shrink_cap":
        score = .75 * (corr.sum(skipna=False) - 1)
    else:
        corr = (hist.tail(60).corr() + corr + hist.corr()) / 3
        score = corr.sum(skipna=False) - 1
    raw = pd.Series(weights).loc[hist.columns]
    budget = raw.sum()
    if budget <= 0:
        return weights
    if not np.isfinite(score).all():
        fail("VOL_TOO_LOW", "undefined return correlation")
    risky = budget * cap_row(raw * np.exp(-score), .45 / budget)

    day = daily.index[-1]
    seeds = {pd.Timestamp(item) for item in seed_dates}
    if _hot(hist):
        recover = False
        # The configured research seeds have no preceding decision.
        if (hist.tail(10).sum() > 0).sum() >= 2 and day not in seeds:
            previous = anchor_session(day.replace(day=1) - pd.Timedelta(days=1), "month", "last")
            prior = daily.loc[:previous]
            if previous not in prior.index or len(prior) < 120:
                fail("INSUFFICIENT_HISTORY", "need 120 returns through the previous month-end")
            recover = _hot(prior)
        if not recover:
            weights[bond] = min(.45, 1.0 - hot_cash)
            risky_budget = max(0.0, 1.0 - weights[bond] - hot_cash)
            risky *= risky_budget / budget
            weights["CASH"] = hot_cash

    if kind == "tail_guard":
        hits = hist.tail(20) <= hist.quantile(.1)
        budget = risky.sum()
        if budget > 0 and (hits.sum(axis=1) >= 2).sum() >= 3:
            extra = (hist.clip(upper=0).corr() - hist.corr()).sum(skipna=False)
            if not np.isfinite(extra).all():
                fail("VOL_TOO_LOW", "undefined downside correlation")
            risky = budget * cap_row(risky * np.exp(-extra), .45 / budget)
    return {**weights, **risky.to_dict()}


def _erp_overlay(weights: dict[str, float], day: pd.Timestamp, strategy: StrategyConfig) -> dict[str, float]:
    """Apply the slow equity-bond spread tilt.

    ``erp_scope="dividend"`` moves only the dividend asset against the bond
    (2026-12-27 rule, restored as default on 2026-12-29); ``"all_risky"`` moves
    every non-bond asset against the bond (2026-12-28 research candidate that
    failed the 2026-12-29 external validation).
    """
    q = erp_percentile_q(day, strategy.erp_window, strategy.erp_smooth)
    if q is None:
        return weights
    assets = [str(key) for key in weights if str(key) != "CASH"]
    bond = str(strategy.bond)
    if bond not in assets or len(assets) < 2:
        fail("CONFIG_INVALID", "erp_guard needs a bond asset and at least one risky asset")
    if strategy.erp_scope == "all_risky":
        tilted = [asset for asset in assets if asset != bond]
    elif strategy.erp_scope == "dividend":
        tilted = [asset for asset in assets if asset not in {bond, NASDAQ_ETF, GOLD_ETF}]
        if len(tilted) != 1:
            fail("CONFIG_INVALID", "erp_scope=dividend needs exactly one dividend asset")
    else:
        fail("CONFIG_INVALID", f"unknown erp_scope {strategy.erp_scope!r}")
    row = pd.Series({asset: float(weights[asset]) for asset in assets}, dtype=float)
    multipliers = pd.Series(1.0, index=assets, dtype=float)
    for asset in tilted:
        multipliers[asset] = float(np.exp(strategy.erp_lambda * q))
    multipliers[bond] = float(np.exp(-strategy.erp_lambda * q))
    invested = float(row.sum())
    raw = row * multipliers
    total = float(raw.sum())
    if invested <= 0 or total <= 0:
        return weights
    adjusted = cap_row(raw / total, 0.45 / invested) * invested
    result = {asset: float(adjusted[asset]) for asset in assets}
    if "CASH" in weights:
        result["CASH"] = float(weights["CASH"])
    return result


def portfolio_targets_with_replay(data: MarketData, assets, day, strategy: StrategyConfig):
    if strategy.type == "nav_regime":
        fail("CONFIG_INVALID", "nav_regime is backtest-only: requires simulated account NAV")
    if strategy.type in FUSION_STRATEGIES and data.total_return.index.searchsorted(day, side="right") < 121:
        fail("INSUFFICIENT_HISTORY", f"{strategy.type} needs 121 closes for its 120-day anchor")
    window, annualized = return_window(data, assets, day, strategy.lookback)
    weights = weights_from_vol(annualized, strategy.max_weight, strategy.target_cash_weight)
    replay: CapReplay | None = None
    if strategy.type in BOND_STRATEGIES:
        limit, replay = _limited_cap_detail(data, assets, day, strategy, window)
        if weights[strategy.bond] > limit * (1 - strategy.target_cash_weight):
            weights = _allocation(annualized, strategy.bond, limit, strategy.target_cash_weight)
        if strategy.type in FUSION_STRATEGIES:
            weights = _fusion_weights(data, assets, day, strategy, window, weights[strategy.bond])
        if strategy.type == "erp_guard":
            weights = _erp_overlay(weights, day, strategy)
    return weights, annualized, replay


def portfolio_targets(data: MarketData, assets, day, strategy: StrategyConfig):
    weights, annualized, _ = portfolio_targets_with_replay(data, assets, day, strategy)
    return weights, annualized


def compute_targets(
    spec: StrategySpec,
    panel: pd.DataFrame,
    actions: pd.DataFrame,
    as_of: pd.Timestamp,
) -> TargetResult:
    signal = signal_date(spec.schedule, as_of)
    data = prepare_market_data(panel.loc[:signal], actions, spec.universe, signal)
    weights, annualized, replay = portfolio_targets_with_replay(
        data, spec.universe, signal, spec.strategy
    )
    return TargetResult(
        signal_date=signal,
        effective_date=effective_date(spec.schedule, signal),
        weights=weights,
        volatility_annualized={str(k): float(v) for k, v in annualized.items()},
        prices={str(symbol): float(panel.loc[signal, symbol]) for symbol in spec.universe},
        bond_cap=replay.cap if replay else None,
        bond_cap_replay_start=replay.start if replay else None,
        bond_cap_replay_months=replay.months if replay else 0,
    )
