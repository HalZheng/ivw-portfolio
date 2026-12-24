"""Characterization tests for the shared portfolio valuation rules."""

from __future__ import annotations

import pandas as pd
import pytest

from ivw.errors import InvVolError
from ivw.holdings import make_holdings
from ivw.valuation import (
    MarketView,
    action_events,
    equity_for,
    price_tables,
    quote_tables,
    value_portfolio,
)


def _panel(days: list[str], rows: dict[str, list[float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, index=pd.DatetimeIndex(days))


def _mixed_case():
    panel = _panel(["2026-01-05", "2026-01-06", "2026-01-08"], {
        "A": [10.0, 10.0, 6.0],
        "B": [20.0, 20.0, 20.0],
    })
    actions = pd.DataFrame([
        dict(symbol="A", type="split", ratio=2, ex_date="2026-01-06"),
    ])
    quotes = {
        "000001": {"2026-01-05": 1.0, "2026-01-08": 1.2},
        "000003": {"2026-01-05": 2.0, "2026-01-08": 2.5},
    }
    holdings = make_holdings(
        "2026-01-05", 1000.0, {"A": 100, "B": 50},
        products={
            "000001": {"asset": "B", "kind": "otc", "amount": 1000,
                       "as_of": "2026-01-05"},
            "000002": {"asset": "A", "kind": "value", "amount": 5000, "basis": "ETF",
                       "as_of": "2026-01-05", "reference": 10.0,
                       "reference_date": "2026-01-05"},
            "000003": {"asset": "A", "kind": "value", "amount": 5000, "basis": "nav",
                       "as_of": "2026-01-05", "reference": 2.0,
                       "reference_date": "2026-01-05"},
        },
        pending={
            "p1": {"asset": "B", "kind": "buy", "amount": 300, "as_of": "2026-01-05"},
            "p2": {"asset": "B", "kind": "sell", "amount": 200, "as_of": "2026-01-05"},
        },
    )
    return panel, actions, quotes, holdings


def test_split_and_pay_date_dividend_receivable():
    panel = _panel(
        ["2026-01-05", "2026-01-06", "2026-01-08", "2026-01-12"],
        {"A": [10.0, 10.0, 5.0, 5.0]},
    )
    actions = pd.DataFrame([
        dict(symbol="A", type="split", ratio=2, ex_date="2026-01-06"),
        dict(symbol="A", type="cash_dividend", cash_per_share=0.1,
             ex_date="2026-01-07", pay_date="2026-01-12"),
    ])
    holdings = make_holdings("2026-01-05", 100.0, {"A": 100})

    view = value_portfolio(holdings, ["A"], panel, "2026-01-08", actions)

    assert view["positions"] == {"A": 200}
    assert view["values"] == {"A": 1000.0, "CASH": 120.0}
    assert view["available"] == 100.0
    assert view["receivable"] == 20.0
    assert view["cash_date"] == "2026-01-05"
    assert view["equity"] == 1120.0
    assert any("已按 2026-01-06 折算估计份额" in item for item in view["warnings"])
    assert any("2026-01-07 分红待核对" in item for item in view["warnings"])

    confirmed = make_holdings("2026-01-12", 120.0, {"A": 200})
    paid = value_portfolio(confirmed, ["A"], panel, "2026-01-12", actions)
    assert paid["positions"] == {"A": 200}
    assert paid["receivable"] == 0.0
    assert paid["cash_date"] == "2026-01-12"
    assert paid["equity"] == 1120.0


def test_products_pending_and_direct_positions_share_one_equity():
    panel, actions, quotes, holdings = _mixed_case()

    view = value_portfolio(holdings, ["A", "B"], panel, "2026-01-08", actions, quotes)

    # A: direct 200 * 6 = 1200; ETF-proxy 5000 * (6 * 2 split) / 10 = 6000;
    #    NAV product 5000 * 2.5 / 2.0 = 6250.
    # B: direct 50 * 20 = 1000; OTC 1000 * 1.2 = 1200; pending buy +300.
    # CASH: 1000 + pending sell receivable 200.
    assert view["positions"] == {"A": 200, "B": 50}
    assert view["values"] == {"A": 13450.0, "B": 2500.0, "CASH": 1200.0}
    assert view["receivable"] == 200.0
    assert view["equity"] == 17150.0
    assert view["prices"] == {"A": 6.0, "B": 20.0}
    assert [item["product"] for item in view["products"]] == [
        "A", "B", "000001", "000002", "000003",
    ]
    assert view["products"][0]["shares"] == 200
    assert view["products"][3]["value"] == 6000.0
    assert view["products"][4]["value"] == 6250.0
    assert any("000002 按 ETF 价格变化估算" in item for item in view["warnings"])
    assert any("000003 按 nav 价格变化估算" in item for item in view["warnings"])
    assert any("p1 在途" in item for item in view["warnings"])


def test_value_product_rejects_mixed_fixture_and_real_sources():
    panel = _panel(["2026-01-05"], {"A": [10.0]})
    holdings = make_holdings(
        "2026-01-05", 1000.0, {},
        products={
            "000002": {"asset": "A", "kind": "value", "amount": 5000, "basis": "ETF",
                       "as_of": "2026-01-05", "reference": 10.0,
                       "reference_date": "2026-01-05", "source": "snapshot"},
        },
    )
    with pytest.raises(InvVolError, match="cannot mix synthetic and real reference prices"):
        value_portfolio(holdings, ["A"], panel, "2026-01-05", source="fixture")


def test_shared_equity_kernel_matches_value_portfolio_each_day():
    panel, actions, quotes, holdings = _mixed_case()
    days = pd.DatetimeIndex(panel.index)
    prices, price_days = price_tables(panel, ["A", "B"], days)
    quote_prices, quote_days = quote_tables(quotes, ["000001", "000002", "000003"], days)
    view = MarketView(prices, price_days, quote_prices, quote_days, action_events(actions))

    for day in days:
        portfolio = value_portfolio(holdings, ["A", "B"], panel, day, actions, quotes)
        assert equity_for(day, holdings, holdings.cash, view) == pytest.approx(portfolio["equity"])
