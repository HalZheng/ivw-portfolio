"""Fine grid + year-by-year analysis for the percentile ERP overlay on China panels."""
from __future__ import annotations
import itertools, sys, time
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M, dxy_core as C
from _lab import config_for, run

KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")

def annual_returns(equity):
    m = equity.resample("ME").last()
    yr = m.groupby(m.index.year).last() / m.groupby(m.index.year).first() - 1
    # first month return needs previous year-end; compute directly from equity by year boundaries
    out = {}
    for y in sorted(set(equity.index.year)):
        s = equity[equity.index.year == y]
        prev = equity[equity.index < s.index[0]]
        start = prev.iloc[-1] if len(prev) else s.iloc[0]
        out[int(y)] = float(s.iloc[-1] / start - 1)
    return out

def main():
    ds = [("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
          ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]
    cfg = {}
    for label, syms, early, preset in ds:
        ctx = C.make_china_ctx(syms, early); base = C.china_targets(ctx, preset)
        rb = run(ctx, base, preset=preset)
        cfg[label] = dict(ctx=ctx, base=base, preset=preset, rb=rb,
                          by=annual_returns(rb.equity),
                          bm=C.summarize_row(C.evaluate_china(ctx, base, preset)))
    rows = []
    for w, s, lam in itertools.product((750, 1000, 1250, 1500), (2, 3, 4, 6), (0.2, 0.25, 0.3, 0.35, 0.4, 0.5)):
        rec = dict(w=w, smooth=s, lam=lam)
        ok = True
        yearly_diff = {}
        for label in ("cur515450", "earlyprox"):
            c = cfg[label]
            tg = M.erp_percentile_targets(c["ctx"], c["base"], market="cn", window=w, lam=lam, sign=1, smooth=s)
            try:
                M.check_targets(tg)
                rt = run(c["ctx"], tg, preset=c["preset"])
            except Exception as exc:
                rec["error"] = f"{type(exc).__name__}: {exc}"; ok = False; break
            m = C.summarize_row(C.evaluate_china(c["ctx"], tg, c["preset"]))
            for k in ("v4", "cagr", "mdd", "turnover", "sharpe"):
                rec[f"{label}_{k}"] = m[k]
            rec[f"{label}_dv4"] = m["v4"] - c["bm"]["v4"]
            ny = annual_returns(rt.equity)
            for y, v in ny.items():
                yearly_diff[y] = v - c["by"][y]
        if not ok:
            rows.append(rec); continue
        for y, v in yearly_diff.items():
            rec[f"y{y}"] = round(100 * v, 3)
        full_years = [y for y in yearly_diff if y != 2026]
        vals = np.array([yearly_diff[y] for y in full_years]) * 100
        vals_all = np.array(list(yearly_diff.values())) * 100
        rec.update(avg_year_diff_full=float(vals.mean()), median_year_diff_full=float(np.median(vals)),
                   min_year_diff=float(vals_all.min()), max_year_diff=float(vals_all.max()),
                   pos_years=int((vals_all > 0).sum()), n_years=int(len(vals_all)),
                   avg_year_diff_all=float(vals_all.mean()))
        rows.append(rec)
        print(f"w{w} s{s} l{lam:.2f}: avgFull {rec['avg_year_diff_full']:+.3f}% pos {rec['pos_years']}/{rec['n_years']} "
              f"main dV4 {rec['cur515450_dv4']:+.2f} early dV4 {rec['earlyprox_dv4']:+.2f}", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/macro_final_erp.csv", index=False)
    print("wrote", len(df))

if __name__ == "__main__":
    main()
