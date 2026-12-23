"""Shared execution rules used by both backtest and live planning."""

from __future__ import annotations

import pandas as pd
import pytest

from ivw.errors import InvVolError
from ivw.execution import build_orders, fee_for, floor_lot, floor_shares


def _prices() -> pd.Series:
    return pd.Series({"510300": 10.0, "510500": 20.0})


def test_lot_helpers_and_fee_floor():
    assert floor_lot(1_000, 9.9, 100) == 100
    assert floor_shares(8650, 100) == 8600
    assert fee_for(1_000, 5, 5) == 5
    assert fee_for(100_000, 5, 5) == 50


def test_orders_are_sell_first_and_keep_cash_floor():
    result = build_orders(
        cash=5_000,
        positions={"510300": 50_000, "510500": 0},
        prices=_prices(),
        targets={"510300": 0.20, "510500": 0.70, "CASH": 0.10},
        equity=505_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=None,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
    )

    assert [order["side"] for order in result.orders] == ["SELL", "BUY"]
    assert result.cash >= 0.10 * 505_000
    assert all(order["shares"] % 100 == 0 for order in result.orders)


def test_max_order_cap_is_applied_and_marked_for_review():
    result = build_orders(
        cash=1_000_000,
        positions={},
        prices=_prices(),
        targets={"510300": 0.45, "510500": 0.45, "CASH": 0.10},
        equity=1_000_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=0.10,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
        review_caps=True,
        cap_warning="MAX_ORDER_REVIEW",
    )

    assert result.warnings
    assert all(order["needs_review"] for order in result.orders)
    assert all(order["amount"] <= 100_000 + 1e-6 for order in result.orders)


def test_cash_floor_breach_is_rejected():
    with pytest.raises(InvVolError) as error:
        build_orders(
            cash=0,
            positions={},
            prices=_prices(),
            targets={"510300": 0.50, "510500": 0.50, "CASH": 0.0},
            equity=1_000_000,
            lot=100,
            min_trade=0.005,
            max_order_pct=None,
            min_cash_ratio=0.10,
            execution_buffer=0.002,
            fee_bps=5,
            fee_minimum=5,
        )
    assert error.value.code == "CASH_FLOOR_BREACH"


def test_order_cap_shortfall_is_reported():
    result = build_orders(
        cash=1_000_000,
        positions={},
        prices=_prices(),
        targets={"510300": 0.45, "510500": 0.45, "CASH": 0.10},
        equity=1_000_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=0.10,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
        review_caps=True,
        cap_warning="MAX_ORDER_REVIEW",
    )

    assert {item["reason"] for item in result.shortfalls} == {"ORDER_CAP"}
    assert all(item["planned_shares"] < item["desired_shares"] for item in result.shortfalls)


def test_min_trade_shortfall_is_reported():
    result = build_orders(
        cash=105_000,
        positions={"510300": 45_100, "510500": 22_500},
        prices=_prices(),
        targets={"510300": 0.45, "510500": 0.45, "CASH": 0.10},
        equity=1_006_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=None,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
    )

    assert result.orders == ()
    assert {item["reason"] for item in result.shortfalls} == {"MIN_TRADE"}
    assert all(item["planned_shares"] == 0 for item in result.shortfalls)


def test_lot_rounding_and_cash_floor_shortfalls_are_reported():
    result = build_orders(
        cash=549_500,
        positions={"510300": 45_050},
        prices=_prices(),
        targets={"510300": 0.45, "510500": 0.45, "CASH": 0.10},
        equity=1_000_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=None,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
    )

    reasons = {item["symbol"]: item["reason"] for item in result.shortfalls}
    assert reasons == {"510300": "LOT_ROUNDING", "510500": "CASH_FLOOR"}
    assert [order["side"] for order in result.orders] == ["BUY"]


def test_residual_buy_below_min_trade_is_skipped():
    result = build_orders(
        cash=104_000,
        positions={},
        prices=_prices(),
        targets={"510300": 0.45, "510500": 0.45, "CASH": 0.10},
        equity=1_000_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=None,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
    )
    assert result.orders == ()
    reasons = {item["symbol"]: item["reason"] for item in result.shortfalls}
    assert reasons["510300"] == "MIN_TRADE"


def test_full_exit_can_sell_odd_lot_remainder():
    result = build_orders(
        cash=98_500,
        positions={"510300": 150},
        prices=_prices(),
        targets={"510300": 0.0, "510500": 0.90, "CASH": 0.10},
        equity=100_000,
        lot=100,
        min_trade=0.005,
        max_order_pct=None,
        min_cash_ratio=0.10,
        execution_buffer=0.002,
        fee_bps=5,
        fee_minimum=5,
    )
    sells = [order for order in result.orders if order["side"] == "SELL"]
    assert len(sells) == 1
    assert sells[0]["symbol"] == "510300"
    assert sells[0]["shares"] == 150
