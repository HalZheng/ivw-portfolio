import numpy as np
import pandas as pd
import pytest

from ivw.strategy import _guard, weights_from_vol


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
