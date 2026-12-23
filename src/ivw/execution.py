"""Shared target-to-order execution rules.

Both the historical backtest and the live rebalance planner must turn target
weights into the same lot-sized, sell-before-buy order sequence.  Keeping the
rules here prevents the research and operations paths from drifting apart.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import pandas as pd

from .errors import fail


@dataclass(frozen=True)
class OrderPlan:
    cash: float
    orders: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    shortfalls: tuple[dict[str, Any], ...] = ()


def fee_for(amount: float, bps: float, minimum: float) -> float:
    return round(max(minimum, abs(amount) * bps / 10000.0), 2)


def _shortfall(symbol: str, side: str, desired: int, planned: int, reason: str) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "side": side,
        "desired_shares": int(desired),
        "planned_shares": int(planned),
        "reason": reason,
    }


def floor_lot(amount: float, price: float, lot: int) -> int:
    """Convert a cash amount into whole lots at the given price."""
    if price <= 0:
        fail("DATA_INVALID", "price must be positive")
    return math.floor(amount / (price * lot) + 1e-9) * lot


def floor_shares(shares: float, lot: int) -> int:
    """Round a share count down to whole lots."""
    return math.floor(shares / lot + 1e-9) * lot


def build_orders(
    *,
    cash: float,
    positions: dict[str, int],
    prices: pd.Series,
    targets: dict[str, float],
    equity: float,
    lot: int,
    min_trade: float,
    max_order_pct: float | None,
    min_cash_ratio: float,
    execution_buffer: float,
    fee_bps: float,
    fee_minimum: float,
    slippage_bps: float = 0.0,
    review_caps: bool = False,
    cap_warning: str = "MAX_ORDER_CAP",
    frozen_shares: dict[str, int] | None = None,
) -> OrderPlan:
    """Build whole-lot orders while preserving the cash floor.

    ``review_caps`` marks capped orders for human review in the live planner;
    the backtest records the same cap as a warning and applies it.

    ``shortfalls`` explains every gap between the target share count and the
    planned one: ``LOT_ROUNDING``, ``MIN_TRADE``, ``ORDER_CAP`` or
    ``CASH_FLOOR``.

    When the buy budget is tight, buys are filled one by one in descending
    target weight, not by scaling every gap proportionally.  A lower-weight
    asset can therefore be skipped entirely while higher-weight assets are
    filled; each skipped buy is reported as ``CASH_FLOOR``.
    """
    if equity <= 0:
        fail("HOLDINGS_INVALID", "portfolio equity must be positive")
    for symbol in targets:
        if symbol == "CASH":
            continue
        if symbol not in prices.index or not float(prices[symbol]) > 0:
            fail("DATA_INVALID", f"missing positive price for {symbol}")

    slip = slippage_bps / 10000.0
    target_shares = frozen_shares if frozen_shares is not None else {
        symbol: floor_lot(float(targets[symbol]) * equity, float(prices[symbol]), lot)
        for symbol in targets
        if symbol != "CASH"
    }
    orders: list[dict[str, Any]] = []
    warnings: list[str] = []
    shortfalls: list[dict[str, Any]] = []
    balance = float(cash)
    sequence = 0

    # Sells first.
    for symbol, target in target_shares.items():
        held = int(positions.get(symbol, 0))
        if target >= held:
            continue
        desired = held - target
        # A full exit may sell an odd remainder in one order (the exchange rule
        # for sub-lot balances); partial rebalances stay whole-lot.
        if target == 0 and held % lot:
            shares = held
        else:
            shares = floor_shares(desired, lot)
        if shares == 0:
            shortfalls.append(_shortfall(symbol, "SELL", desired, 0, "LOT_ROUNDING"))
            continue
        reference_price = float(prices[symbol])
        price = reference_price * (1.0 - slip)
        amount = shares * price
        if amount < min_trade * equity:
            shortfalls.append(_shortfall(symbol, "SELL", desired, 0, "MIN_TRADE"))
            continue
        needs_review = False
        if max_order_pct and amount > max_order_pct * equity:
            shares = floor_lot(max_order_pct * equity, price, lot)
            if shares == 0:
                shortfalls.append(_shortfall(symbol, "SELL", desired, 0, "ORDER_CAP"))
                continue
            amount = shares * price
            if amount < min_trade * equity:
                shortfalls.append(_shortfall(symbol, "SELL", desired, 0, "MIN_TRADE"))
                continue
            needs_review = review_caps
            warnings.append(f"{cap_warning} sell {symbol}")
            shortfalls.append(_shortfall(symbol, "SELL", desired, shares, "ORDER_CAP"))
        fee = fee_for(amount, fee_bps, fee_minimum)
        sequence += 1
        balance += amount - fee
        orders.append({
            "sequence": sequence,
            "side": "SELL",
            "symbol": symbol,
            "shares": shares,
            "reference_price": reference_price,
            "price": price,
            "amount": amount,
            "fee": fee,
            "target_weight": float(targets[symbol]),
            "needs_review": needs_review,
        })

    # Buys, constrained by the cash floor and execution buffer.
    budget = balance - min_cash_ratio * equity - execution_buffer * equity
    buy_symbols = sorted(
        (symbol for symbol in target_shares),
        key=lambda symbol: (-float(targets[symbol]), symbol),
    )
    for symbol in buy_symbols:
        held = int(positions.get(symbol, 0))
        desired = target_shares[symbol] - held
        if desired <= 0:
            continue
        reference_price = float(prices[symbol])
        price = reference_price * (1.0 + slip)
        if desired * price < min_trade * equity:
            shortfalls.append(_shortfall(symbol, "BUY", desired, 0, "MIN_TRADE"))
            continue
        affordable = floor_lot(max(budget, 0.0), price, lot)
        shares = min(desired, affordable)
        budget_limited = affordable < desired
        needs_review = False
        cap_limited = False
        cap = floor_lot(max_order_pct * equity, price, lot) if max_order_pct else None
        if cap is not None and shares * price > max_order_pct * equity:
            shares = min(shares, cap)
            cap_limited = True
            needs_review = review_caps
            warnings.append(f"{cap_warning} buy {symbol}")
        while shares > 0:
            amount = shares * price
            fee = fee_for(amount, fee_bps, fee_minimum)
            if amount + fee <= budget + 1e-9:
                break
            shares -= lot
        below_min = shares > 0 and shares * price < min_trade * equity
        if below_min:
            shares = 0
        if shares == 0 and below_min:
            shortfalls.append(_shortfall(symbol, "BUY", desired, 0, "MIN_TRADE"))
            continue
        if shares < desired:
            cap_binds = cap_limited and (not budget_limited or cap <= affordable)
            shortfalls.append(
                _shortfall(symbol, "BUY", desired, shares, "ORDER_CAP" if cap_binds else "CASH_FLOOR")
            )
        if shares == 0:
            continue
        amount = shares * price
        fee = fee_for(amount, fee_bps, fee_minimum)
        budget -= amount + fee
        balance -= amount + fee
        sequence += 1
        orders.append({
            "sequence": sequence,
            "side": "BUY",
            "symbol": symbol,
            "shares": shares,
            "reference_price": reference_price,
            "price": price,
            "amount": amount,
            "fee": fee,
            "target_weight": float(targets[symbol]),
            "needs_review": needs_review,
        })

    if balance < min_cash_ratio * equity - 1e-6:
        fail("CASH_FLOOR_BREACH", f"planned cash {balance:.2f} below floor")
    return OrderPlan(
        cash=balance,
        orders=tuple(orders),
        warnings=tuple(warnings),
        shortfalls=tuple(shortfalls),
    )
