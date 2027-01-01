"""Compare guard-4 with the volatility-spike cash defense on both research samples.

Run from the repository root after installing the project:

    python research/comparisons/compare_volatility_defense.py

Uses the cached price panels in out/research/ (same data and execution assumptions
as docs/CANDIDATES.md).  See docs/VOL-RISK-OFF.md for the interpretation.
"""
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from compare_defense import BASE, market_sample
from stress_candidates import SHOCKS

from ivw.backtest import _target_weights, run_backtest, with_preset

PRESETS = ("guard-4", "guard-cash-4")
EARLY = ("511010", "510880", "518880", "513100")


def study(early):
    symbols = EARLY if early else BASE
    cfg, close, op, actions, *_, fingerprint = market_sample(list(symbols), early)
    print("sample", "early" if early else "current", "data", fingerprint)
    days = close.index[:-1][close.index[:-1].month != close.index[1:].month]
    for preset in PRESETS:
        config = with_preset(cfg, Path("."), preset, execute="next_open")
        if early:
            strategy = config.strategy
            if strategy.bond:
                strategy = replace(strategy, bond=symbols[0])
            config = replace(config, universe=symbols, strategy=strategy)
        cols = list(config.universe)
        events = actions[actions.symbol.isin(cols)]
        dates = days[days >= config.start - pd.Timedelta(days=15)]
        targets = {d: _target_weights(config, close, events, d) for d in dates}
        results = {}
        for label, extra in (("standard", {}),
                             ("stress", dict(initial_cash=100_000, slippage_bps=10)),
                             ("delay", dict(execution_delay=1))):
            delay = extra.pop("execution_delay", 0)
            result = run_backtest(replace(config, **extra), close, op, events, fingerprint,
                                  research_targets=targets.__getitem__, execution_delay=delay)
            results[label] = result
        main = results["standard"]
        metrics = main.metrics
        daily = main.equity / main.equity.shift(fill_value=config.initial_cash) - 1
        es = daily.nsmallest(int(np.ceil(len(daily) / 100))).mean()
        shock = pd.Series(SHOCKS["joint_selloff"][:len(symbols)], index=symbols)
        selloff = (main.weights[cols] @ shock[cols]).min()
        print(preset, "v2", metrics["scorecard_v4"]["total"], "v3", metrics["scorecard_v4"]["total"],
              "cagr %.2f%%" % (100 * metrics["cagr"]),
              "mdd %.2f%%" % (100 * metrics["max_drawdown"]),
              "turnover %.1f%%" % (100 * metrics["annual_turnover"]),
              "underwater", metrics["scorecard_v4"]["values"]["longest_underwater"],
              "ES1 %.3f%%" % (100 * es), "selloff %.2f%%" % (100 * selloff),
              "stress v2", results["stress"].metrics["scorecard_v4"]["total"],
              "delay v2", results["delay"].metrics["scorecard_v4"]["total"], flush=True)


if __name__ == "__main__":
    study(True)
    study(False)
