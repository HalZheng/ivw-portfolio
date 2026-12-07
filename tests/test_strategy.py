import pandas as pd
import pytest

from ivw.strategy import weights_from_vol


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
