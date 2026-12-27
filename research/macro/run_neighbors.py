"""Neighbour check for the rank/percentile ERP variants (second pass).

Usage: python run_neighbors.py china|external
"""
from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M  # noqa: E402
import dxy_core as C  # noqa: E402

KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")


def configs():
    out = []
    for w, d, (hi, lo) in itertools.product((800, 900, 1000, 1100, 1200), (0.03, 0.05, 0.08),
                                           ((0.85, 0.15), (0.9, 0.1))):
        p = dict(m=w, delta=d, hi=hi, lo=lo)
        out.append(("erp_extreme", p, lambda ctx, base, p=p, market=None: M.erp_extreme_targets(
            ctx, base, market=market, window=p["m"], hi=p["hi"], lo=p["lo"], delta=p["delta"])))
    for w, lam in itertools.product((800, 1000, 1200), (0.15, 0.2, 0.3)):
        p = dict(m=w, lam=lam, sign=1)
        out.append(("erp_pct", p, lambda ctx, base, p=p, market=None: M.erp_percentile_targets(
            ctx, base, market=market, window=p["m"], lam=p["lam"], sign=1)))
    return out


def run_china():
    import dxy_core as D  # noqa: F811
    ds = [("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
          ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]
    rows = []
    for label, syms, early, preset in ds:
        ctx = D.make_china_ctx(syms, early)
        base_tg = D.china_targets(ctx, preset)
        base_m = D.summarize_row(D.evaluate_china(ctx, base_tg, preset))
        rows.append(dict(dataset=label, family="base", **base_m, error=None))
        print(label, "base", round(base_m["v4"], 2), flush=True)
        for fam, p, fn in configs():
            tg = fn(ctx, base_tg, market="cn")
            try:
                M.check_targets(tg)
                mm = D.summarize_row(D.evaluate_china(ctx, tg, preset))
                err = None
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}
                err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, family=fam, **p, **mm, error=err))
        print(label, "done", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro2_neighbors_china.csv", index=False)


def run_external():
    import dxy_external as E
    from _gc_robust import full_metrics  # noqa: F401

    panels = [("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
              ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
              ("cn_2005_2014", E.cn_2005_ctx, "cn")]
    rows = []
    for label, build, market in panels:
        ctx = build()
        base_tg = ctx["targets"]
        base_m = C.summarize_row(E.run_external(ctx, base_tg))
        rows.append(dict(dataset=label, family="base", **base_m, error=None))
        print(label, "base", round(base_m["v4"], 2), flush=True)
        t0 = time.time()
        for fam, p, fn in configs():
            tg = fn(ctx, base_tg, market=market)
            try:
                M.check_targets(tg)
                mm = C.summarize_row(E.run_external(ctx, tg))
                err = None
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}
                err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, family=fam, **p, **mm, error=err))
        print(label, "done", f"{time.time()-t0:.0f}s", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro2_neighbors_external.csv", index=False)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "china"
    if mode == "china":
        run_china()
    else:
        run_external()
