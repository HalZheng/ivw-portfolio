"""Build the external-validation panels (US ETF pools, CN 2005-2014 proxy) with ctx dicts."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402,F401  (sets sys.path)
sys.path.insert(0, str(C.ROOT / "research" / "validation"))

from ivw.backtest import _target_weights, run_backtest  # noqa: E402
from ivw.data import ACTION_COLUMNS  # noqa: E402


def us_ctx(symbols, start="2006-01-03", end="2026-11-30"):
    from _cross_market import build_pool, install_us_calendar, make_cfg

    symbols = tuple(symbols)
    close, op = build_pool(symbols)
    install_us_calendar(close.index)
    actions = pd.DataFrame(columns=ACTION_COLUMNS)
    idx = close.index
    days = idx[:-1][idx[:-1].month != idx[1:].month]
    days = days[(days >= pd.Timestamp(start) - pd.Timedelta(days=20)) & (days <= pd.Timestamp(end))]
    cfg = make_cfg("guard-4", symbols, start, end)
    targets = pd.DataFrame({d: _target_weights(cfg, close, actions, d) for d in days}).T
    targets = targets[[*symbols, "CASH"]]
    return dict(symbols=symbols, close=close, op=op, actions=actions, total=close,
                cfg=cfg, targets=targets, fp="yahoo-us", days=list(days))


def cn_2005_ctx(start="2005-08-01", end="2014-12-31"):
    from _history_2005_2014 import build_panel, install_us_calendar, make_cfg, COLS

    panel = build_panel()
    install_us_calendar(panel.index)
    close = panel
    op = panel.copy()
    actions = pd.DataFrame(columns=ACTION_COLUMNS)
    idx = close.index
    days = idx[:-1][idx[:-1].month != idx[1:].month]
    start_ts = idx[idx >= pd.Timestamp(start)][0]
    end_ts = idx[-1]
    days = days[(days >= start_ts - pd.Timedelta(days=20)) & (days <= end_ts)]
    cfg = make_cfg("guard-4", COLS, start_ts, end_ts)
    targets = pd.DataFrame({d: _target_weights(cfg, close, actions, d) for d in days}).T
    targets = targets[[*COLS, "CASH"]]
    return dict(symbols=tuple(COLS), close=close, op=op, actions=actions, total=close,
                cfg=cfg, targets=targets, fp="cn-2005-2014", days=list(days))


def run_external(ctx, targets):
    from _gc_robust import full_metrics

    res = run_backtest(ctx["cfg"], ctx["close"], ctx["op"], ctx["actions"], ctx["fp"],
                       research_targets=targets.to_dict("index").__getitem__)
    return full_metrics(res, ctx["cfg"])
