"""Market and simulated NAV states for the backtest-only regime strategy."""

import numpy as np
import pandas as pd

from .strategy import cap_row


def market_states(daily, days, n):
    ratio = (daily.rolling(n).std() / daily.rolling(120).std()).mean(axis=1, skipna=False)
    breadth = (daily.rolling(20).sum() < 0).sum(axis=1)
    bounce = (daily.rolling(10).sum() > 0).sum(axis=1) >= 2
    stress = (ratio > 1.2) | (breadth == 3)
    crisis = stress & (breadth >= 2) & ~bounce
    repair = stress.rolling(20, min_periods=1).max().eq(1) & bounce
    return pd.Series(np.select([crisis, repair, stress], ["crisis", "repair", "panic"],
                               default="normal"), index=daily.index).loc[days]


def account_states(equity, initial, days, threshold):
    peak = equity.cummax().clip(lower=initial)
    loss = 1 - equity / peak
    daily = equity.diff()
    fast = (equity.pct_change(5) <= -threshold / 2) | ((daily < 0).rolling(3).sum() == 3)
    stress = (loss >= threshold) | ((loss >= threshold / 2) & fast)
    repair = (loss.rolling(20, min_periods=1).max() >= threshold) & (equity.diff(5) > 0)
    crisis = (loss >= threshold) & fast
    state = np.select([crisis, repair, stress], ["crisis", "repair", "panic"], default="normal")
    return pd.Series(state, index=equity.index).reindex(days, fill_value="normal")


def regime_weights(weights, bond, market, equity, initial, signal):
    own = account_states(equity, initial, [signal], .04).iloc[0]
    state = market if market == "crisis" or own == "normal" else own
    old = weights[bond]
    target = {"normal": max(.09, old - .05), "panic": (old + .45) / 2,
              "crisis": .45, "repair": old}[state]
    if target == old:
        return weights
    invested = 1.0 - float(weights.get("CASH", 0.0))
    risky = pd.Series(weights).drop([label for label in (bond, "CASH") if label in weights])
    adjusted = (invested - target) * cap_row(risky, .45 / (invested - target))
    return {**weights, bond: target, **adjusted.to_dict()}
