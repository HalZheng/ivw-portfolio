"""Change only the volatility estimator inside inverse-vol weighting.

Run from the repository root:  python research/comparisons/compare_estimators.py

Weight formula, caps, schedule and costs stay unchanged.  For adaptive-4 the
covariance matrix is rebuilt as diag(vol) x correlation(60d) x diag(vol), so only
the volatility inputs change.  Outputs go to out/research/vol_*.csv.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from compare_coefficients import FOLDER, load, run, summarize
from compare_scores import load_prices
from ivw.strategy import _allocation, weights_from_vol

NAMES = ["close60", "close20", "close120", "ewma10", "ewma20", "ewma40",
         "parkinson60", "gk60", "yz60"]


def load_ohlc(ctx: dict):
    symbols = list(ctx["base"])
    data, _ = load_prices(FOLDER, symbols, early=ctx["early"])
    index = ctx["close"].index
    return tuple(pd.DataFrame({s: data[s][field] for s in symbols}).reindex(index)
                 for field in ("open", "high", "low", "close"))


def estimator_vols(ctx: dict, name: str) -> pd.DataFrame:
    """Annualised volatility per asset at each signal day."""
    cols = list(ctx["base"])
    ret = ctx["ret"][cols]
    if name == "close60":
        series = ret.rolling(60).std() * math.sqrt(252)
    elif name == "close20":
        series = ret.rolling(20).std() * math.sqrt(252)
    elif name == "close120":
        series = ret.rolling(120).std() * math.sqrt(252)
    elif name.startswith("ewma"):
        series = ret.ewm(halflife=int(name[4:]), min_periods=40).std() * math.sqrt(252)
    else:
        o, h, low, c = load_ohlc(ctx)
        lh = np.log(h / low)
        if name == "parkinson60":
            daily = lh ** 2 / (4 * math.log(2))
            var = daily.rolling(60, min_periods=50).mean() * 252
        elif name == "gk60":
            daily = .5 * lh ** 2 - (2 * math.log(2) - 1) * np.log(c / o) ** 2
            var = daily.rolling(60, min_periods=50).mean() * 252
        elif name == "yz60":
            n = 60
            k = .34 / (1.34 + (n + 1) / (n - 1))
            overnight = np.log(o / c.shift(1))
            rs = np.log(h / c) * np.log(h / o) + np.log(low / c) * np.log(low / o)
            var = (overnight.rolling(n, min_periods=50).var() + k * np.log(c / o).rolling(n, min_periods=50).var()
                   + (1 - k) * rs.rolling(n, min_periods=50).mean()) * 252
        else:
            raise ValueError(name)
        series = np.sqrt(var.clip(lower=1e-12))
    out = series.loc[ctx["days"], cols].astype(float)
    if out.isna().any().any():
        raise ValueError(f"missing estimator values for {name}")
    return out


def adaptive_from_vol(ctx: dict, vol_by_day: pd.DataFrame) -> dict:
    cols = list(ctx["base"])
    bond = cols[0]
    ret = ctx["ret"][cols]
    signals, prev = {}, .3
    for day in ctx["days"]:
        vol = vol_by_day.loc[day, cols].astype(float)
        corr = ret.loc[:day].tail(60).corr().to_numpy()
        cov = np.outer(vol.to_numpy(), vol.to_numpy()) * corr
        raw = .5
        for pct in range(10, 51, 5):
            vec = pd.Series(_allocation(vol, bond, pct / 100, .1)).loc[cols].to_numpy()
            if vec @ cov @ vec <= .06 ** 2:
                raw = pct / 100
                break
        limit = round(max(prev - .1, min(raw, prev + .1)), 12)
        prev = limit
        weights = weights_from_vol(vol, .5, .1)
        if weights[bond] > limit * .9:
            weights = _allocation(vol, bond, limit, .1)
        signals[day] = weights
    return signals


def main():
    rows, ratios = [], []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        base_vol = estimator_vols(ctx, "close60")
        for name in NAMES:
            vol = estimator_vols(ctx, name)
            ratio = (vol / base_vol).mean()
            ratios.append(dict(period=tag, estimator=name,
                               **{f"ratio_{c}": round(float(ratio[c]), 3) for c in cols}))
            for strategy in ("c0-270", "adaptive-4"):
                signals = ({d: weights_from_vol(vol.loc[d], .5, .1) for d in ctx["days"]}
                           if strategy == "c0-270" else adaptive_from_vol(ctx, vol))
                for scenario, capital, slip in [("standard", 1_000_000, 0.0), ("stress", 100_000, 10.0),
                                                ("small", 50_000, 0.0)]:
                    try:
                        rows.append(dict(period=tag, strategy=strategy, estimator=name, scenario=scenario,
                                         status="OK", **summarize(run(ctx, signals, capital, slip))))
                    except Exception as exc:  # keep failed variants visible
                        rows.append(dict(period=tag, strategy=strategy, estimator=name, scenario=scenario,
                                         status=str(exc)[:60]))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "vol_estimator_results.csv", index=False)
    pd.DataFrame(ratios).to_csv(FOLDER / "vol_estimator_ratios.csv", index=False)
    print("Estimator comparison (v2, standard):")
    print(table[table.scenario == "standard"].pivot_table(
        index=["strategy", "estimator"], columns="period", values="v2").round(2).to_string())
    print("\nVolatility ratio vs close60:")
    print(pd.DataFrame(ratios).to_string(index=False))

    grid = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        ret = ctx["ret"][cols]
        for hl in (10, 15, 20, 25, 30, 40, 60, 80, 120):
            vol = (ret.ewm(halflife=hl, min_periods=40).std() * math.sqrt(252)).loc[ctx["days"], cols].astype(float)
            for strategy in ("c0-270", "adaptive-4"):
                signals = ({d: weights_from_vol(vol.loc[d], .5, .1) for d in ctx["days"]}
                           if strategy == "c0-270" else adaptive_from_vol(ctx, vol))
                for scenario, capital, slip in [("standard", 1_000_000, 0.0), ("stress", 100_000, 10.0),
                                                ("small", 50_000, 0.0)]:
                    try:
                        grid.append(dict(period=tag, strategy=strategy, half_life=hl, scenario=scenario,
                                         status="OK", **summarize(run(ctx, signals, capital, slip))))
                    except Exception as exc:
                        grid.append(dict(period=tag, strategy=strategy, half_life=hl, scenario=scenario,
                                         status=str(exc)[:60]))
    ewma = pd.DataFrame(grid)
    ewma.to_csv(FOLDER / "vol_ewma_grid.csv", index=False)
    print("\nEWMA half-life grid (v2, standard):")
    print(ewma[ewma.scenario == "standard"].pivot_table(
        index=["strategy", "half_life"], columns="period", values="v2").round(2).to_string())


if __name__ == "__main__":
    main()
