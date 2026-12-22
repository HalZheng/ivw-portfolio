"""Recompute external validation scores under v4: US pool and 2005-2014 proxy."""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")
sys.path.insert(0, "src")
import pandas as pd
import numpy as np

from ivw.backtest import run_backtest
from ivw.data import ACTION_COLUMNS
import ivw.backtest as _bt
import ivw.strategy as _st


def install_us_calendar(index):
    idx = pd.DatetimeIndex(index).sort_values()
    def anchor(stamp, unit, anchor_name):
        end = pd.Timestamp(stamp) + pd.offsets.MonthEnd(0)
        pos = idx.searchsorted(end, side="right") - 1
        return idx[max(pos, 0)]
    def nxt(value):
        pos = idx.searchsorted(pd.Timestamp(value), side="right")
        return idx[pos] if pos < len(idx) else idx[-1] + pd.Timedelta(days=10)
    _bt.anchor_session = anchor
    _st.anchor_session = anchor
    _bt.next_session = nxt


def v4row(res, cfg):
    card = res.metrics["scorecard_v4"]
    vals = card["values"]
    return dict(v4=card["total"], cagr=100*res.metrics["cagr"], mdd=100*res.metrics["max_drawdown"],
                sharpe=res.metrics["sharpe"], turnover=100*res.metrics["annual_turnover"],
                underwater=int(vals["longest_underwater"]),
                worst_year=100*vals["worst_year"],
                worst3=100*vals["worst_three_year_cagr"],
                es1=100*vals["es_1"], days=len(res.equity),
                points=card["points"])


def main():
    # import helpers lazily to avoid old scorecard_v2 usage
    from _cross_market import run_pool, POOL, POOL_IEF
    for label, symbols in (("US TLT/SPY/GLD/QQQ", POOL), ("US IEF/SPY/GLD/QQQ", POOL_IEF)):
        close, out = run_pool(symbols)
        print(f"\n=== {label} ({close.index[0].date()}..{close.index[-1].date()}) ===")
        for name in ("classic-4", "guard-4", "guard-cash-4"):
            cfg, tg, res = out[name]
            r = v4row(res, cfg)
            print(f"{name:14s} v4 {r['v4']:6.2f} cagr {r['cagr']:6.2f} mdd {r['mdd']:7.2f} "
                  f"sharpe {r['sharpe']:.3f} to {r['turnover']:5.0f} uw {r['underwater']:4d} "
                  f"wy {r['worst_year']:6.2f} w3 {r['worst3']:6.2f} es1 {r['es1']:7.3f}")

    from _history_2005_2014 import build_panel, make_cfg, COLS
    from ivw.backtest import _target_weights
    panel = build_panel()
    install_us_calendar(panel.index)
    close = panel
    op = panel.copy()
    actions = pd.DataFrame(columns=ACTION_COLUMNS)
    idx = close.index
    days = idx[:-1][idx[:-1].month != idx[1:].month]
    start = idx[idx >= pd.Timestamp("2005-08-01")][0]
    end = idx[-1]
    days = days[(days >= start - pd.Timedelta(days=20)) & (days <= end)]
    print(f"\n=== CN 2005-2014 proxy ({start.date()}..{end.date()}) ===")
    for preset in ("classic-4", "guard-4", "guard-cash-4"):
        cfg = make_cfg(preset, COLS, start, end)
        targets = pd.DataFrame({d: _target_weights(cfg, close, actions, d) for d in days}).T
        targets = targets[[*COLS, "CASH"]]
        res = run_backtest(cfg, close, op, actions, "cn-2005-2014",
                           research_targets=targets.to_dict("index").__getitem__)
        r = v4row(res, cfg)
        print(f"{preset:14s} v4 {r['v4']:6.2f} cagr {r['cagr']:6.2f} mdd {r['mdd']:7.2f} "
              f"sharpe {r['sharpe']:.3f} to {r['turnover']:5.0f} uw {r['underwater']:4d} "
              f"wy {r['worst_year']:6.2f} w3 {r['worst3']:6.2f} es1 {r['es1']:7.3f}")

if __name__ == "__main__":
    main()
