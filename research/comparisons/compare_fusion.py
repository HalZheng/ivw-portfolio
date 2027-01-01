"""Compare built-in presets under identical execution assumptions, including tail risk."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
from compare_defense import BASE, market_sample
from stress_candidates import SHOCKS

from ivw.backtest import run_backtest, with_preset
from ivw.observe import CANDIDATES


def main():
    for name, symbols, early in (
        ("current", (*BASE, "159985"), False),
        ("early proxies", ("511010", "510880", "518880", "513100"), True),
    ):
        cfg, close, opening, actions, *_, fingerprint = market_sample(list(symbols), early)
        print(name, "V2 V3 CAGR MDD turnover ES1 joint_selloff")
        for preset in (*CANDIDATES, "regime-4"):
            config = with_preset(cfg, Path("."), preset, execute="next_open")
            if early:
                if config.universe != BASE:
                    continue
                strategy = config.strategy
                if strategy.bond:
                    strategy = replace(strategy, bond=symbols[0])
                config = replace(config, universe=symbols, strategy=strategy)
            cols = list(config.universe)
            events = actions[actions.symbol.isin(cols)]
            result = run_backtest(config, close, opening, events, fingerprint)
            metrics = result.metrics
            daily = result.equity / result.equity.shift(fill_value=config.initial_cash) - 1
            es = daily.nsmallest(int(np.ceil(len(daily) / 100))).mean()
            shock = pd.Series(SHOCKS["joint_selloff"][:len(symbols)], index=symbols)
            worst = (result.weights[cols] @ shock[cols]).min()
            print(preset, metrics["scorecard_v4"]["total"], metrics["scorecard_v4"]["total"],
                  *(f"{metrics[k]:.2%}" for k in ("cagr", "max_drawdown", "annual_turnover")),
                  f"{es:.3%}", f"{worst:.2%}")


if __name__ == "__main__":
    main()
