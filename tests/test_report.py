"""Account report rendering from the latest holdings snapshot."""

from __future__ import annotations

import pandas as pd
import pytest

from ivw.config import (
    AccountConfig,
    ExecutionConfig,
    FeesConfig,
    ScheduleConfig,
    StrategyConfig,
    StrategySpec,
)
from ivw.holdings import make_holdings
from ivw.report import account_summary, render_summary, write_report


def _account() -> AccountConfig:
    strategy = StrategyConfig("inverse_vol", 20, 0.6, "invested", 0.1, 0.1, 0.002)
    schedule = ScheduleConfig(1, "month", "last", "next_open", ())
    universe = ("510300", "510500")
    return AccountConfig(
        id="demo",
        label="演示账户",
        role="primary",
        preset="test",
        data_source="fixture",
        universe=universe,
        strategy=strategy,
        schedule=schedule,
        execution=ExecutionConfig(100, 0.005, None),
        fees=FeesConfig(5, 5),
        alerts={},
        spec=StrategySpec("test", universe, strategy, schedule, "fixture", "strategy-hash"),
        config_hash="test",
        execution_hash="execution-hash",
    )


def _holdings():
    return make_holdings("2026-02-02", 250_000.0, {"510300": 30_000, "510500": 18_000})


def _panel() -> pd.DataFrame:
    return pd.DataFrame({"510300": [10.0], "510500": [20.0]}, index=pd.DatetimeIndex(["2026-02-02"]))


def test_account_summary_weights_and_cash():
    summary = account_summary(_account(), _holdings(), _panel(), pd.Timestamp("2026-02-02"))
    assert summary["account_id"] == "demo"
    assert summary["holdings_as_of"] == "2026-02-02"
    assert summary["equity"] == pytest.approx(910_000.0)
    assert summary["cash"] == pytest.approx(250_000.0)
    assert summary["cash_weight"] == pytest.approx(250_000.0 / 910_000.0, abs=1e-6)
    rows = {row["symbol"]: row for row in summary["positions"]}
    assert rows["510300"]["weight"] == pytest.approx(300_000.0 / 910_000.0, abs=1e-6)
    assert rows["510500"]["weight"] == pytest.approx(360_000.0 / 910_000.0, abs=1e-6)
    assert sum(row["weight"] for row in summary["positions"]) + summary["cash_weight"] == pytest.approx(
        1.0, abs=1e-5
    )


def test_render_and_write_report(tmp_path):
    summary = account_summary(_account(), _holdings(), _panel(), pd.Timestamp("2026-02-02"))
    text = render_summary(summary)
    assert "demo · 2026-02-02" in text
    assert "持仓快照日：2026-02-02" in text
    assert "30,000" in text or "30000" in text
    path = write_report(tmp_path / "reports" / "2026-02-02.md", summary)
    assert path.exists()
    assert path.read_text(encoding="utf-8") == text


def test_account_summary_uses_last_price_on_or_before_as_of():
    panel = pd.DataFrame(
        {"510300": [9.0, 10.0], "510500": [19.0, 20.0]},
        index=pd.DatetimeIndex(["2026-01-30", "2026-02-02"]),
    )
    summary = account_summary(_account(), _holdings(), panel, pd.Timestamp("2026-02-03"))
    rows = {row["symbol"]: row for row in summary["positions"]}
    assert rows["510300"]["price"] == pytest.approx(10.0)


def test_account_summary_empty_positions():
    holdings = make_holdings("2026-02-02", 100_000.0, {})
    summary = account_summary(_account(), holdings, _panel(), pd.Timestamp("2026-02-02"))
    assert summary["equity"] == pytest.approx(100_000.0)
    assert summary["cash_weight"] == pytest.approx(1.0)
    assert summary["positions"][0]["weight"] == pytest.approx(0.0)
