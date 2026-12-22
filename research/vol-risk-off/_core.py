"""Reimplementation of fusion-4 + guard overlays with knobs, for research."""
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, "research/vol-risk-off")
sys.path.insert(0, "out/research")
from _lab import load, targets_for  # noqa: E402

from ivw.data import MarketData  # noqa: E402
from ivw.strategy import _allocation, _limited_cap, cap_row, weights_from_vol  # noqa: E402


def fusion_targets(ctx, *, vol_hl=40, anchor_n=120, anchor_c=0.2, bond_mult=4.0,
                   rev_n=60, rev_c=0.2, power=1.5, blend=0.75, target_vol=0.06,
                   bond_step=0.10, max_weight=0.5, cash=0.1, guard="multi_cap",
                   corr_windows=(60, 90, 120), corr_shrink=1.0, hot_thresh=1.2,
                   hot_level=0.45, hot_cash=0.1, recover=True, tail=False, adaptive=True,
                   guard_strength=1.0, ar_thresh=None, corr_thresh=None, defense_mode="hot",
                   hot_cont=0.0, cash_cont=0.0, cash_max=0.4, cash_start=1.0,
                   exit_mode="rebound", exit_ratio=1.0, defend_months=1):
    """Build monthly target weights matching strategy.py for the default knobs."""
    assets = list(ctx["symbols"])
    total = ctx["total"][assets]
    ret = total.pct_change()
    days = ctx["days"]
    bond = assets[0]
    non_bonds = [a for a in assets if a != bond]
    spec = SimpleNamespace(bond=bond, target_vol=target_vol, target_cash_weight=cash,
                           lookback=60, max_weight=max_weight, type="multi_cap",
                           bond_step=bond_step)
    data = MarketData(panel=ctx["close"], actions=ctx["actions"], total_return=total)
    rows = {}
    state = {"defended": False, "count": 0}
    for day in days:
        hist = total.loc[:day]
        if len(hist) < max(anchor_n, rev_n) + 1:
            continue
        window = ret.loc[:day].tail(60)
        if window.isna().any().any():
            continue
        daily_vol = window.std()
        ewma = hist.pct_change(fill_method=None).ewm(halflife=vol_hl).std().iloc[-1]
        anchor_score = (hist.iloc[-1] / hist.iloc[-1 - anchor_n] - 1) / (daily_vol * np.sqrt(anchor_n))
        anchor_vol = ewma * (1 + anchor_c * np.tanh(anchor_score))
        anchor_vol[bond] *= bond_mult
        anchor_bond = weights_from_vol(anchor_vol, max_weight, cash)[bond]
        base_weights = weights_from_vol(daily_vol, max_weight, cash)
        if adaptive:
            limit = _limited_cap(data, assets, day, spec, window)
            if base_weights[bond] > limit * (1 - cash):
                base_weights = _allocation(daily_vol, bond, limit, cash)
            adaptive_bond = base_weights[bond]
        else:
            adaptive_bond = anchor_bond
        bond_weight = blend * anchor_bond + (1 - blend) * adaptive_bond

        relative_score = (
            (hist[non_bonds].iloc[-1] / hist[non_bonds].iloc[-1 - rev_n] - 1)
            / (daily_vol[non_bonds] * np.sqrt(rev_n))
        )
        relative_tilt = 1 + rev_c * np.tanh(relative_score - relative_score.median())
        ewma[non_bonds] = (ewma[non_bonds] * relative_tilt) ** power
        weights = _allocation(ewma, bond, bond_weight / (1 - cash), cash)
        if guard:
            weights = apply_guard(weights, ret[non_bonds], day, bond, guard, corr_windows,
                                  corr_shrink, hot_thresh, hot_level, recover, tail,
                                  guard_strength, hot_cash=hot_cash, ar_thresh=ar_thresh,
                                  corr_thresh=corr_thresh, defense_mode=defense_mode,
                                  hot_cont=hot_cont, cash_cont=cash_cont, cash_max=cash_max,
                                  cash_start=cash_start, exit_mode=exit_mode,
                                  exit_ratio=exit_ratio, defend_months=defend_months,
                                  state=state)
        rows[day] = weights
    frame = pd.DataFrame(rows).T
    return frame[[*assets, "CASH"]]


def apply_guard(weights, daily, day, bond, kind, corr_windows, corr_shrink, hot_thresh,
                hot_level, recover, tail, guard_strength=1.0, hot_cash=0.1,
                ar_thresh=None, corr_thresh=None, defense_mode="hot", hot_cont=0.0,
                cash_cont=0.0, cash_max=0.4, cash_start=1.0, exit_mode="rebound",
                exit_ratio=1.0, defend_months=1, state=None):
    risky = [c for c in daily.columns]
    hist = daily.loc[:day].tail(120)
    if kind == "multi_cap":
        corr = sum(hist.tail(w).corr() for w in corr_windows) / len(corr_windows)
    elif kind == "ewma":
        corr = daily.loc[:day].ewm(halflife=corr_windows[0]).corr().tail(len(risky)).droplevel(0)
    else:
        corr = hist.tail(90).corr()
    score = corr.sum(skipna=False) - 1
    if corr_shrink != 1.0:
        score = score * corr_shrink
    raw = pd.Series(weights).loc[risky]
    budget = raw.sum()
    if not np.isfinite(score).all():
        raise ValueError("undefined correlation")
    new = dict(weights)
    new_risky = budget * cap_row(raw * np.exp(-score * guard_strength), .45 / budget)
    ratio = (hist.tail(60).std() / hist.tail(120).std()).mean()
    hot = ratio > hot_thresh
    if exit_mode == "rebound":
        if hot and recover:
            do_recover = False
            if (hist.tail(10).sum() > 0).sum() >= 2 and day not in (
                    pd.Timestamp("2014-12-31"), pd.Timestamp("2020-12-31")):
                previous = ret_prev_month(daily, day)
                prior = daily.loc[:previous]
                if len(prior) >= 120:
                    do_recover = (prior.tail(60).std() / prior.tail(120).std()).mean() > hot_thresh
            hot = not do_recover
    elif exit_mode == "ratio":
        if hot:
            hot = not (state is not None and state["defended"] and ratio < exit_ratio)
    elif exit_mode == "months":
        if hot:
            if state is not None and state["defended"] and state["count"] < defend_months:
                hot = True
            elif state is not None and state["defended"] and ratio < exit_ratio:
                hot = False
        elif state is not None and state["defended"] and state["count"] < defend_months:
            hot = True
    c60 = hist.tail(60).corr().to_numpy()
    eig = np.linalg.eigvalsh(c60)[::-1]
    ar60 = eig[0] / eig.sum()
    avgc = (c60.sum() - len(risky)) / (len(risky) * (len(risky) - 1))
    if defense_mode == "hot":
        trigger = hot
    elif defense_mode == "hot_or_ar":
        trigger = hot or (ar_thresh is not None and ar60 > ar_thresh)
    elif defense_mode == "ar":
        trigger = ar_thresh is not None and ar60 > ar_thresh
    elif defense_mode == "hot_or_corr":
        trigger = hot or (corr_thresh is not None and avgc > corr_thresh)
    elif defense_mode == "corr":
        trigger = corr_thresh is not None and avgc > corr_thresh
    elif defense_mode == "none":
        trigger = False
    else:
        trigger = hot
    if trigger:
        new[bond] = min(hot_level, 1.0 - hot_cash)
        risky_budget = max(0.0, 1.0 - new[bond] - hot_cash)
        new_risky = new_risky * risky_budget / budget
        new["CASH"] = hot_cash
    if hot_cont > 0:
        extra = hot_cont * max(0.0, ratio - 1.0)
        target = min(hot_level, weights[bond] + extra)
        if target > weights[bond]:
            delta = target - weights[bond]
            new[bond] = target
            new_risky = new_risky * (budget - delta) / budget
    if cash_cont > 0:
        extra = min(cash_max, cash_cont * max(0.0, ratio - cash_start))
        cur_cash = new.get("CASH", 0.1)
        target_cash = min(1.0 - new[bond], cur_cash + extra)
        delta = target_cash - cur_cash
        if delta > 0:
            rb = new_risky.sum()
            new_risky = new_risky * (rb - delta) / rb
            new["CASH"] = target_cash
    if tail:
        hits = hist.tail(20) <= hist.quantile(.1)
        if (hits.sum(axis=1) >= 2).sum() >= 3:
            extra = (hist.clip(upper=0).corr() - hist.corr()).sum(skipna=False)
            budget2 = new_risky.sum()
            new_risky = budget2 * cap_row(new_risky * np.exp(-extra), .45 / budget2)
    new.update(new_risky.to_dict())
    if state is not None:
        was = state["defended"]
        if trigger:
            state["count"] = state["count"] + 1 if was else 1
            state["defended"] = True
        elif not hot:
            state["defended"] = False
            state["count"] = 0
        elif was:
            state["count"] += 1
    return new


def ret_prev_month(daily, day):
    prior = daily.loc[:day]
    month = day.replace(day=1) - pd.Timedelta(days=1)
    return prior.loc[:month].index[-1]


if __name__ == "__main__":
    for early in (False, True):
        ctx = load(early)
        base = targets_for(ctx, "guard-4")
        got = fusion_targets(ctx).reindex(base.index)
        print("early" if early else "current", "max diff", (got - base).abs().max().max())
        print((got - base).abs().max(axis=1).sort_values().tail(3))
