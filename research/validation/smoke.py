"""Offline smoke test for the external-validation helpers.

No network, no cached market data and no scipy/scikit-learn required.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pbo import cscv_pbo, sharpe  # noqa: E402


def synthetic_returns() -> pd.DataFrame:
    """Three variants on one synthetic sample; one should dominate."""
    rng = np.random.default_rng(20261222)
    index = pd.bdate_range("2021-01-04", periods=160)
    base = rng.normal(0.0002, 0.008, size=len(index))
    return pd.DataFrame({
        "guard-cash-4": base + 0.0012,
        "guard-4": base,
        "noise": rng.normal(0, 0.008, size=len(index)),
    }, index=index)


def main() -> None:
    returns = synthetic_returns()
    result = cscv_pbo(returns, S=8)
    assert result["n_splits"] == 70
    assert result["n_variants"] == 3
    assert 0.0 <= result["pbo"] <= 1.0
    assert result["top_pick"].get("guard-cash-4", 0) >= 50
    assert result["pbo"] < 0.2
    assert sharpe(returns["guard-cash-4"]) > sharpe(returns["guard-4"])
    print(f"smoke ok: PBO={result['pbo']:.3f}, splits={result['n_splits']}, "
          f"top={result['top_pick']}")


if __name__ == "__main__":
    main()
