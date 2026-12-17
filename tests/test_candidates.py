import json
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from helpers_backtest import empty_actions, sessions

from ivw.backtest import _target_weights, load_backtest_config, run_backtest, with_preset
from ivw.cli import main
from ivw.config import load_strategy_spec
from ivw.data import sha256_file
from ivw.errors import InvVolError
from ivw.observe import CANDIDATES, observe
from ivw.strategy import compute_targets, weights_from_vol

ROOT = Path(__file__).resolve().parents[1]


def prices():
    index = sessions("2025-01-02", "2026-12-31")
    rng = np.random.default_rng(101)
    returns = rng.normal(0, [.001, .015, .017, .013, .012], size=(len(index), 5))
    return pd.DataFrame(10 * np.cumprod(1 + returns, axis=0), index=index,
                        columns=["511270", "515100", "518880", "513100", "159985"])


@pytest.mark.parametrize("preset", CANDIDATES)
def test_candidate_matches_backtest_and_ignores_future(preset):
    panel = prices()
    stamp = pd.Timestamp("2026-01-30")
    spec = load_strategy_spec(ROOT, preset)
    cfg = with_preset(load_backtest_config(ROOT / "config/backtest.yaml"), ROOT, preset)
    frozen = compute_targets(spec, panel.loc[:stamp], empty_actions(), stamp)
    panel.loc[panel.index > stamp] *= .2
    assert _target_weights(cfg, panel, empty_actions(), stamp) == pytest.approx(frozen.weights)
    assert sum(frozen.weights.values()) == pytest.approx(1)
    assert frozen.weights["CASH"] == .1
    assert max(frozen.weights.values()) <= .4500001


def test_dynamic_cap_replays_previous_limits():
    panel = prices()
    spec = load_strategy_spec(ROOT, "adaptive-4")
    spec = replace(spec, strategy=replace(spec.strategy, target_vol=.001))
    day = pd.Timestamp("2026-01-30")
    panel = panel.loc[:day]
    with pytest.raises(InvVolError, match="INSUFFICIENT_HISTORY"):
        compute_targets(spec, panel.tail(61), empty_actions(), day)
    assert compute_targets(spec, panel, empty_actions(), day).weights["511270"] == pytest.approx(.45)


def test_fusion_combines_only_the_bond_target():
    panel = prices()
    day = pd.Timestamp("2026-01-30")
    spec = load_strategy_spec(ROOT, "fusion-4")
    adaptive = load_strategy_spec(ROOT, "adaptive-4")
    bond = spec.strategy.bond
    closes = panel.loc[:day, list(spec.universe)]
    with pytest.raises(InvVolError, match="121 closes"):
        compute_targets(spec, closes.tail(120), empty_actions(), day)

    returns = closes.pct_change()
    vol60 = returns.tail(60).std()
    ewma = returns.ewm(halflife=40).std().iloc[-1]
    score = (closes.iloc[-1] / closes.iloc[-121] - 1) / (vol60 * np.sqrt(120))
    anchor_vol = ewma * (1 + .2 * np.tanh(score))
    anchor_vol[bond] *= 4
    anchor_bond = weights_from_vol(anchor_vol, .5, .1)[bond]
    adaptive_bond = compute_targets(adaptive, closes, empty_actions(), day).weights[bond]
    actual = compute_targets(spec, closes, empty_actions(), day).weights
    assert actual[bond] == pytest.approx(.75 * anchor_bond + .25 * adaptive_bond)

    rating = ((closes.iloc[-1] / closes.iloc[-61] - 1) / (vol60 * np.sqrt(60))).drop(bond)
    expected = (ewma.drop(bond) * (1 + .2 * np.tanh(rating - rating.median()))) ** -1.5
    expected = expected / expected.sum() * (.9 - actual[bond])
    assert max(expected) < .45  # This fixture exercises the uncapped relative allocation.
    assert {symbol: actual[symbol] for symbol in expected.index} == pytest.approx(expected.to_dict())


def test_fusion_snapshot_requests_longer_history(monkeypatch):
    requests = []

    def snapshot_request(*args, sessions, **kwargs):
        requests.append(sessions)
        return {}

    monkeypatch.setattr("ivw.cli.write_snapshot", snapshot_request)
    args = ["--root", str(ROOT), "data", "snapshot", "--as-of", "2026-01-30", "--preset"]
    assert main([*args, "c0-270"]) == 0
    assert main([*args, "fusion-4"]) == 0
    assert main([*args, "fusion-4", "--sessions", "600"]) == 0
    assert requests == [120, 500, 600]


def test_execution_gap_and_attribution():
    close = prices()
    cfg = replace(load_backtest_config(ROOT / "config/backtest.yaml"),
                  start=pd.Timestamp("2026-02-02"), end=pd.Timestamp("2026-02-05"), end_latest=False)
    op = close.copy()
    op.loc[cfg.start, "511270"] *= .8
    actions = pd.DataFrame([dict(symbol="511270", ex_date=pd.Timestamp("2026-02-03"),
                                 type="cash_dividend", cash_per_share=.1, ratio=None)])
    normal = run_backtest(cfg, close, op, actions, "test")
    frozen = run_backtest(cfg, close, op, actions, "test", freeze_orders=True)
    late = run_backtest(cfg, close, op, actions, "test", execution_delay=1)
    assert normal.final_state["positions"]["511270"] > frozen.final_state["positions"]["511270"]
    assert late.trades.date.unique().tolist() == ["2026-02-03"]
    assert normal.final_state["dividends"] > 0 and late.final_state["dividends"] == 0
    for result in (normal, frozen, late):
        assert result.attribution.pnl.sum() == pytest.approx(result.equity.iloc[-1] - cfg.initial_cash)
        assert result.attribution.risk_share.sum() == pytest.approx(1)
        assert result.attribution.loc["CASH", "pnl"] == pytest.approx(
            result.final_state["cash_interest"], abs=.005)


def snapshot(root, date, change=1.):
    path = root / "data/snapshot/latest"
    path.mkdir(parents=True, exist_ok=True)
    close = prices().loc[:date]
    close.iloc[-1] *= change
    bars = close.rename_axis("date").stack().rename("close").reset_index()
    bars.columns = ["date", "symbol", "close"]
    bars["open"] = bars.close
    bars.to_csv(path / "bars.csv", index=False)
    empty_actions().to_csv(path / "actions.csv", index=False)
    hashes = {k: sha256_file(path / f"{k}.csv") for k in ("bars", "actions")}
    (path / "meta.json").write_text(json.dumps(dict(asof=date, snapshot_id=date, sha256=hashes)))
    return pd.Timestamp(date, tz="Asia/Shanghai") + pd.Timedelta(hours=16)


@pytest.mark.parametrize("preset", ("balanced-5", "fusion-4"))
def test_forward_freezes_then_executes_once(tmp_path, preset):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    first = snapshot(tmp_path, "2026-01-30")
    with pytest.raises(InvVolError, match="NOT_CLOSED"):
        observe(tmp_path, preset, first - pd.Timedelta(hours=2))
    mark = observe(tmp_path, preset, first)
    assert mark["targets"] and "equity" not in mark
    assert observe(tmp_path, preset, first) == mark
    second = snapshot(tmp_path, "2026-02-02")
    next_mark = observe(tmp_path, preset, second)
    assert next_mark["targets"] is None and next_mark["equity"] > 0
    assert next_mark["previous"]
    path = tmp_path / "out/forward" / preset / "2026-02-02"
    assert pd.read_csv(path / "trades.csv").signal_date.unique().tolist() == ["2026-01-30"]
    snapshot(tmp_path, "2026-02-02", 1.1)
    with pytest.raises(InvVolError, match="OBSERVATION_CONFLICT"):
        observe(tmp_path, preset, second)
    with pytest.raises(InvVolError, match="MISSED_SIGNAL"):
        observe(tmp_path, preset, snapshot(tmp_path, "2026-03-02"))


def test_last_calendar_day_can_freeze_without_future_session(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    # Freeze a real calendar boundary with synthetic inputs.
    end = snapshot(tmp_path, "2026-12-31")
    assert observe(tmp_path, "adaptive-4", end)["targets"]
