"""No-lookahead guarantees for signal computation and execution."""

from __future__ import annotations

import pandas as pd
import pytest
from helpers_backtest import empty_actions, make_config, price_panel

from ivw.backtest import _target_weights, run_backtest

SIGNAL = pd.Timestamp("2026-01-30")


def test_targets_do_not_change_when_future_prices_jump():
    close, _ = price_panel()
    config = make_config()
    base = _target_weights(config, close, empty_actions(), SIGNAL)

    shocked = close.copy()
    shocked.loc[shocked.index > SIGNAL, :] = shocked.loc[shocked.index > SIGNAL, :] * 5.0
    after = _target_weights(config, shocked, empty_actions(), SIGNAL)
    assert after == pytest.approx(base)


def test_targets_identical_when_panel_truncated_at_signal():
    close, _ = price_panel()
    config = make_config()
    base = _target_weights(config, close, empty_actions(), SIGNAL)
    truncated = close.loc[:SIGNAL]
    after = _target_weights(config, truncated, empty_actions(), SIGNAL)
    assert after == pytest.approx(base)


def test_future_closes_do_not_change_past_trades():
    close, open_ = price_panel()
    config = make_config()
    base = run_backtest(config, close, open_, empty_actions(), "test")

    shocked = close.copy()
    shocked.loc[shocked.index > SIGNAL, :] = shocked.loc[shocked.index > SIGNAL, :] * 5.0
    after = run_backtest(config, shocked, open_, empty_actions(), "test")

    cutoff = SIGNAL.strftime("%Y-%m-%d")
    past_base = base.trades[base.trades["signal_date"] <= cutoff].reset_index(drop=True)
    past_after = after.trades[after.trades["signal_date"] <= cutoff].reset_index(drop=True)
    pd.testing.assert_frame_equal(past_base, past_after)


def test_equity_before_execution_is_unchanged_by_future_shock():
    close, open_ = price_panel()
    config = make_config()
    base = run_backtest(config, close, open_, empty_actions(), "test")

    shocked = close.copy()
    shocked.loc[shocked.index > SIGNAL, :] = shocked.loc[shocked.index > SIGNAL, :] * 5.0
    after = run_backtest(config, shocked, open_, empty_actions(), "test")

    assert base.equity.loc[:SIGNAL].equals(after.equity.loc[:SIGNAL])
    # Equity after the signal must differ, otherwise the shock never entered the engine.
    assert not base.equity.equals(after.equity)
