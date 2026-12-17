"""Reproduce fusion-4 on the current ETF basket and the earlier proxy basket."""

from dataclasses import replace
from pathlib import Path

from compare_defense import BASE, market_sample

from ivw.backtest import run_backtest, with_preset


def main():
    for name, symbols, early in (
        ("current", BASE, False),
        ("early proxies", ("511010", "510880", "518880", "513100"), True),
    ):
        config, close, opening, actions, _, _, _, _, fingerprint = market_sample(list(symbols), early)
        config = with_preset(config, Path("."), "fusion-4")
        if early:
            config = replace(config, universe=symbols, strategy=replace(config.strategy, bond=symbols[0]))
        metrics = run_backtest(config, close, opening, actions, fingerprint).metrics
        print(
            f"{name}: V2 {metrics['scorecard_v2']['total']:.2f}, "
            f"CAGR {metrics['cagr']:.2%}, max drawdown {metrics['max_drawdown']:.2%}, "
            f"annual turnover {metrics['annual_turnover']:.2%}"
        )


if __name__ == "__main__":
    main()
