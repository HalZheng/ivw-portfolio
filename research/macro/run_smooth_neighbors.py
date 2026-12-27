"""Neighbour check for the smoothed percentile ERP variant (full window only)."""
from __future__ import annotations
import sys, time
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M, dxy_core as C
KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")

def configs():
    return [("erp_smooth_nb", dict(m=w, lam=l, smooth=s),
             lambda c, b, w=w, l=l, s=s, market=None: M.erp_percentile_targets(
                 c, b, market=market, window=w, lam=l, sign=1, smooth=s))
            for w in (800, 1000, 1200) for s in (2, 3, 4) for l in (0.15, 0.2, 0.3)]

def run_china():
    ds = [("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
          ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]
    rows = []
    for label, syms, early, preset in ds:
        ctx = C.make_china_ctx(syms, early); base = C.china_targets(ctx, preset)
        bm = C.summarize_row(C.evaluate_china(ctx, base, preset)); rows.append(dict(dataset=label, family="base", **bm))
        print(label, "base", round(bm["v4"], 2), flush=True)
        for fam, p, fn in configs():
            try:
                tg = fn(ctx, base, market="cn"); M.check_targets(tg)
                mm = C.summarize_row(C.evaluate_china(ctx, tg, preset))
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}
            rows.append(dict(dataset=label, family=fam, **p, **mm))
        print(label, "done", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro4_smooth_china.csv", index=False)

def run_external():
    import dxy_external as E
    panels = [("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
              ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
              ("cn_2005_2014", E.cn_2005_ctx, "cn")]
    rows = []
    for label, build, market in panels:
        ctx = build(); base = ctx["targets"]
        bm = C.summarize_row(E.run_external(ctx, base)); rows.append(dict(dataset=label, family="base", **bm))
        print(label, "base", round(bm["v4"], 2), flush=True)
        for fam, p, fn in configs():
            try:
                tg = fn(ctx, base, market=market); M.check_targets(tg)
                mm = C.summarize_row(E.run_external(ctx, tg))
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}
            rows.append(dict(dataset=label, family=fam, **p, **mm))
        print(label, "done", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro4_smooth_external.csv", index=False)

if __name__ == "__main__":
    run_china() if sys.argv[1] == "china" else run_external()
