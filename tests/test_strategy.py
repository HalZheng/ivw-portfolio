import numpy as np
import pandas as pd
import pytest

from ivw.config import _strategy_config, _strategy_hash, ScheduleConfig
from ivw.data import MarketData, return_window
from ivw.errors import InvVolError
from ivw.signal import Signal, load_signal, signal_to_dict, write_signal
from ivw.strategy import _guard, _limited_cap_detail, weights_from_vol


def test_guard_hot_defense_can_move_risk_to_cash():
    index = pd.bdate_range("2025-01-01", periods=120)
    rng = np.random.default_rng(7)
    calm = rng.normal(0, .001, size=(60, 3))
    storm = rng.normal(0, .004, size=(60, 3))
    storm[-10:, :2] = -0.01
    daily = pd.DataFrame(np.vstack([calm, storm]), index=index, columns=["A", "B", "C"])
    weights = {"BOND": .30, "A": .20, "B": .25, "C": .15, "CASH": .10}
    out = _guard(weights, daily, "BOND", "multi_cap", hot_cash=.55)
    assert out["BOND"] == pytest.approx(.45)
    assert out["CASH"] == pytest.approx(.55)
    assert sum(out[c] for c in ("A", "B", "C")) == pytest.approx(0., abs=1e-12)
    assert sum(out.values()) == pytest.approx(1.)

    zero_cash_weights = {"BOND": .50, "A": .20, "B": .20, "C": .10, "CASH": 0.0}
    hot = _guard(zero_cash_weights, daily, "BOND", "multi_cap", hot_cash=.55)
    assert hot["BOND"] == pytest.approx(.45)
    assert hot["CASH"] == pytest.approx(.55)
    assert sum(hot[c] for c in ("A", "B", "C")) == pytest.approx(0., abs=1e-12)
    assert sum(hot.values()) == pytest.approx(1.)


def test_inverse_vol_cap_and_cash():
    vol = pd.Series({"A": 0.0010, "B": 0.0080, "C": 0.0100, "D": 0.0120})
    weights = weights_from_vol(vol, max_weight=0.50, cash=0.10)
    assert weights["A"] == pytest.approx(0.4500, abs=1e-4)
    assert weights["B"] == pytest.approx(0.1824, abs=1e-4)
    assert weights["C"] == pytest.approx(0.1460, abs=1e-4)
    assert weights["D"] == pytest.approx(0.1216, abs=1e-4)
    assert weights["CASH"] == pytest.approx(0.10, abs=1e-9)
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-9)


def test_two_assets_both_hit_the_cap():
    vol = pd.Series({"A": 0.0010, "B": 0.0010, "C": 0.0100})
    weights = weights_from_vol(vol, max_weight=0.40, cash=0.0)
    assert weights["A"] == pytest.approx(0.40, abs=1e-9)
    assert weights["B"] == pytest.approx(0.40, abs=1e-9)
    assert weights["C"] == pytest.approx(0.20, abs=1e-9)
    assert "CASH" not in weights


def test_guard_without_cash_target_can_still_hold_defensive_cash():
    index = pd.bdate_range("2025-01-01", periods=120)
    rng = np.random.default_rng(7)
    calm = rng.normal(0, .001, size=(60, 3))
    storm = rng.normal(0, .004, size=(60, 3))
    storm[-10:, :2] = -0.01
    daily = pd.DataFrame(np.vstack([calm, storm]), index=index, columns=["A", "B", "C"])
    weights = {"BOND": .40, "A": .25, "B": .20, "C": .15}
    out = _guard(weights, daily, "BOND", "multi_cap", hot_cash=.10)
    assert out["BOND"] == pytest.approx(.45)
    assert out["CASH"] == pytest.approx(.10)
    assert sum(out[c] for c in ("A", "B", "C")) == pytest.approx(.45)
    assert sum(out.values()) == pytest.approx(1.0)


def _bond_market(periods: int = 300):
    index = pd.bdate_range("2024-01-02", periods=periods)
    rng = np.random.default_rng(11)
    total = pd.DataFrame(
        np.cumprod(1 + rng.normal(0.0002, 0.004, size=(periods, 3)), axis=0) * 100,
        index=index, columns=["BOND", "DIV", "GOLD"],
    )
    return MarketData(panel=total.copy(), actions=pd.DataFrame(), total_return=total)


def test_limited_cap_reports_replay_horizon_and_seed():
    data = _bond_market()
    day = data.total_return.index[-1]
    strategy = _strategy_config({
        "type": "target_vol", "bond": "BOND", "target_vol": 0.06, "bond_step": 0.10,
        "lookback": 60, "max_weight": 0.5, "target_cash_weight": 0.1,
    }, 3)
    window, _ = return_window(data, ["BOND", "DIV", "GOLD"], day, strategy.lookback)

    cap, replay = _limited_cap_detail(data, ["BOND", "DIV", "GOLD"], day, strategy, window)

    assert 0.1 <= cap <= 0.5
    assert replay is not None and replay.cap == cap
    assert replay.start <= day
    assert replay.months >= 1
    assert replay.seed == pd.Timestamp("2020-12-31")
    assert replay.seed_value == pytest.approx(0.30)


def test_limited_cap_failure_explains_replay_context():
    data = _bond_market(periods=75)
    day = data.total_return.index[-1]
    strategy = _strategy_config({
        "type": "target_vol", "bond": "BOND", "target_vol": 0.06, "bond_step": 0.10,
        "lookback": 60, "max_weight": 0.5, "target_cash_weight": 0.1,
        "cap_seed_date": "2020-12-31",
    }, 3)
    window, _ = return_window(data, ["BOND", "DIV", "GOLD"], day, strategy.lookback)

    with pytest.raises(InvVolError) as error:
        _limited_cap_detail(data, ["BOND", "DIV", "GOLD"], day, strategy, window)

    assert error.value.code == "INSUFFICIENT_HISTORY"
    assert "bond_step replay" in error.value.message
    assert "2020-12-31" in error.value.message


def test_cap_seed_fields_are_validated_and_hashed():
    raw = {
        "type": "target_vol", "bond": "BOND", "target_vol": 0.06, "bond_step": 0.10,
        "lookback": 60, "max_weight": 0.5, "target_cash_weight": 0.1,
    }
    base = _strategy_config(raw, 3)
    assert base.cap_seed_date == "2020-12-31"
    assert base.cap_seed_value == pytest.approx(0.30)
    assert base.cap_legacy_seed_date == ""

    custom = _strategy_config({**raw, "cap_seed_date": "2024-12-31", "cap_seed_value": 0.2}, 3)
    assert custom.cap_seed_date == "2024-12-31"
    schedule = ScheduleConfig(every=1, unit="month", anchor="last", execute="next_open",
                              custom_dates=())
    assert _strategy_hash("p", ("BOND", "DIV", "GOLD"), base, schedule) != _strategy_hash(
        "p", ("BOND", "DIV", "GOLD"), custom, schedule
    )

    for override in ({"cap_seed_date": "not-a-date"}, {"cap_seed_value": 1.5}):
        with pytest.raises(InvVolError) as error:
            _strategy_config({**raw, **override}, 3)
        assert error.value.code == "CONFIG_INVALID"

    with pytest.raises(InvVolError) as error:
        _strategy_config({"type": "inverse_vol", "cap_seed_value": 0.2}, 2)
    assert error.value.code == "CONFIG_INVALID"


def test_signal_markdown_and_json_include_replay_horizon(tmp_path):
    signal = Signal(
        preset="p", universe=("A", "B"), strategy_hash="s", signal_date=pd.Timestamp("2026-01-30"),
        effective_date=pd.Timestamp("2026-02-02"), targets={"A": 0.5, "B": 0.4, "CASH": 0.1},
        volatility_annualized={"A": 0.1, "B": 0.2}, prices={"A": 1.0, "B": 2.0},
        source="fixture", data_hash="d", warnings=(), signal_hash="h",
        bond_cap=0.4, bond_cap_replay_start=pd.Timestamp("2025-03-31"), bond_cap_replay_months=10,
    )
    write_signal(tmp_path, signal)

    text = (tmp_path / "signal.md").read_text(encoding="utf-8")
    assert "本次回放到 **2025-03-31**" in text and "10 个月度档位" in text
    loaded = load_signal(tmp_path)
    assert loaded.bond_cap == pytest.approx(0.4)
    assert loaded.bond_cap_replay_start == pd.Timestamp("2025-03-31")
    assert loaded.bond_cap_replay_months == 10
    assert signal_to_dict(loaded)["bond_cap_replay_start"] == "2025-03-31"


def test_tail_guard_with_high_hot_cash_does_not_divide_by_zero():
    index = pd.bdate_range("2025-01-01", periods=120)
    rng = np.random.default_rng(7)
    calm = rng.normal(0, .001, size=(60, 3))
    storm = rng.normal(0, .004, size=(60, 3))
    storm[-20:, :] -= .003
    daily = pd.DataFrame(np.vstack([calm, storm]), index=index, columns=["A", "B", "C"])
    weights = {"BOND": .30, "A": .20, "B": .25, "C": .15, "CASH": .10}
    out = _guard(weights, daily, "BOND", "tail_guard", hot_cash=.55)
    assert out["BOND"] == pytest.approx(.45)
    assert out["CASH"] == pytest.approx(.55)
    assert sum(out[c] for c in ("A", "B", "C")) == pytest.approx(0., abs=1e-12)
    assert sum(out.values()) == pytest.approx(1.)
