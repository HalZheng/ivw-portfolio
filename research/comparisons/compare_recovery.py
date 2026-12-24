"""Compare correlation estimators and monthly re-entry rules against bonds90."""

from dataclasses import replace

import numpy as np
import pandas as pd
from compare_fusion_overlays import sample
from validate_research import window

from ivw.backtest import run_backtest
from ivw.strategy import cap_row


def tilts(base, returns):
    risky = base.columns[1:4]
    scores = {}
    for day in base.index:
        hist = returns.loc[:day, risky].tail(120)
        mid = hist.tail(90)
        clipped = mid.clip(-2 * mid.std(), 2 * mid.std(), axis=1)
        matrices = {
            "pearson": mid.corr(),
            "multi": (hist.tail(60).corr() + mid.corr() + hist.corr()) / 3,
            "rank": mid.rank().corr(),
            "clip": clipped.corr(),
            "ewma": hist.ewm(halflife=40).corr().tail(3).droplevel(0),
        }
        for name, matrix in matrices.items():
            scores.setdefault(name, {})[day] = matrix.sum(skipna=False) - 1
    for name, rows in scores.items():
        corr = pd.DataFrame(rows).T
        assert np.isfinite(corr).all().all()
        if name == "pearson":
            scores_to_try = {name: corr, "shrink": .75 * corr,
                             "smooth": corr.ewm(alpha=.5, adjust=False).mean()}
        else:
            scores_to_try = {name: corr}
        for label, score in scores_to_try.items():
            weights = base.copy()
            for day, row in score.iterrows():
                raw = base.loc[day, risky]
                weights.loc[day, risky] = raw.sum() * cap_row(raw * np.exp(-row), .45 / raw.sum())
            yield label, weights


def candidates(base, returns):
    yield "fusion-4", base, base
    risky = base.columns[1:4]
    daily = returns[risky]
    ratio = (daily.rolling(60).std() / daily.rolling(120).std()).loc[base.index]
    assert np.isfinite(ratio).all().all()
    hot = ratio.mean(axis=1) > 1.2
    repeat = hot.shift(fill_value=False)

    def recovered(n):
        return (daily.rolling(n).sum().loc[base.index] > 0).sum(axis=1) >= 2

    rebound = recovered(10)
    cuts = {
        "hold": .2 * hot,
        "half": hot * np.where(repeat, .1, .2),
        "reset": .2 * (hot & ~repeat),
        "rebound": .2 * (hot & ~(repeat & rebound)),
        "front": hot * np.where(repeat, .1, .3),
        "cap": hot * np.where(repeat & rebound, 0., 1.),
        "capHold": hot.astype(float),
        "capHalf": hot * np.where(repeat, .1, 1.),
    }
    bond = base.columns[0]
    for name, tilt in tilts(base, returns):
        rules = cuts.copy()
        if name == "shrink":
            for n in (5, 15, 20):
                rules[f"cap{n}"] = (hot & ~(repeat & recovered(n))).astype(float)
        for rule, cut in rules.items():
            weights = tilt.copy()
            weights[bond] = (base[bond] + cut * (.9 - base[bond])).clip(upper=.45)
            weights[risky] = tilt[risky].mul((.9 - weights[bond]) / (.9 - base[bond]), axis=0)
            yield f"{name}-{rule}", weights, tilt


def study(early):
    cfg, close, op, actions, fp, base, ret = sample(early)
    rows = {}
    windows = {}

    def run(targets, config=cfg, delay=0):
        return run_backtest(config, close, op, actions, fp,
                            research_targets=targets.to_dict("index").__getitem__, execution_delay=delay)

    for name, targets, tilt in candidates(base, ret):
        assert np.allclose(targets.sum(axis=1), 1) and np.allclose(targets.CASH, .1)
        assert targets.min().min() >= 0 and targets.max().max() <= .45 + 1e-10
        result = run(targets)
        card = result.metrics["scorecard_v4"]
        row = rows[name] = {"v2": card["total"]}
        if name in CHECKS:
            windows[name] = np.array([window(result, cfg, day) for day in result.equity.index[755:][::-63]])
            for key in ("cagr", "max_drawdown", "annual_turnover"):
                row[key] = round(100 * card["values"][key], 2)
            if name == "shrink-cap":
                bond = base.columns[0]
                for day in targets.index[targets[bond] > base[bond] + 1e-9]:
                    print("defense", day.date())
            stress = replace(cfg, initial_cash=100_000, slippage_bps=10)
            row["stress"] = run(targets, stress).metrics["scorecard_v4"]["total"]
            row["delay"] = run(targets, delay=1).metrics["scorecard_v4"]["total"]
            if early:
                alt = targets.copy()
                alt.loc["2020-02-28"] = tilt.loc["2020-02-28"]
                row["omit"] = run(alt).metrics["scorecard_v4"]["total"]
    for name, scores in windows.items():
        rows[name]["vs_fusion"] = int(sum(scores > windows["fusion-4"]))
        rows[name]["vs_bonds90"] = int(sum(scores > windows["pearson-hold"]))
    return pd.DataFrame(rows).T


CHECKS = {"fusion-4", "pearson-hold", "multi-front", "shrink-front", "multi-cap", "pearson-cap",
          "shrink-cap", "shrink-cap5", "shrink-cap15", "shrink-cap20", "shrink-capHold"}


if __name__ == "__main__":
    early, current = (study(flag) for flag in (True, False))
    table = pd.DataFrame({"early": early.v2, "current": current.v2, "sum": early.v2 + current.v2})
    print(table.sort_values("sum", ascending=False).to_string())
    for frame in (early, current):
        print(frame.dropna().to_string())
