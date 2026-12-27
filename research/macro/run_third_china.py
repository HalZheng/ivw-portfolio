"""Third pass: ERP refinements (partial-window coverage, smoothing, deadband, E/P) on China panels."""
from __future__ import annotations
import sys, time
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M, dxy_core as C

KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")

def configs():
    out = []
    for w, lam in [(w, l) for w in (800, 1000, 1200) for l in (0.15, 0.2, 0.3)]:
        p = dict(m=w, lam=lam, minp=250, smooth=1, band=0.0)
        out.append(("erp_partial", p, lambda c, b, p=p: M.erp_percentile_targets(
            c, b, market="cn", window=p["m"], lam=p["lam"], sign=1, min_periods=250)))
    for minp, lam in [(mp, l) for mp in (1000, 250) for l in (0.15, 0.2, 0.3)]:
        p = dict(m=1000, lam=lam, minp=minp, smooth=3, band=0.0)
        out.append(("erp_smooth", p, lambda c, b, p=p: M.erp_percentile_targets(
            c, b, market="cn", window=1000, lam=p["lam"], sign=1, min_periods=(p["minp"] if p["minp"] != 1000 else None), smooth=3)))
        p = dict(m=1000, lam=lam, minp=minp, smooth=1, band=0.2)
        out.append(("erp_band", p, lambda c, b, p=p: M.erp_percentile_targets(
            c, b, market="cn", window=1000, lam=p["lam"], sign=1, min_periods=(p["minp"] if p["minp"] != 1000 else None), band=0.2)))
    for w, lam in [(w, l) for w in (750, 1000) for l in (0.15, 0.3)]:
        p = dict(m=w, lam=lam, minp=250)
        out.append(("erp_ep", p, lambda c, b, p=p: M.cn_ep_percentile_targets(
            c, b, window=p["m"], lam=p["lam"], sign=1, min_periods=250)))
    return out

def main():
    ds = [("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
          ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]
    rows = []
    cfgs = configs(); print("configs", len(cfgs), flush=True)
    for label, syms, early, preset in ds:
        ctx = C.make_china_ctx(syms, early); base = C.china_targets(ctx, preset)
        bm = C.summarize_row(C.evaluate_china(ctx, base, preset))
        rows.append(dict(dataset=label, family="base", **bm, error=None))
        print(label, "base", round(bm["v4"], 2), flush=True)
        for fam, p, fn in cfgs:
            try:
                tg = fn(ctx, base); M.check_targets(tg)
                mm = C.summarize_row(C.evaluate_china(ctx, tg, preset)); err = None
            except Exception as exc:
                mm = {k: float("nan") for k in KEYS}; err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, family=fam, **p, **mm, error=err))
        print(label, "done", flush=True)
    pd.DataFrame(rows).to_csv("out/research/macro3_china.csv", index=False)

if __name__ == "__main__":
    main()
