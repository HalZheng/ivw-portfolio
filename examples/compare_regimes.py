"""Month-end market regimes and feedback from each simulated account's own NAV."""

from dataclasses import replace

import numpy as np
import pandas as pd
from compare_fusion_overlays import sample
from compare_tail import variants
from validate_research import window

from ivw.backtest import run_backtest
from ivw.regimes import account_states, market_states
from ivw.strategy import cap_row


def allocate(base, states, boost, calm=0, ceiling=.45):
    bond, *risky = base.columns[:-1]
    new = base.copy()
    for day, state in states.items():
        old = base.at[day, bond]
        target = {"normal": min(ceiling, max(.09, old - calm)), "panic": (old + .45) / 2, "crisis": .45,
                  "repair": min(.45, max(.09, old - boost))}[state]
        if abs(target - old) < 1e-10:
            continue
        new.at[day, bond] = target
        new.loc[day, risky] = (.9 - target) * cap_row(base.loc[day, risky], .45 / (.9 - target))
    assert np.allclose(new.sum(axis=1), 1) and np.allclose(new.CASH, .1)
    assert new.min().min() >= 0 and new.max().max() <= .45 + 1e-10
    return new


def simulate(cfg, data, base, market, threshold, boost, calm=0, confirm=False, ceiling=.45,
             *, delay=0, omit=None):
    targets = allocate(base, market, boost, calm, ceiling)
    if omit is not None:
        targets.loc[omit] = base.loc[omit]
    # The engine schedules all targets before execution. Replay until every decision
    # agrees with its own NAV history. Each pass fixes at least one more month.
    for _ in range(len(base) + 1):
        result = run_backtest(cfg, *data, research_targets=targets.to_dict("index").__getitem__,
                              execution_delay=delay)
        if not threshold:
            return result, targets
        own = account_states(result.equity, cfg.initial_cash, base.index, threshold)
        states = market.where(own == "normal", own)
        states[market == "crisis"] = "crisis"
        if confirm:
            alert = ("panic", "crisis")
            states = market.where(market.isin(alert) & own.isin(alert), "normal")
        updated = allocate(base, states, boost, calm, ceiling)
        if omit is not None:
            updated.loc[omit] = base.loc[omit]
        if updated.equals(targets):
            return result, targets
        targets = updated
    raise RuntimeError("NAV replay did not converge")


def study(early):
    cfg, close, op, actions, fp, base, ret = sample(early)
    data = close, op, actions, fp
    pools = {name: w for name, w in variants(base, ret) if name in ("multi-cap", "active3-extra-120")}
    anchor = pools["active3-extra-120"]
    normal = pd.Series("normal", index=base.index)
    markets = {n: market_states(ret[base.columns[1:4]], base.index, n) for n in (20, 40, 60)}
    cases = {"tail": (anchor, normal, 0, 0), "multi": (pools["multi-cap"], normal, 0, 0)}
    for boost in (0, .1, -.05):
        for n, state in markets.items():
            cases[f"market{n}/{boost}"] = anchor, state, 0, boost
        for threshold in (.02, .03, .04):
            cases[f"nav{threshold}/{boost}"] = anchor, normal, threshold, boost
            cases[f"both{threshold}/{boost}"] = anchor, markets[60], threshold, boost
    for n in (20, 60):
        for threshold in (.02, .03, .04):
            cases[f"confirm{n}/{threshold}"] = anchor, markets[n], threshold, 0, 0, True
        for calm in (.025, .05):
            cases[f"calm{n}/{calm}"] = anchor, markets[n], 0, 0, calm
            cases[f"calmNav{n}/{calm}"] = anchor, markets[n], .04, 0, calm
    for threshold in (.035, .045, .05):
        cases[f"nav{threshold}/0"] = anchor, normal, threshold, 0
    cases["flat5"] = anchor, normal, 0, 0, .05
    for cap in (.30, .35, .40):
        for name, market, threshold in (("flat", normal, 0), ("limit", markets[60], 0),
                                        ("limitNav", markets[60], .04)):
            cases[f"{name}/{cap}"] = anchor, market, threshold, 0, 0, False, cap
    rows = {}
    for name, args in cases.items():
        result, targets = simulate(cfg, data, *args)
        card = result.metrics["scorecard_v2"]
        scores = np.array([window(result, cfg, day) for day in result.equity.index[755:][::-63]])
        if name == "tail":
            reference = scores
        daily = result.equity / result.equity.shift(fill_value=cfg.initial_cash) - 1
        row = rows[name] = {"v2": card["total"], "wins": sum(scores > reference),
                            "changed": ((targets - anchor).abs().max(axis=1) > 1e-9).sum(),
                            "underwater": card["values"]["longest_underwater"],
                            "ES1": daily.nsmallest(int(np.ceil(len(daily) / 100))).mean() * 100}
        for key in ("cagr", "max_drawdown", "annual_turnover"):
            row[key] = 100 * card["values"][key]
        if name in ("tail", "calmNav60/0.05", "confirm60/0.04", "flat5", "calm60/0.05",
                    "nav0.04/0", "market60/0", "market20/-0.05") or name.startswith("limitNav"):
            stress = replace(cfg, initial_cash=100_000, slippage_bps=10)
            for label, config, delay in (("stress", stress, 0), ("delay", cfg, 1)):
                test, _ = simulate(config, data, *args, delay=delay)
                row[label] = test.metrics["scorecard_v2"]["total"]
            if early:
                test, _ = simulate(cfg, data, *args, omit=pd.Timestamp("2015-06-30"))
                row["omit"] = test.metrics["scorecard_v2"]["total"]
    return pd.DataFrame(rows).T


if __name__ == "__main__":
    early, current = (study(flag) for flag in (True, False))
    print(early.round(3).to_string())
    print(current.round(3).to_string())
    print((early.v2 + current.v2).sort_values(ascending=False))
