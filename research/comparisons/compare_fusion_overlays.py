"""Run from the repository root: python research/comparisons/compare_fusion_overlays.py."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
from compare_defense import BASE, market_sample
from validate_research import window

from ivw.backtest import _target_weights, run_backtest, with_preset
from ivw.strategy import cap_row


def variants(base, returns):
    yield "fusion-4", base
    for alpha in (.75, .5, .25):
        yield f"smooth{alpha}", base.ewm(alpha=alpha, adjust=False).mean()
    risky = base.columns[1:4]
    correlations = {}
    for n in (20, 60, 90, 120):
        rows = {}
        for day, weights in base.iterrows():
            hist = returns.loc[:day, risky].tail(n)
            corr = hist.corr().sum() - 1
            trend = np.tanh(hist.mean() / hist.std() * np.sqrt(n))
            downside = hist.clip(upper=0).pow(2).mean().pow(.5) / hist.std()
            factors = {"corr": np.exp(-corr), "trend": np.exp(.3 * trend),
                       "reverse": np.exp(-.3 * trend), "down": 1 / downside}
            for key, factor in factors.items():
                target = weights.copy()
                budget = weights[risky].sum()
                target[risky] = budget * cap_row(weights[risky] * factor, .45 / budget)
                rows.setdefault(key, {})[day] = target
        for key, targets in rows.items():
            if key == "corr" and n >= 60:
                correlations[n] = pd.DataFrame(targets).T
            yield f"{key}{n}", pd.DataFrame(targets).T
    long = returns.rolling(120).std().loc[base.index, risky]
    for n in (20, 40, 60):
        vol = returns.rolling(n).std().loc[base.index, risky]
        ratio = (vol / long).mean(axis=1, skipna=False)
        assert np.isfinite(ratio).all()
        for threshold in (1.1, 1.2, 1.3):
            hot = ratio > threshold
            defensive = base.copy()
            defensive.loc[hot, risky] *= .8
            bond = base.columns[0]
            budget = defensive[risky].sum(axis=1)
            defensive[bond] = np.minimum(base[bond], budget)
            defensive["CASH"] = 1 - budget - defensive[bond]
            yield f"hot{n}/{threshold}", defensive
            if threshold == 1.2:
                yield f"slowHot{n}", defensive.ewm(alpha=.5, adjust=False).mean()
                shifted = base.copy()
                shifted[bond] = np.minimum(.45, .9 - budget)
                share = (.9 - shifted[bond]) / base[risky].sum(axis=1)
                shifted[risky] = base[risky].mul(share, axis=0)
                yield f"bondHot{n}", shifted
            if n != 60:
                continue
            for span, corr in correlations.items():
                combined = defensive.copy()
                combined[risky] = corr[risky].mul(budget / base[risky].sum(axis=1), axis=0)
                yield f"guard{span}/{threshold}", combined
                if threshold == 1.2:
                    yield f"half{span}", (combined + defensive) / 2
                    with_bonds = shifted.copy()
                    with_bonds[risky] = corr[risky].mul(share, axis=0)
                    yield f"bonds{span}", with_bonds
                    yield f"halfBonds{span}", (with_bonds + shifted) / 2


def sample(early):
    symbols = ("511010", "510880", "518880", "513100") if early else BASE
    cfg, close, op, actions, _, ret, _, days, fp = market_sample(list(symbols), early)
    cfg = with_preset(cfg, Path("."), "fusion-4", execute="next_open")
    cfg = replace(cfg, universe=tuple(symbols), strategy=replace(cfg.strategy, bond=symbols[0]))
    base = pd.DataFrame({day: _target_weights(cfg, close, actions, day) for day in days}).T
    base = base[[*symbols, "CASH"]]
    return cfg, close, op, actions, fp, base, ret


def study(early):
    cfg, close, op, actions, fp, base, ret = sample(early)
    symbols = cfg.universe
    print("sample", fp, "signals", len(base))
    print("period variant V2 CAGR MDD turnover wins stress delayed")
    unguarded = {}
    for name, targets in variants(base, ret):
        assert np.isfinite(targets).all().all() and (targets.CASH >= .1 - 1e-10).all()
        assert np.allclose(targets.sum(axis=1), 1) and targets.min().min() >= 0
        assert (targets[list(symbols)].max(axis=1) <= .5 * (1 - targets.CASH) + 1e-10).all()
        signals = targets.to_dict("index")
        result = run_backtest(cfg, close, op, actions, fp, research_targets=signals.__getitem__)
        card = result.metrics["scorecard_v4"]
        scores = np.array([window(result, cfg, day) for day in result.equity.index[755:][::-63]])
        if name == "fusion-4":
            reference = scores
        checks = []
        if name.startswith(("guard", "half", "bonds")) or name in ("fusion-4", "corr60", "hot60/1.2"):
            stress = replace(cfg, initial_cash=100_000, slippage_bps=10)
            for config, delay in ((stress, 0), (cfg, 1)):
                test = run_backtest(
                    config, close, op, actions, fp, research_targets=signals.__getitem__,
                    execution_delay=delay,
                )
                checks.append(test.metrics["scorecard_v4"]["total"])
        print("early" if early else "current", name, card["total"],
              *(f"{card['values'][k]:.2%}" for k in ("cagr", "max_drawdown", "annual_turnover")),
              f"{sum(scores > reference)}/{len(scores)}", *checks, flush=True)
        if name == "corr60":
            unguarded["halfBonds60"] = (base + targets) / 2
        if name == "corr90":
            unguarded["bonds90"] = targets
        if name in unguarded:
            changed = (targets - unguarded[name]).abs().max(axis=1) > 1e-9
            for day in targets.index[changed]:
                # Remove one defensive month, retaining the correlation tilt.
                alternate = signals.copy()
                alternate[day] = unguarded[name].loc[day].to_dict()
                test = run_backtest(cfg, close, op, actions, fp, research_targets=alternate.__getitem__)
                print("omit", name, day.date(), test.metrics["scorecard_v4"]["total"])


if __name__ == "__main__":
    for early in (True, False):
        study(early)
