"""Shared experiment harness for the strategy breakthrough study."""
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "examples")
from compare_defense import BASE, market_sample  # noqa: E402
from validate_research import window  # noqa: E402

from ivw.backtest import _target_weights, run_backtest, with_preset  # noqa: E402

EARLY = ("511010", "510880", "518880", "513100")
FOLDER = Path("out/research")


def load(early, extra=()):
    symbols = tuple(EARLY if early else BASE) + tuple(extra)
    cfg, close, op, actions, total, ret, vol, days, fp = market_sample(list(symbols), early)
    return dict(early=early, symbols=symbols, cfg=cfg, close=close, op=op, actions=actions,
                total=total, ret=ret, vol=vol, days=list(days), fp=fp)


def config_for(ctx, preset):
    cfg = with_preset(ctx["cfg"], Path("."), preset, execute="next_open")
    if ctx["early"]:
        strategy = cfg.strategy
        if strategy.bond:
            strategy = replace(strategy, bond=ctx["symbols"][0])
        cfg = replace(cfg, universe=ctx["symbols"], strategy=strategy)
    return cfg


def targets_for(ctx, preset):
    """Monthly target weights for a preset, cached on disk."""
    path = FOLDER / f"_lab_{'early' if ctx['early'] else 'current'}_{preset}.csv"
    if path.exists():
        frame = pd.read_csv(path, index_col=0, parse_dates=[0])
        return frame
    cfg = config_for(ctx, preset)
    cols = list(cfg.universe)
    events = ctx["actions"][ctx["actions"].symbol.isin(cols)]
    frame = pd.DataFrame({d: _target_weights(cfg, ctx["close"], events, d) for d in ctx["days"]}).T
    frame = frame[[*cols, "CASH"]]
    frame.to_csv(path)
    return frame


def run(ctx, targets, *, preset="guard-4", initial_cash=None, slippage_bps=None, delay=0):
    cfg = config_for(ctx, preset)
    if initial_cash is not None:
        cfg = replace(cfg, initial_cash=initial_cash)
    if slippage_bps is not None:
        cfg = replace(cfg, slippage_bps=slippage_bps)
    cols = list(cfg.universe)
    events = ctx["actions"][ctx["actions"].symbol.isin(cols)]
    return run_backtest(cfg, ctx["close"], ctx["op"], events, ctx["fp"],
                        research_targets=targets.to_dict("index").__getitem__, execution_delay=delay)


def summarize(result, cfg, reference=None):
    card = result.metrics["scorecard_v2"]
    v3 = result.metrics["scorecard_v3"]
    daily = result.equity / result.equity.shift(fill_value=cfg.initial_cash) - 1
    row = dict(v2=card["total"], v3=v3["total"],
               cagr=100 * card["values"]["cagr"], mdd=100 * card["values"]["max_drawdown"],
               sharpe=card["values"]["sharpe"], turnover=100 * card["values"]["annual_turnover"],
               underwater=card["values"]["longest_underwater"],
               worst_year=100 * card["values"]["worst_year"],
               worst3=100 * card["values"]["worst_three_year_cagr"],
               ES1=100 * daily.nsmallest(int(np.ceil(len(daily) / 100))).mean(),
               ES5=100 * daily.nsmallest(int(np.ceil(len(daily) / 20))).mean())
    if reference is not None:
        scores = np.array([window(result, cfg, day) for day in result.equity.index[755:][::-63]])
        row["wins"] = int(sum(scores > reference))
        row["rolling_min"] = float(scores.min())
    return row
