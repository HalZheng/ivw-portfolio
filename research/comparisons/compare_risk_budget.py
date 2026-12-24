"""Risk-budget internals of inverse-vol weighting: ERC / risk parity and portfolio vol target.

Run from the repository root:  python research/comparisons/compare_risk_budget.py

Everything else (60-day close volatility, 10% target cash, monthly schedule,
costs, lot size) stays unchanged.  Outputs go to out/research/risk_*.csv.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from compare_coefficients import FOLDER, adaptive_signals, load, run, summarize
from ivw.strategy import weights_from_vol

TARGETS = (None, 0.035, 0.04, 0.045, 0.05, 0.055, 0.06)


def cov_at(ctx: dict, day, cols: list[str]) -> np.ndarray:
    return ctx["ret"][cols].loc[:day].tail(60).cov().to_numpy() * 252


def erc_weights(cov: np.ndarray, iters: int = 500) -> np.ndarray:
    """Long-only equal-risk-contribution weights via cyclical coordinate descent."""
    n = cov.shape[0]
    w = np.ones(n) / n
    for _ in range(iters):
        for i in range(n):
            a = cov[i, i]
            b = float(cov[i] @ w - a * w[i])
            w[i] = (-b + math.sqrt(b * b + 4 * a / n)) / (2 * a)
        w = w / w.sum()
    return w


def erc_capped(cov: np.ndarray, cap: float) -> np.ndarray:
    """ERC weights with any weight above cap fixed at cap and the rest re-solved."""
    n = cov.shape[0]
    active, fixed = list(range(n)), {}
    while True:
        sub = cov[np.ix_(active, active)]
        weights = erc_weights(sub)
        weights = weights / weights.sum() * (1 - sum(fixed.values()))
        over = [active[p] for p, value in enumerate(weights) if value > cap + 1e-12]
        if not over:
            for p, i in enumerate(active):
                fixed[i] = float(weights[p])
            break
        for i in over:
            fixed[i] = cap
            active.remove(i)
    return np.array([fixed[i] for i in range(n)])


def main():
    rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        base = {d: weights_from_vol(ctx["vol"].loc[d, cols], .5, .1) for d in ctx["days"]}
        capped, uncapped = {}, {}
        for day in ctx["days"]:
            cov = cov_at(ctx, day, cols)
            w = erc_capped(cov, .5) * .9
            capped[day] = {**{c: float(w[i]) for i, c in enumerate(cols)}, "CASH": .1}
            w2 = erc_weights(cov) * .9
            uncapped[day] = {**{c: float(w2[i]) for i, c in enumerate(cols)}, "CASH": .1}
        for name, signals in [("ivw_baseline", base), ("erc_capped50", capped), ("erc_uncapped", uncapped)]:
            weight = pd.DataFrame(signals).T[cols].mean()
            rows.append(dict(period=tag, variant=name, **summarize(run(ctx, signals)),
                             **{f"w_{c}": round(float(weight[c]), 4) for c in cols}))
        diff = (pd.DataFrame(capped).T[cols] - pd.DataFrame(base).T[cols]).abs().mean()
        print(tag, "mean abs weight diff erc_capped vs ivw:", diff.round(4).to_dict())
    erc = pd.DataFrame(rows)
    erc.to_csv(FOLDER / "risk_budget_erc.csv", index=False)
    print("\nERC / risk parity (c0-270):")
    print(erc[["period", "variant", "v2", "cagr", "mdd", "sharpe", "turnover"]].round(4).to_string(index=False))

    rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        covs = {d: cov_at(ctx, d, cols) for d in ctx["days"]}
        bases = {
            "c0-270": {d: weights_from_vol(ctx["vol"].loc[d, cols], .5, .1) for d in ctx["days"]},
            "adaptive-4": adaptive_signals(ctx),
        }
        for strategy, base in bases.items():
            for target in TARGETS:
                signals = {}
                for day in ctx["days"]:
                    w = base[day]
                    if target is None:
                        signals[day] = w
                        continue
                    risky = np.array([w[c] for c in cols])
                    forecast = math.sqrt(float(risky @ covs[day] @ risky))
                    scale = min(1.0, target / forecast) if forecast > 0 else 1.0
                    new_risky = risky * scale
                    signals[day] = {**{c: float(new_risky[i]) for i, c in enumerate(cols)},
                                    "CASH": float(1 - new_risky.sum())}
                for scenario, capital, slip in [("standard", 1_000_000, 0.0), ("stress", 100_000, 10.0),
                                                ("small", 50_000, 0.0)]:
                    try:
                        rows.append(dict(period=tag, strategy=strategy, target=target, scenario=scenario,
                                         status="OK", **summarize(run(ctx, signals, capital, slip)),
                                         avg_risky=round(float(1 - pd.DataFrame(signals).T["CASH"].mean()), 4)))
                    except Exception as exc:
                        rows.append(dict(period=tag, strategy=strategy, target=target, scenario=scenario,
                                         status=str(exc)[:60]))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "risk_vol_target.csv", index=False)
    print("\nPortfolio volatility target overlay (v2, standard):")
    print(table[table.scenario == "standard"].pivot_table(
        index=["strategy", "target"], columns="period", values="v2", dropna=False).round(2).to_string())
    print("\nStandard details:")
    print(table[table.scenario == "standard"][["period", "strategy", "target", "v2", "cagr", "mdd",
                                               "sharpe", "turnover", "avg_risky"]].round(4).to_string(index=False))


if __name__ == "__main__":
    main()
