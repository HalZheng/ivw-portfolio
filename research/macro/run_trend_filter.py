"""Test ERP-percentile tilt gated by dividend asset price trend (long-only gate vs both)."""
from __future__ import annotations
import sys, time
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M, dxy_core as C

KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")


def run_china():
    ds = [("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
          ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]
    rows = []
    for label, syms, early, preset in ds:
        ctx = C.make_china_ctx(syms, early); base = C.china_targets(ctx, preset)
        bm = C.summarize_row(C.evaluate_china(ctx, base, preset))
        rows.append(dict(dataset=label, family="base", **bm, error=None))
        print(label, "base", round(bm["v4"], 2), flush=True)
        for w, minp, lam, mode, ma in [(w, mp, l, mo, ma) for w in (1000,) for mp in (1000, 250)
                                      for l in (0.15, 0.2, 0.3) for mo in ("long", "both") for ma in (200,)]:
            p = dict(m=w, lam=lam, minp=minp, mode=mode, ma=ma)
            try:
                tg = M.erp_percentile_trend_targets(ctx, base, market="cn", window=w, lam=lam,
                                                    sign=1, min_periods=(None if minp == w else minp),
                                                    trend_ma=ma, trend_mode=mode)
                M.check_targets(tg)
                mm = C.summarize_row(C.evaluate_china(ctx, tg, preset)); err = None
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}; err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, family="erp_trend", **p, **mm, error=err))
        print(label, "done", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro4_china.csv", index=False)


def run_external():
    import dxy_external as E
    panels = [("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
              ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
              ("cn_2005_2014", E.cn_2005_ctx, "cn")]
    rows = []
    for label, build, market in panels:
        ctx = build(); base = ctx["targets"]
        bm = C.summarize_row(E.run_external(ctx, base))
        rows.append(dict(dataset=label, family="base", **bm, error=None))
        print(label, "base", round(bm["v4"], 2), flush=True)
        for w, minp, lam, mode, ma in [(w, mp, l, mo, ma) for w in (1000,) for mp in (1000, 250)
                                      for l in (0.15, 0.2, 0.3) for mo in ("long", "both") for ma in (200,)]:
            p = dict(m=w, lam=lam, minp=minp, mode=mode, ma=ma)
            try:
                tg = M.erp_percentile_trend_targets(ctx, base, market=market, window=w, lam=lam,
                                                    sign=1, min_periods=(None if minp == w else minp),
                                                    trend_ma=ma, trend_mode=mode)
                M.check_targets(tg)
                mm = C.summarize_row(E.run_external(ctx, tg)); err = None
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}; err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, family="erp_trend", **p, **mm, error=err))
        print(label, "done", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro4_external.csv", index=False)


if __name__ == "__main__":
    if sys.argv[1] == "china":
        run_china()
    else:
        run_external()
