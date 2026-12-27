"""Third pass ERP refinements on the three external panels."""
from __future__ import annotations
import sys, time
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M, dxy_core as C, dxy_external as E

KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")

def configs(market):
    out = []
    for w, lam in [(w, l) for w in (800, 1000, 1200) for l in (0.15, 0.2, 0.3)]:
        p = dict(m=w, lam=lam, minp=250, smooth=1, band=0.0)
        out.append(("erp_partial", p, lambda c, b, p=p, market=market: M.erp_percentile_targets(
            c, b, market=market, window=p["m"], lam=p["lam"], sign=1, min_periods=250)))
    for minp, lam in [(mp, l) for mp in (1000, 250) for l in (0.15, 0.2, 0.3)]:
        p = dict(m=1000, lam=lam, minp=minp, smooth=3, band=0.0)
        out.append(("erp_smooth", p, lambda c, b, p=p, market=market: M.erp_percentile_targets(
            c, b, market=market, window=1000, lam=p["lam"], sign=1, min_periods=(p["minp"] if p["minp"] != 1000 else None), smooth=3)))
        p = dict(m=1000, lam=lam, minp=minp, smooth=1, band=0.2)
        out.append(("erp_band", p, lambda c, b, p=p, market=market: M.erp_percentile_targets(
            c, b, market=market, window=1000, lam=p["lam"], sign=1, min_periods=(p["minp"] if p["minp"] != 1000 else None), band=0.2)))
    if market == "cn":
        for w, lam in [(w, l) for w in (750, 1000) for l in (0.15, 0.3)]:
            p = dict(m=w, lam=lam, minp=250)
            out.append(("erp_ep", p, lambda c, b, p=p: M.cn_ep_percentile_targets(
                c, b, window=p["m"], lam=p["lam"], sign=1, min_periods=250)))
    return out

def main():
    panels = [("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
              ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
              ("cn_2005_2014", E.cn_2005_ctx, "cn")]
    rows = []
    for label, build, market in panels:
        ctx = build(); base = ctx["targets"]
        bm = C.summarize_row(E.run_external(ctx, base))
        rows.append(dict(dataset=label, family="base", **bm, error=None))
        print(label, "base", round(bm["v4"], 2), flush=True)
        t0 = time.time(); cfgs = configs(market)
        for fam, p, fn in cfgs:
            try:
                tg = fn(ctx, base); M.check_targets(tg)
                mm = C.summarize_row(E.run_external(ctx, tg)); err = None
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}; err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, family=fam, **p, **mm, error=err))
        print(label, "done", len(cfgs), f"{time.time()-t0:.0f}s", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro3_external.csv", index=False)

if __name__ == "__main__":
    main()
