"""Theoretical strategy NAV overlay: signals, next-open fills, fees and tracking."""

from __future__ import annotations

import json

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw.cashflow import set_opening
from ivw.cli import main
from ivw.config import load_account
from ivw.execution import build_orders
from ivw.holdings import holdings_path, replace_holdings
from ivw.service import build_strategy_signal

START = "2025-12-01"
END = "2026-03-06"


def command(root, capsys, *args):
    assert main(["--root", str(root), *args, "--account", "demo"]) == 0
    return json.loads(capsys.readouterr().out)


def _write_open_panel(root):
    path = root / "examples" / "fixtures" / "panel.csv"
    panel = pd.read_csv(path, parse_dates=["date"])
    open_panel = panel.copy()
    open_panel["A"] = panel["A"] + 0.2
    open_panel["B"] = panel["B"] - 0.1
    open_panel.to_csv(root / "examples" / "fixtures" / "panel_open.csv", index=False)
    return panel.set_index("date"), open_panel.set_index("date")


def test_theoretical_curve_next_open_fees_tracking_and_html(tmp_path, capsys):
    root = make_repo(tmp_path, capital=100_000.0, start=START, periods=90, vary=True)
    close_panel, open_panel = _write_open_panel(root)
    first = build_strategy_signal(root, "test", "2026-01-30", source="fixture").signal
    build_strategy_signal(root, "test", "2026-02-27", source="fixture")
    replace_holdings(
        holdings_path(root, "demo"), as_of=START, cash=100_000.0, positions={}
    )

    payload = command(root, capsys, "performance", "--as-of", END, "--json")
    theory = payload["theoretical"]
    assert theory["status"] == "ok"
    assert theory["seed_signal_date"] is None
    assert theory["first_rebalance_date"] == "2026-02-02"
    assert theory["signal_dates_used"] == ["2026-01-30", "2026-02-27"]
    assert theory["rebalance_count"] >= 2
    assert theory["trade_count"] > 0
    assert theory["fees_paid"] > 0
    assert theory["slippage_cost"] != 0

    curve = {row[0]: row[1] for row in theory["curve"]}
    assert [row[0] for row in theory["curve"]] == [row[0] for row in payload["nav"]]
    assert curve["2026-01-30"] == pytest.approx(1.0, abs=1e-12)
    assert curve["2026-02-02"] != pytest.approx(1.0, abs=1e-12)

    account = load_account(root, "demo")[0]
    prices = open_panel.loc[pd.Timestamp("2026-02-02")]
    plan = build_orders(
        cash=100_000.0,
        positions={"A": 0, "B": 0},
        prices=prices,
        targets=dict(first.targets),
        equity=100_000.0,
        lot=account.execution.lot,
        min_trade=account.execution.min_trade,
        max_order_pct=account.execution.max_order_pct,
        min_cash_ratio=account.strategy.min_cash_ratio,
        execution_buffer=account.strategy.execution_buffer,
        fee_bps=account.fees.bps,
        fee_minimum=account.fees.minimum,
    )
    positions = {"A": 0, "B": 0}
    for order in plan.orders:
        sign = 1 if order["side"] == "BUY" else -1
        positions[order["symbol"]] += sign * int(order["shares"])
    close_row = close_panel.loc[pd.Timestamp("2026-02-02")]
    expected_nav = (
        plan.cash + positions["A"] * float(close_row["A"]) + positions["B"] * float(close_row["B"])
    ) / 100_000.0
    assert curve["2026-02-02"] == pytest.approx(expected_nav, abs=1e-6)

    assert payload["twrr"]["cumulative_return"] == pytest.approx(0.0, abs=1e-9)
    assert theory["tracking_difference"] == pytest.approx(
        -theory["cumulative_return"], abs=1e-9
    )
    assert theory["tracking_error"] >= 0

    html = (root / "accounts" / "demo" / "reports" / "performance.html").read_text(encoding="utf8")
    assert "策略理论净值对比" in html
    assert "理论净值" in html and "tracking_difference" in html
    capsys.readouterr()
    assert main([
        "--root", str(root), "performance", "--account", "demo", "--as-of", END,
    ]) == 0
    text = capsys.readouterr().out
    assert "策略理论净值" in text and "跟踪偏离" in text and "滑点成本" in text


def test_theoretical_curve_next_close_uses_execution_day_close(tmp_path, capsys):
    root = make_repo(tmp_path, capital=100_000.0, start=START, periods=90, vary=True)
    preset_path = root / "config" / "presets" / "test.yaml"
    preset = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    preset["schedule"]["execute"] = "next_close"
    preset_path.write_text(yaml.safe_dump(preset), encoding="utf-8")
    close_panel, _open_panel = _write_open_panel(root)
    first = build_strategy_signal(root, "test", "2026-01-30", source="fixture").signal
    build_strategy_signal(root, "test", "2026-02-27", source="fixture")
    replace_holdings(
        holdings_path(root, "demo"), as_of=START, cash=100_000.0, positions={}
    )

    payload = command(root, capsys, "performance", "--as-of", END, "--json")
    theory = payload["theoretical"]
    assert theory["status"] == "ok"
    assert theory["execution"] == "next_close"
    assert theory["execution_price_source"] == "fixture_close"
    assert theory["first_rebalance_date"] == "2026-02-02"
    assert theory["slippage_cost"] != 0

    account = load_account(root, "demo")[0]
    close_row = close_panel.loc[pd.Timestamp("2026-02-02")]
    plan = build_orders(
        cash=100_000.0,
        positions={"A": 0, "B": 0},
        prices=close_row,
        targets=dict(first.targets),
        equity=100_000.0,
        lot=account.execution.lot,
        min_trade=account.execution.min_trade,
        max_order_pct=account.execution.max_order_pct,
        min_cash_ratio=account.strategy.min_cash_ratio,
        execution_buffer=account.strategy.execution_buffer,
        fee_bps=account.fees.bps,
        fee_minimum=account.fees.minimum,
    )
    positions = {"A": 0, "B": 0}
    for order in plan.orders:
        sign = 1 if order["side"] == "BUY" else -1
        positions[order["symbol"]] += sign * int(order["shares"])
    expected_nav = (
        plan.cash + positions["A"] * float(close_row["A"]) + positions["B"] * float(close_row["B"])
    ) / 100_000.0
    curve = {row[0]: row[1] for row in theory["curve"]}
    assert curve["2026-02-02"] == pytest.approx(expected_nav, abs=1e-6)


def test_theoretical_curve_unavailable_without_signal_artifacts(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    payload = command(root, capsys, "performance", "--as-of", "2026-01-20", "--json")
    theory = payload["theoretical"]
    assert theory["status"] == "unavailable"
    assert "信号" in theory["reason"]
    assert theory["curve"] == []
    html = (root / "accounts" / "demo" / "reports" / "performance.html").read_text(encoding="utf8")
    assert "策略理论净值" in html


def test_theoretical_curve_seeds_from_signal_before_tracking_start(tmp_path, capsys):
    root = make_repo(tmp_path, capital=100_000.0, start="2025-09-01", periods=130, vary=True)
    _write_open_panel(root)
    build_strategy_signal(root, "test", "2025-12-31", source="fixture")
    set_opening(root, "demo", date_value="2026-01-05", equity=100_000.0)
    replace_holdings(
        holdings_path(root, "demo"), as_of="2025-09-01", cash=100_000.0, positions={}
    )

    payload = command(root, capsys, "performance", "--as-of", "2026-01-20", "--json")
    theory = payload["theoretical"]
    assert theory["status"] == "ok"
    assert theory["seed_signal_date"] == "2025-12-31"
    assert theory["rebalance_count"] == 0
    assert theory["trade_count"] == 0
    assert theory["fees_paid"] == 0.0
    assert theory["curve"][0] == ["2026-01-05", 1.0]
    assert theory["ending_nav"] != pytest.approx(1.0, abs=1e-9)
