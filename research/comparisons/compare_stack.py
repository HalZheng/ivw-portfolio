"""Stack the simple fixed bond coefficient with EWMA volatility and recent-performance tilt.

Run from the repository root:  python research/comparisons/compare_stack.py

k_i = bond_coefficient on the bond asset, times (1 + 0.2 * tanh(z_i)) where z_i
is the N-day risk-adjusted return of asset i.  Outputs go to out/research/stack_*.csv.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from compare_coefficients import FOLDER, load, run, summarize
from ivw.strategy import weights_from_vol


def vol_series(ctx: dict, name: str) -> pd.DataFrame:
    cols = list(ctx["base"])
    ret = ctx["ret"][cols]
    if name == "close60":
        series = ret.rolling(60).std() * math.sqrt(252)
    elif name.startswith("ewma"):
        series = ret.ewm(halflife=int(name[4:]), min_periods=40).std() * math.sqrt(252)
    else:
        raise ValueError(name)
    return series.loc[ctx["days"], cols].astype(float)


def reversal_k(ctx: dict, day, cols: list[str], n: int, c: float = 0.2) -> pd.Series:
    ret = ctx["total"][cols].loc[:day].pct_change(n).iloc[-1]
    vol = ctx["vol"].loc[day, cols]
    z = (ret / (vol * math.sqrt(n))).fillna(0.0)
    return 1 + c * np.tanh(z)


def stacked_signals(ctx: dict, bond_k: float, estimator: str, n: int, c: float = 0.2) -> dict:
    cols = list(ctx["base"])
    vols = vol_series(ctx, estimator)
    signals = {}
    for day in ctx["days"]:
        k = pd.Series(1.0, index=cols)
        k[cols[0]] = bond_k
        k = k * reversal_k(ctx, day, cols, n, c)
        signals[day] = weights_from_vol(vols.loc[day, cols] * k, .5, .1)
    return signals


def main():
    variants = [
        ("baseline", 1.0, "close60", 120, 0.0),
        ("bond_k4_only", 4.0, "close60", 120, 0.0),
        ("ewma40_rev", 1.0, "ewma40", 120, 0.2),
        ("bond_k4_ewma20_rev", 4.0, "ewma20", 120, 0.2),
        ("bond_k4_ewma40_rev", 4.0, "ewma40", 120, 0.2),
        ("bond_k5_ewma40_rev", 5.0, "ewma40", 120, 0.2),
    ]
    rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        for name, bond_k, estimator, n, c in variants:
            signals = stacked_signals(ctx, bond_k, estimator, n, c)
            for scenario, capital, slip in [("standard", 1_000_000, 0.0), ("stress", 100_000, 10.0),
                                            ("small", 50_000, 0.0)]:
                weight = pd.DataFrame(signals).T
                rows.append(dict(period=tag, variant=name, scenario=scenario,
                                 **summarize(run(ctx, signals, capital, slip)),
                                 bond_w=round(float(weight[cols[0]].mean()), 3)))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "stack_results.csv", index=False)
    print("Stacked variants (standard):")
    print(table[table.scenario == "standard"][["period", "variant", "v2", "cagr", "mdd", "sharpe",
                                               "turnover", "worst_year", "bond_w"]].round(4).to_string(index=False))
    print("\nv2 by scenario:")
    print(table.pivot_table(index=["period", "variant"], columns="scenario", values="v2").round(2).to_string())

    grid = []
    for early in (False, True):
        ctx = load(early)
        tag = "early" if early else "current"
        for bond_k in (1.0, 3.0, 4.0, 5.0, 6.0):
            for half_life in (20, 30, 40, 60):
                for n in (60, 120, 250):
                    signals = stacked_signals(ctx, bond_k, f"ewma{half_life}", n)
                    try:
                        grid.append(dict(period=tag, bond_k=bond_k, half_life=half_life, n=n,
                                         status="OK", **summarize(run(ctx, signals))))
                    except Exception as exc:
                        grid.append(dict(period=tag, bond_k=bond_k, half_life=half_life, n=n,
                                         status=str(exc)[:40]))
    grid = pd.DataFrame(grid)
    grid.to_csv(FOLDER / "stack_grid.csv", index=False)
    pivot = grid.pivot_table(index=["bond_k", "half_life", "n"], columns="period", values="v2")
    ok = pivot.dropna()
    both = ((ok["current"] > 75.22) & (ok["early"] > 63.36)).sum()
    print(f"\nSensitivity grid: {both} of {len(ok)} parameter combinations beat both baselines")
    print(pivot.round(2).to_string())


if __name__ == "__main__":
    main()
