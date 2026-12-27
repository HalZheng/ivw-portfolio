"""Final ERP parameter (W=1250, smooth=4, lam=0.30): yearly vs default and external checks."""
from __future__ import annotations
import json, sys
from dataclasses import replace
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M, dxy_core as C, dxy_external as E
from ivw.macro import erp_percentile_q
from _lab import config_for, run
from _gc_robust import full_metrics

W, S, LAM = 1250, 4, 0.30

def annual(eq):
    out = {}
    for y in sorted(set(eq.index.year)):
        s = eq[eq.index.year == y]
        prev = eq[eq.index < s.index[0]]
        start = prev.iloc[-1] if len(prev) else s.iloc[0]
        out[int(y)] = float(s.iloc[-1] / start - 1)
    return out

def main():
    out = {"date": "2026-12-27", "params": {"window": W, "smooth": S, "lam": LAM, "sign": 1,
           "signal": "CSI 000922 dividend yield minus prior-day China 10Y yield, rolling percentile"},
           "china": {}}
    for ds, syms, early, preset in [
            ("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
            ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]:
        ctx = C.make_china_ctx(syms, early); base = C.china_targets(ctx, preset)
        cfg = config_for(ctx, preset)
        q = pd.Series({d: erp_percentile_q(d, W, S) for d in base.index}, dtype=float)
        tg = M._erp_targets_from_signal(ctx, base, q, lam=LAM, sign=1)
        M.check_targets(tg)
        rb, rt = run(ctx, base, preset=preset), run(ctx, tg, preset=preset)
        ba, ta = annual(rb.equity), annual(rt.equity)
        years = sorted(ba)
        full = [y for y in years if y != 2026]
        rec = dict(
            years=[{"year": y, "default_return_pct": round(100 * ba[y], 2),
                    "overlay_return_pct": round(100 * ta[y], 2),
                    "diff_pp": round(100 * (ta[y] - ba[y]), 2)} for y in years],
            avg_year_diff_full_pp=float(np.mean([100 * (ta[y] - ba[y]) for y in full])),
            avg_year_diff_all_pp=float(np.mean([100 * (ta[y] - ba[y]) for y in years])),
            median_year_diff_full_pp=float(np.median([100 * (ta[y] - ba[y]) for y in full])),
            pos_years=int(sum(ta[y] > ba[y] for y in years)), n_years=len(years),
            metrics_base={k: float(v) for k, v in C.summarize_row(full_metrics(rb, cfg)).items()},
            metrics_overlay={k: float(v) for k, v in C.summarize_row(full_metrics(rt, cfg)).items()},
            weight_change_avg_pct=100 * float((tg - base).abs().mean().mean()),
            weight_change_max_pct=100 * float((tg - base).abs().max().max()),
        )
        for tag, cash, slip in [("stress_100k", 100000, 10), ("small_50k", 50000, 0)]:
            b = run(ctx, base, preset=preset, initial_cash=cash, slippage_bps=slip)
            t2 = run(ctx, tg, preset=preset, initial_cash=cash, slippage_bps=slip)
            rec[tag] = {"v4_base": float(b.metrics["scorecard_v4"]["total"]),
                        "v4_overlay": float(t2.metrics["scorecard_v4"]["total"]),
                        "dv4": float(t2.metrics["scorecard_v4"]["total"] - b.metrics["scorecard_v4"]["total"])}
        out["china"][ds] = rec
    # external panels
    out["external"] = {}
    for label, build, market in [
            ("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
            ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
            ("cn_2005_2014", E.cn_2005_ctx, "cn")]:
        ctx = build(); base = ctx["targets"]
        tg = M.erp_percentile_targets(ctx, base, market=market, window=W, lam=LAM, sign=1, smooth=S)
        M.check_targets(tg)
        bm = C.summarize_row(E.run_external(ctx, base)); tm = C.summarize_row(E.run_external(ctx, tg))
        out["external"][label] = {"v4_base": bm["v4"], "v4_overlay": tm["v4"], "dv4": tm["v4"] - bm["v4"],
                                  "cagr_base": bm["cagr"], "cagr_overlay": tm["cagr"],
                                  "mdd_base": bm["mdd"], "mdd_overlay": tm["mdd"],
                                  "turnover": tm["turnover"]}
    p = Path(__file__).resolve().parent / "results" / "summary_final.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8")
    print("wrote", p)

if __name__ == "__main__":
    main()
