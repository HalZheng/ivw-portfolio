"""Engine invariants: golden weights, costs, lots, cash floor, metrics and schedule."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import pandas as pd
import pytest
from helpers_backtest import empty_actions, make_config, price_panel
from helpers_db import database

from ivw.backtest import (
    _curve_metrics,
    _signal_dates,
    _target_weights,
    load_backtest_data,
    run_backtest,
    write_backtest_outputs,
)
from ivw.data import prepare_market_data, return_window
from ivw.errors import InvVolError
from ivw.scoring import V4_RUBRIC, V4_SMOOTH_WEIGHT, scorecard_v4
from ivw.strategy import weights_from_vol


def test_cash_yield_covers_weekend_before_first_trade(tmp_path):
    close, open_ = price_panel()
    config = replace(make_config(start="2026-01-09", end="2026-01-12"), cash_yield=.015)
    result = run_backtest(config, close, open_, empty_actions(), "test")
    expected = config.initial_cash * (1.015 ** (3 / 365) - 1)
    assert result.final_state["cash_interest"] == pytest.approx(expected, abs=.005)
    assert result.equity.iloc[-1] == pytest.approx(config.initial_cash + expected)
    write_backtest_outputs(tmp_path, config, result)
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "不足 756" in report and "表现评分 v4" in report and "v4 得分" in report
    assert result.metrics["scorecard_v4"]["total"] is None
    assert "scorecard_v2" not in result.metrics and "scorecard_v3" not in result.metrics


def test_v4_includes_entry_loss_and_distinguishes_high_turnover_and_fill_count():
    curve = pd.Series([92.] * 756)
    metrics = dict(cagr=0, max_drawdown=-.08, sharpe=0, annual_turnover=2)
    baseline = scorecard_v4(curve, 100, metrics, 10)
    assert baseline["version"] == "v4"
    assert baseline["total"] is not None
    assert baseline["values"]["es_1"] == pytest.approx(-.08 / 8)
    more = {**metrics, "annual_turnover": 3}
    assert scorecard_v4(curve, 100, more, 10)["total"] < baseline["total"]
    assert scorecard_v4(curve, 100, metrics, 100)["total"] < baseline["total"]
    assert "es_5" not in baseline["values"] and "mean_drawdown" not in baseline["values"]


def test_v4_weights_cagr_linearly_and_keeps_lighter_path_penalties():
    assert sum(w for w, _, _ in V4_RUBRIC.values()) + 2 * V4_SMOOTH_WEIGHT == 100
    for cagr, expected in ((0.0, 0.0), (.12, 32.0), (.15, 40.0), (.25, 40.0)):
        curve = pd.Series([100 * (1 + cagr) ** (i / 252) for i in range(1, 757)])
        metrics = dict(cagr=cagr, max_drawdown=0, sharpe=3, annual_turnover=0)
        card = scorecard_v4(curve, 100, metrics, 0)
        assert card["points"]["cagr"] == pytest.approx(expected, abs=.01)

    metrics = dict(cagr=.12, max_drawdown=-.10, sharpe=1.0, annual_turnover=1.0)
    curve = pd.Series([100 * 1.12 ** (i / 252) for i in range(1, 757)])
    card = scorecard_v4(curve, 100, metrics, 0)
    assert card["points"]["cagr"] == 32.0
    assert card["points"]["sharpe"] == 7.5
    assert card["points"]["max_drawdown"] == 7.5
    assert card["points"]["es_1"] == 5.0
    assert card["points"]["worst_year"] == 5.0
    assert card["points"]["worst_three_year_cagr"] == 5.0
    assert card["points"]["longest_underwater"] == 5.0
    assert card["points"]["annual_turnover"] == 2.5
    assert card["points"]["execution_drag"] == pytest.approx(5 / 1.2, abs=.01)
    assert card["total"] == pytest.approx(73.67, abs=.02)


def test_v4_scorecard_includes_first_loss_and_unfinished_drawdown():
    metrics = dict(cagr=0, max_drawdown=-.2, sharpe=0, annual_turnover=2)
    curve = pd.Series([80.] * 252 + [100.] + [90.] * 503)
    assert scorecard_v4(curve.iloc[:-1], 100, metrics, 0)["total"] is None
    card = scorecard_v4(curve, 100, metrics, 0)
    assert card["values"]["longest_underwater"] == 503
    assert card["values"]["worst_year"] == pytest.approx(-.2)
    assert card["values"]["worst_three_year_cagr"] == pytest.approx(.9 ** (1/3) - 1)
    assert card["points"]["worst_year"] == 0


def test_research_buy_block_is_signal_dated_and_allows_later_purchases():
    close, open_ = price_panel()
    cfg = make_config()
    result = run_backtest(cfg, close, open_, empty_actions(), "test",
                          research_buy_blocks={pd.Timestamp("2025-12-31"): {"B"}})
    buys = result.trades.query("symbol == 'B' and side == 'BUY'")
    assert not buys.empty
    assert buys.signal_date.min() > "2025-12-31"
    assert "2025-12-31" in result.trades.signal_date.values


def test_research_delayed_buy_executes_later_at_original_weight():
    close, open_ = price_panel()
    cfg = make_config()
    result = run_backtest(cfg, close, open_, empty_actions(), "test",
                          research_delayed_buys={pd.Timestamp("2025-12-31"): {"B": 2}})
    first = result.trades[result.trades.signal_date == "2025-12-31"]
    assert list(first.symbol) == ["A", "B"]
    assert first.iloc[0].date == "2026-01-05"
    expected_day = close.index[close.index.get_loc(pd.Timestamp("2026-01-05")) + 2]
    assert first.iloc[1].date == expected_day.strftime("%Y-%m-%d")
    assert first.iloc[1].target_weight == pytest.approx(0.36, abs=1e-6)


def test_research_delayed_sell_executes_later():
    close, open_ = price_panel()
    cfg = make_config()
    result = run_backtest(cfg, close, open_, empty_actions(), "test",
                          research_delayed_sells={pd.Timestamp("2026-01-30"): {"A": 2}})
    sells = result.trades[result.trades.signal_date == "2026-01-30"]
    assert list(sells.side) == ["SELL"]
    assert sells.iloc[0].date == "2026-02-04"
    assert result.trades[result.trades.date == "2026-02-02"].empty


def _conditional_panels(close, open_):
    import numpy as np

    high = pd.DataFrame(np.maximum(close.to_numpy(), open_.to_numpy()) * 1.02,
                        index=close.index, columns=close.columns).round(3)
    low = pd.DataFrame(np.minimum(close.to_numpy(), open_.to_numpy()) * 0.98,
                       index=close.index, columns=close.columns).round(3)
    return high, low


def test_research_conditional_buy_limit_fills_at_limit():
    close, open_ = price_panel()
    cfg = make_config()
    high, low = _conditional_panels(close, open_)
    spec = {pd.Timestamp("2025-12-31"): {"B": {"side": "BUY", "offset": 0.01, "valid": 3,
                                                "reference": "open", "fallback": "expire"}}}
    result = run_backtest(cfg, close, open_, empty_actions(), "test",
                          research_conditional_orders=spec, high=high, low=low)
    buy = result.trades.query("signal_date == '2025-12-31' and symbol == 'B'").iloc[0]
    assert buy.date == "2026-01-05"
    assert buy.price == pytest.approx(round(open_.loc["2026-01-05", "B"] * 0.99, 3), abs=1e-3)


def test_research_conditional_buy_expires_or_falls_back_to_market():
    close, open_ = price_panel()
    cfg = make_config()
    high, low = _conditional_panels(close, open_)
    expired = run_backtest(cfg, close, open_, empty_actions(), "test",
                           research_conditional_orders={pd.Timestamp("2025-12-31"): {
                               "B": {"side": "BUY", "offset": 0.09, "valid": 2,
                                     "reference": "open", "fallback": "expire"}}},
                           high=high, low=low)
    assert expired.trades.query("signal_date == '2025-12-31' and symbol == 'B'").empty
    fallback = run_backtest(cfg, close, open_, empty_actions(), "test",
                            research_conditional_orders={pd.Timestamp("2025-12-31"): {
                                "B": {"side": "BUY", "offset": 0.09, "valid": 2,
                                      "reference": "open", "fallback": "market"}}},
                            high=high, low=low)
    buy = fallback.trades.query("signal_date == '2025-12-31' and symbol == 'B'").iloc[0]
    assert buy.date == "2026-01-07"
    assert buy.price == pytest.approx(round(open_.loc["2026-01-07", "B"], 3), abs=1e-3)


def test_research_conditional_sell_limit_fills_at_limit():
    close, open_ = price_panel()
    cfg = make_config()
    high, low = _conditional_panels(close, open_)
    spec = {pd.Timestamp("2026-01-30"): {"A": {"side": "SELL", "offset": 0.005, "valid": 3,
                                                "reference": "signal_close", "fallback": "expire"}}}
    result = run_backtest(cfg, close, open_, empty_actions(), "test",
                          research_conditional_orders=spec, high=high, low=low)
    sell = result.trades.query("signal_date == '2026-01-30' and symbol == 'A'").iloc[0]
    assert sell.side == "SELL"
    assert sell.date == "2026-02-02"
    assert sell.price == pytest.approx(round(close.loc["2026-01-30", "A"] * 1.005, 3), abs=1e-3)


def test_score_caps_at_100():
    metrics = dict(cagr=.25, max_drawdown=0, sharpe=3, annual_turnover=0)
    curve = pd.Series([100 * 1.25 ** (i / 252) for i in range(1, 757)])
    assert scorecard_v4(curve, 100, metrics, 0)["total"] == 100


def test_targets_match_weights_from_vol():
    close, _ = price_panel()
    config = make_config()
    signal = pd.Timestamp("2026-01-30")
    targets = _target_weights(config, close, empty_actions(), signal)
    market = prepare_market_data(close, empty_actions(), config.universe, signal)
    _, annualized = return_window(market, config.universe, signal, config.strategy.lookback)
    expected = weights_from_vol(annualized, config.strategy.max_weight, config.strategy.target_cash_weight)
    assert targets == pytest.approx(expected)
    assert sum(targets.values()) == pytest.approx(1.0)
    assert max(targets[symbol] for symbol in config.universe) <= config.strategy.max_weight * (
        1.0 - config.strategy.target_cash_weight
    ) + 1e-9


def test_cost_identity_holds():
    close, open_ = price_panel()
    config = make_config()
    result = run_backtest(config, close, open_, empty_actions(), "test")
    state = result.final_state
    identity = config.initial_cash + state["realized_pnl"] + state["unrealized_pnl"] + state["dividends"]
    assert identity == pytest.approx(state["equity"], abs=0.05)
    assert result.equity.iloc[-1] == pytest.approx(state["equity"], abs=0.01)
    assert result.metrics["total_return"] == pytest.approx(
        result.equity.iloc[-1] / config.initial_cash - 1.0,
        abs=1e-6,
    )
    assert result.metrics["annual_returns"][0]["return"] == pytest.approx(
        result.equity[result.equity.index.year == result.equity.index[0].year].iloc[-1]
        / config.initial_cash
        - 1.0,
        abs=1e-6,
    )
    assert state["fees"] > 0


def test_cost_identity_with_dividend():
    close, open_ = price_panel()
    actions = pd.DataFrame([
        {
            "symbol": "B",
            "ex_date": pd.Timestamp("2026-02-02"),
            "record_date": None,
            "pay_date": None,
            "type": "cash_dividend",
            "cash_per_share": 0.05,
            "ratio": None,
            "source": "test",
        }
    ])
    config = make_config()
    result = run_backtest(config, close, open_, actions, "test")
    state = result.final_state
    assert state["dividends"] > 0
    identity = config.initial_cash + state["realized_pnl"] + state["unrealized_pnl"] + state["dividends"]
    assert identity == pytest.approx(state["equity"], abs=0.05)


def test_lots_and_cash_floor():
    close, open_ = price_panel()
    config = make_config()
    result = run_backtest(config, close, open_, empty_actions(), "test")
    assert not result.trades.empty
    assert (result.trades["shares"] % config.execution.lot == 0).all()
    assert (result.executions["cash_weight_after"] >= config.strategy.min_cash_ratio - 1e-6).all()
    assert (result.weights["CASH"] >= -1e-12).all()


def test_execution_uses_next_open():
    close, open_ = price_panel()
    execution_day = pd.Timestamp("2026-01-05")
    open_ = open_.copy()
    open_.loc[execution_day, "A"] = 9.876
    config = make_config()
    result = run_backtest(config, close, open_, empty_actions(), "test")
    first = result.trades[result.trades["date"] == execution_day.strftime("%Y-%m-%d")]
    trade = first[first["symbol"] == "A"].iloc[0]
    assert trade["price"] == pytest.approx(9.876)


def test_execution_next_close_uses_next_session_close():
    close, open_ = price_panel()
    execution_day = pd.Timestamp("2026-01-05")
    close = close.copy()
    close.loc[execution_day, "A"] = 9.876
    open_ = open_.copy()
    open_.loc[execution_day, "A"] = 8.765
    config = make_config(execute="next_close")
    result = run_backtest(config, close, open_, empty_actions(), "test")
    first = result.trades[result.trades["date"] == execution_day.strftime("%Y-%m-%d")]
    trade = first[first["symbol"] == "A"].iloc[0]
    assert trade["price"] == pytest.approx(9.876)
    assert not any("EXECUTION_MODE" in warning for warning in result.warnings)


def test_next_close_rejects_next_open_only_research_experiments():
    from ivw.errors import InvVolError

    close, open_ = price_panel()
    config = make_config(execute="next_close")
    with pytest.raises(InvVolError) as error:
        run_backtest(config, close, open_, empty_actions(), "test", execution_delay=1)
    assert error.value.code == "CONFIG_INVALID"


def test_slippage_applies_to_both_sides():
    close, open_ = price_panel()
    execution_day = pd.Timestamp("2026-01-05")
    open_ = open_.copy()
    open_.loc[execution_day, "A"] = 10.0
    config = make_config(slippage_bps=10.0)
    result = run_backtest(config, close, open_, empty_actions(), "test")
    first = result.trades[result.trades["date"] == execution_day.strftime("%Y-%m-%d")]
    buy = first[first["symbol"] == "A"].iloc[0]
    assert buy["price"] == pytest.approx(10.0 * 1.001)


def test_close_mode_executes_at_signal_close():
    close, open_ = price_panel()
    signal = pd.Timestamp("2026-01-30")
    close = close.copy()
    close.loc[signal, "A"] = 12.345
    config = make_config(execute="close")
    result = run_backtest(config, close, open_, empty_actions(), "test")
    trade = result.trades[
        (result.trades["date"] == signal.strftime("%Y-%m-%d")) & (result.trades["symbol"] == "A")
    ]
    assert not trade.empty
    assert trade["price"].tolist() == pytest.approx([12.345])
    assert any("EXECUTION_MODE close" in warning for warning in result.warnings)


def test_signal_dates_are_month_ends():
    close, _ = price_panel()
    config = make_config()
    signals = _signal_dates(config, close.index)
    assert signals == [
        pd.Timestamp("2025-12-31"),
        pd.Timestamp("2026-01-30"),
        pd.Timestamp("2026-02-27"),
        pd.Timestamp("2026-03-31"),
        pd.Timestamp("2026-04-30"),
    ]


def test_missing_signal_bar_fails_closed():
    close, _ = price_panel()
    panel = close.drop(pd.Timestamp("2026-03-31"))
    config = make_config()
    with pytest.raises(InvVolError) as error:
        _signal_dates(config, panel.index)
    assert error.value.code == "DATA_MISSING_SIGNAL"


def test_non_session_start_fails():
    import yaml

    from ivw.backtest import load_backtest_config

    raw = {
        "universe": ["A", "B"],
        "strategy": {"lookback": 20, "max_weight": 0.6, "target_cash_weight": 0.1},
        "schedule": {"unit": "month", "anchor": "last", "execute": "next_open"},
        "execution": {"lot": 100},
        "fees": {"bps": 5, "min": 5},
        "backtest": {"start": "2026-08-01", "end": "2026-08-31", "initial_cash": 100000},
    }
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "config.yaml"
        path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        with pytest.raises(InvVolError) as error:
            load_backtest_config(path)
    assert error.value.code == "NOT_SESSION"


def test_load_backtest_config_accepts_latest_end():
    import tempfile
    from pathlib import Path

    import yaml

    from ivw.backtest import load_backtest_config

    raw = {
        "universe": ["A", "B"],
        "strategy": {"lookback": 20, "max_weight": 0.6, "target_cash_weight": 0.1},
        "schedule": {"unit": "month", "anchor": "last", "execute": "next_open"},
        "execution": {"lot": 100},
        "fees": {"bps": 5, "min": 5},
        "backtest": {"start": "2026-08-03", "end": "latest", "initial_cash": 100000},
    }
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "config.yaml"
        path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        config = load_backtest_config(path)

    assert config.end_latest is True
    assert config.end == config.start


def test_load_backtest_config_accepts_bond_strategy_types(tmp_path):
    import yaml

    from ivw.backtest import load_backtest_config

    raw = {
        "universe": ["A", "B", "C"],
        "strategy": {
            "type": "target_vol", "bond": "A", "target_vol": 0.06, "bond_step": 0.1,
            "lookback": 20, "max_weight": 0.5, "target_cash_weight": 0.1,
        },
        "schedule": {"unit": "month", "anchor": "last", "execute": "next_open"},
        "execution": {"lot": 100},
        "fees": {"bps": 5, "min": 5},
        "backtest": {"start": "2026-08-03", "end": "2026-08-31", "initial_cash": 100000},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    config = load_backtest_config(path)
    assert config.strategy.type == "target_vol"
    assert config.strategy.bond == "A"
    assert config.strategy.target_vol == pytest.approx(0.06)


def test_curve_metrics_hand_computed():
    equity = pd.Series(
        [100.0, 120.0, 90.0, 110.0],
        index=pd.date_range("2026-01-05", periods=4, freq="B"),
    )
    metrics = _curve_metrics(equity, 0.0)
    returns = equity.pct_change().dropna()
    assert metrics["total_return"] == pytest.approx(0.10)
    assert metrics["max_drawdown"] == pytest.approx(-0.25)
    assert metrics["cagr"] == pytest.approx((110.0 / 100.0) ** (252 / 3) - 1.0)
    assert metrics["sharpe"] == pytest.approx(
        returns.mean() / returns.std(ddof=1) * math.sqrt(252)
    )


def test_split_on_missing_ex_date_is_still_applied():
    from ivw.data import build_total_return

    index = pd.DatetimeIndex(["2022-01-12", "2022-01-14"])
    panel = pd.DataFrame({"A": [5.0, 1.0]}, index=index)
    actions = pd.DataFrame([
        {
            "symbol": "A",
            "ex_date": pd.Timestamp("2022-01-13"),
            "type": "split",
            "cash_per_share": None,
            "ratio": 5.0,
        }
    ])
    total = build_total_return(panel, actions)
    returns = total["A"].pct_change().dropna()
    assert abs(float(returns.iloc[0])) < 0.01


def test_curve_metrics_include_initial_cash_and_first_day():
    equity = pd.Series(
        [90.0, 99.0],
        index=pd.date_range("2026-01-05", periods=2, freq="B"),
    )

    metrics = _curve_metrics(equity, 0.0, initial_value=100.0)

    assert metrics["total_return"] == pytest.approx(-0.01)
    assert metrics["max_drawdown"] == pytest.approx(-0.10)
    assert metrics["cagr"] == pytest.approx((99.0 / 100.0) ** (252 / 2) - 1.0)
    returns = pd.Series([90.0 / 100.0 - 1.0, 99.0 / 90.0 - 1.0])
    assert metrics["annual_volatility"] == pytest.approx(
        returns.std(ddof=1) * math.sqrt(252),
    )


def test_floor_shares_is_not_an_amount_conversion():
    from ivw.execution import floor_lot, floor_shares

    assert floor_shares(8600, 100) == 8600
    assert floor_shares(8650, 100) == 8600
    # The amount-based helper would turn 8600 shares into 5400 at price 1.592.
    assert floor_lot(8600, 1.592, 100) == 5400


def test_sells_reach_target_within_one_lot():
    close, open_ = price_panel()
    config = make_config()
    result = run_backtest(config, close, open_, empty_actions(), "test")
    sells = result.trades[result.trades["side"] == "SELL"]
    assert not sells.empty
    positions: dict[str, int] = {}
    for _, row in result.trades.iterrows():
        sign = 1 if row["side"] == "BUY" else -1
        positions[row["symbol"]] = positions.get(row["symbol"], 0) + sign * int(row["shares"])
        if row["side"] != "SELL":
            continue
        execution = result.executions[result.executions["date"] == row["date"]].iloc[0]
        open_price = float(open_.loc[pd.Timestamp(row["date"]), row["symbol"]])
        target_shares = math.floor(
            row["target_weight"] * execution["equity_open"] / (open_price * config.execution.lot) + 1e-9
        ) * config.execution.lot
        assert abs(positions[row["symbol"]] - target_shares) < config.execution.lot


def test_max_order_pct_caps_each_buy():
    close, open_ = price_panel()
    config = make_config(max_order_pct=0.10)
    result = run_backtest(config, close, open_, empty_actions(), "test")
    assert any("MAX_ORDER_CAP" in warning for warning in result.warnings)
    merged = result.trades.merge(result.executions[["date", "equity_open"]], on="date")
    assert (merged["amount"] <= merged["equity_open"] * 0.10 + 1e-6).all()


def test_min_trade_can_skip_all_buys():
    close, open_ = price_panel()
    config = make_config(min_trade=0.60)
    result = run_backtest(config, close, open_, empty_actions(), "test")
    assert result.trades.empty
    assert result.weights["CASH"].iloc[-1] == pytest.approx(1.0)


def test_warmup_skips_until_sixty_returns_are_available():
    close, open_ = price_panel()
    config = make_config(start="2026-01-05", lookback=60)
    result = run_backtest(config, close, open_, empty_actions(), "test")
    assert any("WARMUP_SKIP" in warning for warning in result.warnings)
    assert result.trades["date"].min() == "2026-04-01"


def test_missing_open_price_fails_closed():
    from ivw.errors import InvVolError

    close, open_ = price_panel()
    open_ = open_.copy()
    open_.loc[pd.Timestamp("2026-01-05"), "A"] = float("nan")
    with pytest.raises(InvVolError) as error:
        run_backtest(make_config(), close, open_, empty_actions(), "test")
    assert error.value.code == "DATA_MISSING"


def test_outputs_written(tmp_path):
    close, open_ = price_panel()
    config = make_config()
    result = run_backtest(config, close, open_, empty_actions(), "test")
    write_backtest_outputs(tmp_path, config, result)
    for name in ("summary.json", "equity.csv", "weights.csv", "trades.csv", "report.md"):
        assert (tmp_path / name).exists()


def test_cash_dividend_on_missing_ex_date_is_applied():
    from ivw.data import build_total_return

    index = pd.DatetimeIndex(["2026-01-12", "2026-01-14"])
    panel = pd.DataFrame({"A": [10.0, 9.5]}, index=index)
    actions = pd.DataFrame([
        {
            "symbol": "A",
            "ex_date": pd.Timestamp("2026-01-13"),
            "type": "cash_dividend",
            "cash_per_share": 0.5,
            "ratio": None,
        }
    ])
    total = build_total_return(panel, actions)
    returns = total["A"].pct_change().dropna()
    assert abs(float(returns.iloc[0])) < 1e-9


def test_snapshot_source_loads_bars_and_dropped_warnings(tmp_path):
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    rows = [
        {
            "date": day, "symbol": symbol, "open": price, "high": price,
            "low": price, "close": price, "volume": 1, "amount": 1,
        }
        for day in ("2026-01-05", "2026-01-06")
        for symbol, price in (("A", 10.0), ("B", 20.0))
    ]
    pd.DataFrame(rows).to_csv(snapshot / "bars.csv", index=False)
    (snapshot / "meta.json").write_text(
        json.dumps({"snapshot_id": "test-snap", "dropped_sessions": ["2026-01-04"]}),
        encoding="utf-8",
    )
    pd.DataFrame(
        columns=["symbol", "ex_date", "record_date", "pay_date", "type", "cash_per_share", "ratio", "source"]
    ).to_csv(snapshot / "actions.csv", index=False)
    config = replace(make_config(), source="snapshot", snapshot_dir="snap")
    close, _, _, fingerprint, warnings = load_backtest_data(config, tmp_path)
    assert list(close.columns) == ["A", "B"]
    assert len(close) == 2
    assert fingerprint == "test-snap"
    assert any("DROPPED_SESSION 2026-01-04" in warning for warning in warnings)


def test_db_source_loads_bars(tmp_path):
    from ivw.market import create_schema

    (tmp_path / "data").mkdir()
    db_path = tmp_path / "data" / "market.db"
    create_schema(db_path)
    with database(db_path) as connection:
        for day in ("2026-01-05", "2026-01-06"):
            for symbol, price in (("A", 10.0), ("B", 20.0)):
                connection.execute(
                    "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (symbol, day, price, price, price, price, 1, 1, "test", "now"),
                )
    config = replace(make_config(), source="db", db="data/market.db")
    close, open_, _, _, warnings = load_backtest_data(config, tmp_path)
    assert list(close.columns) == ["A", "B"]
    assert len(close) == 2
    assert open_.loc[pd.Timestamp("2026-01-05"), "A"] == pytest.approx(10.0)
    assert warnings == []


def test_db_source_missing_sessions_requires_explicit_policy(tmp_path):
    from ivw.market import create_schema

    (tmp_path / "data").mkdir()
    db_path = tmp_path / "data" / "market.db"
    create_schema(db_path)
    with database(db_path) as connection:
        for symbol, values in (("A", [10.0, None, 12.0]), ("B", [20.0, 21.0, 22.0])):
            for day, price in zip(("2026-01-05", "2026-01-06", "2026-01-07"), values, strict=True):
                connection.execute(
                    "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (symbol, day, price, price, price, price, 1, 1, "test", "now"),
                )
    config = replace(make_config(), source="db", db="data/market.db")

    with pytest.raises(InvVolError) as error:
        load_backtest_data(config, tmp_path)
    assert error.value.code == "DATA_GAPS"

    close, _, _, _, warnings = load_backtest_data(
        replace(config, missing_sessions="drop"),
        tmp_path,
    )
    assert len(close) == 2
    assert warnings == ["DROPPED_SESSION 2026-01-06: universe bar missing"]


def test_benchmark_comparison():
    close, open_ = price_panel()
    config = make_config(benchmark="A")
    result = run_backtest(config, close, open_, empty_actions(), "test")
    assert result.benchmark is not None
    assert result.benchmark["symbol"] == "A"
    assert "cagr" in result.benchmark and "max_drawdown" in result.benchmark
    assert result.benchmark["return_basis"] == "raw_close_price"
    assert result.benchmark["price_return"]["return_basis"] == "raw_close_price"
    assert result.benchmark["cagr"] == pytest.approx(result.benchmark["price_return"]["cagr"])

    missing = run_backtest(make_config(benchmark="ZZZ"), close, open_, empty_actions(), "test")
    assert missing.benchmark == {"symbol": "ZZZ", "warning": "benchmark not in price panel"}


def test_benchmark_uses_total_return_and_reports_price_return():
    close, open_ = price_panel()
    ex_date = pd.Timestamp("2026-02-02")
    actions = pd.DataFrame([{
        "symbol": "A", "ex_date": ex_date, "record_date": None, "pay_date": None,
        "type": "cash_dividend", "cash_per_share": 0.5, "ratio": None, "source": "test",
    }])
    config = make_config(benchmark="A")
    result = run_backtest(config, close, open_, actions, "test")

    assert result.benchmark["return_basis"] == "total_return"
    assert result.benchmark["cagr"] > result.benchmark["price_return"]["cagr"]
    sessions = close.index[(close.index >= config.start) & (close.index <= config.end)]
    assert result.benchmark["price_return"]["cagr"] == pytest.approx(
        float(close.loc[sessions[-1], "A"] / close.loc[sessions[0], "A"]) ** (252 / len(sessions)) - 1,
        abs=1e-6,
    )


def test_empty_actions_warning_is_recorded(tmp_path):
    close, open_ = price_panel()
    result = run_backtest(make_config(), close, open_, empty_actions(), "test")
    assert any("NO_CORPORATE_ACTIONS[A]" in warning for warning in result.warnings)
    assert any("NO_CORPORATE_ACTIONS[B]" in warning for warning in result.warnings)
    write_backtest_outputs(tmp_path, make_config(), result)
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "NO_CORPORATE_ACTIONS[A]" in report


def test_corporate_actions_warn_only_for_symbols_without_events(tmp_path):
    close, open_ = price_panel()
    actions = pd.DataFrame([{
        "symbol": "A", "ex_date": pd.Timestamp("2026-02-02"), "record_date": None,
        "pay_date": None, "type": "cash_dividend", "cash_per_share": 0.5, "ratio": None,
        "source": "test",
    }])
    result = run_backtest(make_config(), close, open_, actions, "test")
    assert not any("[A]" in warning for warning in result.warnings)
    assert any("NO_CORPORATE_ACTIONS[B]" in warning for warning in result.warnings)
    write_backtest_outputs(tmp_path, make_config(), result)
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "NO_CORPORATE_ACTIONS[B]" in report and "NO_CORPORATE_ACTIONS[A]" not in report


def test_turnover_and_exposure_reported():
    close, open_ = price_panel()
    config = make_config()
    result = run_backtest(config, close, open_, empty_actions(), "test")
    assert result.metrics["average_risky_exposure"] == pytest.approx(1.0 - 0.10, abs=0.02)
    assert result.metrics["annual_turnover"] > 0
    assert result.metrics["years"] == pytest.approx(len(result.equity) / 252, abs=1e-4)


def test_db_source_loads_benchmark_actions_and_hashes_full_history(tmp_path):
    from ivw.market import create_schema

    (tmp_path / "data").mkdir()
    db_path = tmp_path / "data" / "market.db"
    create_schema(db_path)
    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    with database(db_path) as connection:
        for day in days:
            for symbol, price in (("A", 10.0), ("B", 20.0), ("C", 30.0)):
                connection.execute(
                    "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (symbol, day, price, price, price, price, 1, 1, "test", "now"),
                )
        connection.execute(
            "INSERT INTO actions(symbol,event_type,ex_date,record_date,pay_date,cash_per_share,ratio,source) "
            "VALUES ('C','cash_dividend','2026-01-06','','',1.0,NULL,'manual')"
        )
    config = replace(make_config(benchmark="C"), source="db", db="data/market.db")
    _close, _open, actions, first_fp, _warnings = load_backtest_data(config, tmp_path)
    assert set(actions["symbol"]) == {"C"}

    with database(db_path) as connection:
        connection.execute("UPDATE bars SET close=10.5, open=10.5 WHERE symbol='A' AND date='2026-01-05'")
    _close, _open, _actions, second_fp, _warnings = load_backtest_data(config, tmp_path)
    assert second_fp != first_fp


def test_permanent_warmup_shortage_refuses_all_cash_backtest():
    close, open_ = price_panel(end="2026-01-30")
    config = make_config(start="2026-01-05", end="2026-01-30", lookback=60)
    with pytest.raises(InvVolError) as error:
        run_backtest(config, close, open_, empty_actions(), "test")
    assert error.value.code == "INSUFFICIENT_HISTORY"
    assert "all-cash" in error.value.message
