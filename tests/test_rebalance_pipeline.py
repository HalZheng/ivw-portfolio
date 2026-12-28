"""Unified live rebalance pipeline: mixed venues, preferences and cash rules."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from helpers_repo import make_repo

from ivw.cli import main
from ivw.execution import build_orders
from ivw.holdings import holdings_path, make_holdings, save_holdings
from ivw.notify import plan_adjustments
from ivw.rebalance import rebalance
from ivw.service import account_gap, build_account_plan
from ivw.valuation import value_portfolio

ACCOUNT = dict(
    lot=100,
    min_trade=0.005,
    max_order_pct=None,
    min_cash_ratio=0.10,
    execution_buffer=0.002,
    fee_bps=5,
    fee_minimum=5,
)


def _panel(rows: dict[str, list[float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, index=pd.DatetimeIndex(["2026-01-05"]))


def _command(root, capsys, *args):
    assert main(["--root", str(root), *args, "--account", "demo"]) == 0
    return json.loads(capsys.readouterr().out)


def test_rebalance_matches_build_orders_for_direct_positions():
    prices = pd.Series({"A": 10.0, "B": 20.0})
    holdings = make_holdings("2026-01-05", 5000.0, {"A": 5000})
    view = value_portfolio(
        holdings, ["A", "B"], pd.DataFrame([prices], index=[pd.Timestamp("2026-01-05")]),
        "2026-01-05",
    )
    targets = {"A": 0.9, "B": 0.05, "CASH": 0.05}
    params = {
        "lot": 100, "min_trade": 0.005, "max_order_pct": None,
        "min_cash_ratio": 0.05, "execution_buffer": 0.002,
        "fee_bps": 5, "fee_minimum": 5,
    }

    result = rebalance(view, targets, **params)
    expected = build_orders(
        cash=5000.0, positions={"A": 5000}, prices=prices, targets=targets,
        equity=view["equity"], **params,
    )

    assert [(o["side"], o["symbol"], o["shares"], o["amount"], o["fee"]) for o in result["orders"]] == [
        (o["side"], o["symbol"], o["shares"], o["amount"], o["fee"]) for o in expected.orders
    ]
    assert result["cash_after_settlement"] == pytest.approx(expected.cash, abs=0.01)
    assert result["shortfalls"] == [dict(item) for item in expected.shortfalls]


def test_rebalance_accepts_targets_without_cash_as_zero_target():
    prices = pd.Series({"A": 10.0, "B": 10.0})
    holdings = make_holdings("2026-01-05", 10000.0, {})
    view = value_portfolio(
        holdings, ["A", "B"], pd.DataFrame([prices], index=[pd.Timestamp("2026-01-05")]),
        "2026-01-05",
    )
    targets = {"A": 0.5, "B": 0.5}
    params = {
        "lot": 100, "min_trade": 0.005, "max_order_pct": None,
        "min_cash_ratio": 0.01, "execution_buffer": 0.002,
        "fee_bps": 5, "fee_minimum": 5,
    }

    result = rebalance(view, targets, **params)
    expected = build_orders(
        cash=10000.0, positions={}, prices=prices, targets=targets,
        equity=view["equity"], **params,
    )

    assert [(o["side"], o["symbol"], o["shares"], o["amount"], o["fee"]) for o in result["orders"]] == [
        (o["side"], o["symbol"], o["shares"], o["amount"], o["fee"]) for o in expected.orders
    ]
    assert result["target_cash"] == 0.0
    assert result["cash_after_settlement"] == pytest.approx(expected.cash, abs=0.01)


def test_mixed_account_gets_exchange_orders_and_otc_guidance():
    panel = _panel({"A": [10.0], "B": [10.0]})
    holdings = make_holdings(
        "2026-01-05", 4000.0, {"A": 500},
        products={"fund": {"asset": "B", "kind": "otc", "amount": 1000, "as_of": "2026-01-05"}},
    )
    view = value_portfolio(
        holdings, ["A", "B"], panel, "2026-01-05", quotes={"fund": {"2026-01-05": 1.0}}
    )

    result = rebalance(
        view, {"A": 0.35, "B": 0.35, "CASH": 0.30},
        lot=100, min_trade=0.005, max_order_pct=None,
        min_cash_ratio=0.20, execution_buffer=0.002, fee_bps=5, fee_minimum=5,
    )

    assert [(o["side"], o["symbol"], o["asset"], o["shares"], o["amount"], o["fee"])
            for o in result["orders"]] == [("SELL", "A", "A", 200, 2000.0, 5.0)]
    rows = {row["asset"]: row for row in result["rows"]}
    assert rows["A"]["product"] == "A" and rows["A"]["channel"] == "exchange"
    assert rows["A"]["reference_shares"] == 200
    assert rows["A"]["adjustment"] == -2000.0
    assert rows["A"]["order_sequence"] == 1
    assert rows["B"]["product"] == "fund" and rows["B"]["channel"] == "otc"
    assert rows["B"]["adjustment"] == 2500.0
    assert rows["B"]["fee"] == 5.0
    assert result["cash_after_settlement"] == 3490.0
    assert result["cash_after_settlement"] >= 0.20 * view["equity"]


def test_pending_asset_is_frozen_but_other_exchange_legs_still_trade():
    panel = _panel({"A": [10.0], "B": [10.0]})
    holdings = make_holdings(
        "2026-01-05", 4000.0, {"A": 500},
        pending={"p1": {"asset": "B", "kind": "buy", "amount": 1000, "as_of": "2026-01-05"}},
    )
    view = value_portfolio(holdings, ["A", "B"], panel, "2026-01-05")

    result = rebalance(
        view, {"A": 0.35, "B": 0.35, "CASH": 0.30},
        lot=100, min_trade=0.005, max_order_pct=None,
        min_cash_ratio=0.20, execution_buffer=0.002, fee_bps=5, fee_minimum=5,
    )

    assert [o["symbol"] for o in result["orders"]] == ["A"]
    row_b = next(row for row in result["rows"] if row["asset"] == "B")
    assert row_b["pending"] is True
    assert row_b["adjustment"] == 0.0


def _multi_product_view():
    panel = _panel({"A": [10.0]})
    holdings = make_holdings(
        "2026-01-05", 2000.0, {"A": 200},
        products={
            "alt": {"asset": "A", "kind": "exchange", "amount": 1000, "as_of": "2026-01-05"},
            "fund": {"asset": "A", "kind": "otc", "amount": 500, "as_of": "2026-01-05"},
        },
    )
    quotes = {
        "alt": {"2026-01-05": 5.0},
        "fund": {"2026-01-05": 2.0},
    }
    view = value_portfolio(holdings, ["A"], panel, "2026-01-05", quotes=quotes)
    return view


def test_preferences_select_held_exchange_product_for_orders():
    view = _multi_product_view()

    result = rebalance(
        view, {"A": 0.90, "CASH": 0.10}, **ACCOUNT,
        preferences={"A": {"buy": "alt"}},
    )

    assert [(o["side"], o["symbol"], o["asset"], o["shares"]) for o in result["orders"]] == [
        ("BUY", "alt", "A", 100)
    ]
    assert result["orders"][0]["fee"] == 5.0
    assert result["shortfalls"][0]["reason"] == "CASH_FLOOR"
    row = next(row for row in result["rows"] if row["product"] == "alt")
    assert row["channel"] == "exchange" and row["adjustment"] == 500.0


def test_preferences_route_otc_buy_to_guidance_with_floor_and_fee():
    view = _multi_product_view()

    result = rebalance(
        view, {"A": 0.90, "CASH": 0.10}, **ACCOUNT,
        preferences={"A": {"buy": "fund"}},
    )

    assert result["orders"] == []
    row = next(row for row in result["rows"] if row["product"] == "fund")
    assert row["channel"] == "otc"
    assert row["adjustment"] == 975.0
    assert row["fee"] == 5.0
    assert result["cash_after_settlement"] == 1020.0


def test_preferences_fallback_to_largest_holding_with_warning():
    view = _multi_product_view()

    result = rebalance(
        view, {"A": 0.90, "CASH": 0.10}, **ACCOUNT,
        preferences={"A": {"buy": "missing"}},
    )

    assert [o["symbol"] for o in result["orders"]] == ["alt"]
    assert any("首选产品 missing 未持有或不足" in item for item in result["warnings"])
    assert any("改用 alt" in item for item in result["warnings"])


def test_sell_preference_sells_preferred_then_fills_from_next_product():
    view = _multi_product_view()

    result = rebalance(
        view, {"A": 0.20, "CASH": 0.80}, **ACCOUNT,
        preferences={"A": {"sell": "alt"}},
    )

    assert [(o["side"], o["symbol"], o["shares"], o["amount"]) for o in result["orders"]] == [
        ("SELL", "alt", 1000, 5000.0),
        ("SELL", "A", 100, 1000.0),
    ]
    assert any("首选产品 alt 持仓不足" in item for item in result["warnings"])


def test_sell_preference_keeps_other_legs_untouched_when_preferred_is_enough():
    view = _multi_product_view()

    result = rebalance(
        view, {"A": 0.50, "CASH": 0.50}, **ACCOUNT,
        preferences={"A": {"sell": "alt"}},
    )

    assert [(o["side"], o["symbol"], o["shares"], o["amount"]) for o in result["orders"]] == [
        ("SELL", "alt", 600, 3000.0)
    ]


def test_plan_mixed_account_orders_and_guidance_share_gap_pipeline(tmp_path, capsys):
    root = make_repo(tmp_path, start="2025-12-01", periods=85, vary=True)
    _command(root, capsys, "quotes", "set", "--date", "2026-01-30", "--price", "fund=1")
    save_holdings(
        holdings_path(root, "demo"),
        make_holdings(
            "2026-01-05", 100000.0, {"A": 90000},
            products={"fund": {"asset": "B", "kind": "otc", "amount": 1000.0,
                               "as_of": "2026-01-05"}},
        ),
    )

    bundle = build_account_plan(root, "demo", "2026-01-30")
    plan = bundle.plan
    gap = account_gap(root, "demo", "2026-01-30")

    assert plan["mode"] == "mixed"
    assert any(o["side"] == "SELL" and o["symbol"] == "A" and o["shares"] > 0
               for o in plan["orders"])
    assert all(o["fee"] > 0 for o in plan["orders"])
    assert plan["cash_after"] >= plan["min_cash_ratio"] * plan["equity"] - 0.01
    row_b = next(row for row in plan["guidance"]["rows"] if row["asset"] == "B")
    assert row_b["product"] == "fund" and row_b["channel"] == "otc"
    assert row_b["adjustment"] > 0
    assert [(o["side"], o["symbol"], o["shares"]) for o in gap["orders"]] == [
        (o["side"], o["symbol"], o["shares"]) for o in plan["orders"]
    ]
    for gap_order, plan_order in zip(gap["orders"], plan["orders"]):
        assert gap_order["amount"] == pytest.approx(plan_order["amount"], rel=1e-4)
        assert gap_order["fee"] == plan_order["fee"]
    text = (bundle.plan_dir / "plan.md").read_text(encoding="utf8")
    assert "场内整手订单" in text and "金额指引" in text
    assert "ivw fill" in text and "ivw holdings set" not in text
    adjustments = plan_adjustments(plan)
    assert any(item["side"] == "SELL" and item["shares"] for item in adjustments)
    assert any(item["side"] == "BUY" and item["product"] == "fund" for item in adjustments)


def test_gap_buy_only_uses_same_greedy_and_no_sells():
    panel = _panel({"A": [10.0], "B": [10.0]})
    holdings = make_holdings("2026-01-05", 2000.0, {"A": 200})
    view = value_portfolio(holdings, ["A", "B"], panel, "2026-01-05")

    result = rebalance(
        view, {"A": 0.45, "B": 0.45, "CASH": 0.10}, **ACCOUNT,
        direction="buy", include_buy_now=True,
    )

    assert all(row["adjustment"] >= 0 for row in result["rows"])
    assert [(o["side"], o["symbol"], o["shares"]) for o in result["orders"]] == [
        ("BUY", "B", 100)
    ]
    assert all(row["buy_now"] is not None and row["buy_now"] >= 0 for row in result["rows"])


def test_cash_inflow_sell_threshold_only_trims_overweight_beyond_threshold():
    panel = _panel({"A": [10.0], "B": [10.0]})
    holdings = make_holdings("2026-01-05", 20000.0, {"A": 7000, "B": 1000})
    view = value_portfolio(holdings, ["A", "B"], panel, "2026-01-05")
    targets = {"A": 0.40, "B": 0.40, "CASH": 0.20}

    no_sell = rebalance(view, targets, **ACCOUNT, change=10000.0)
    assert no_sell["sell_threshold"] is None
    assert no_sell["sell_unlocked"] == {}
    assert all(o["side"] == "BUY" for o in no_sell["orders"])

    trimmed = rebalance(view, targets, **ACCOUNT, change=10000.0, sell_threshold=0.05)
    assert trimmed["mode"] == "buy"
    assert trimmed["sell_threshold"] == 0.05
    assert trimmed["sell_unlocked"] == {"A": 20500.0}
    sells = [o for o in trimmed["orders"] if o["side"] == "SELL"]
    buys = [o for o in trimmed["orders"] if o["side"] == "BUY"]
    assert [o["symbol"] for o in sells] == ["A"]
    assert [o["symbol"] for o in buys] == ["B"]
    # A is trimmed back to roughly target + threshold, not all the way to target.
    a_after = 70000.0 - sells[0]["amount"]
    assert a_after / trimmed["equity_after_flow"] == pytest.approx(0.45, abs=0.01)
    assert trimmed["cash_after_settlement"] >= ACCOUNT["min_cash_ratio"] * trimmed["equity_after_flow"] - 0.01


def test_sell_threshold_rejects_withdrawals_and_invalid_values():
    panel = _panel({"A": [10.0], "B": [10.0]})
    view = value_portfolio(make_holdings("2026-01-05", 20000.0, {"A": 7000}),
                           ["A", "B"], panel, "2026-01-05")
    targets = {"A": 0.40, "B": 0.40, "CASH": 0.20}
    for kwargs in (
        {"change": -1000.0, "sell_threshold": 0.05},
        {"direction": "sell", "sell_threshold": 0.05},
        {"change": 1000.0, "sell_threshold": -0.01},
        {"change": 1000.0, "sell_threshold": 1.0},
    ):
        with pytest.raises(Exception, match="CONFIG_INVALID"):
            rebalance(view, targets, **ACCOUNT, **kwargs)
