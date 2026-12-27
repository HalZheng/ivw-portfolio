"""Truncation causality check for the second-pass overlays (percentile/level/China real yield)."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M  # noqa: E402
import dxy_core as D  # noqa: E402


def build(ctx, base):
    return {
        "ry_defense": M.ry_defense_targets(ctx, base, m=60, z_thr=1.0, mode="defense"),
        "ry_derisk": M.ry_defense_targets(ctx, base, m=60, z_thr=0.5, mode="derisk", k=0.5),
        "ry_level": M.ry_level_targets(ctx, base, window=750, lam=0.2, mode="gold_growth", sign=1),
        "erp_pct": M.erp_percentile_targets(ctx, base, market="cn", window=750, lam=0.2, sign=1),
        "erp_extreme": M.erp_extreme_targets(ctx, base, market="cn", window=750, delta=0.05),
        "erp_smooth": M.erp_percentile_targets(ctx, base, market="cn", window=1000, lam=0.3, sign=1, smooth=3),
        "erp_partial": M.erp_percentile_targets(ctx, base, market="cn", window=1000, lam=0.2, sign=1, min_periods=250),
        "erp_trend": M.erp_percentile_trend_targets(ctx, base, market="cn", window=1000, lam=0.2, sign=1, trend_ma=200, trend_mode="long"),
        "cn_ry": M.cn_ry_targets(ctx, base, m=120, kind="change", lam=0.2, mode="risk_vs_bond", sign=1),
    }


def clear_caches():
    for name in ("load_real_yield", "load_treasury", "load_cn_dividend_yield", "load_us_dividend_yield",
                 "equity_bond_spread", "load_cpi", "load_cn_real_yield", "_erp_percentile"):
        fn = getattr(M, name)
        if hasattr(fn, "cache_clear"):
            fn.cache_clear()


def main():
    syms = ("511270", "515450", "518880", "513100")
    ctx = D.make_china_ctx(syms, False)
    base = D.china_targets(ctx, "guard-4-515450")
    clear_caches()
    full = build(ctx, base)
    orig = {n: getattr(M, n) for n in ("load_real_yield", "load_treasury", "load_cn_dividend_yield",
                                       "load_cpi", "load_cn_real_yield", "equity_bond_spread",
                                       "_erp_percentile")}
    worst = 0.0
    try:
        for cutoff in ("2021-12-31", "2022-09-30", "2024-06-28", "2026-11-30"):
            cut = pd.Timestamp(cutoff)
            M.load_real_yield = lambda cut=cut: orig["load_real_yield"]().loc[:cut]
            M.load_treasury = lambda cut=cut: orig["load_treasury"]().loc[:cut]
            M.load_cn_dividend_yield = lambda cut=cut: orig["load_cn_dividend_yield"]().loc[:cut]
            M.load_cpi = lambda cut=cut: orig["load_cpi"]().loc[:cut + pd.Timedelta(days=15)]
            M.load_cn_real_yield = lambda cut=cut: orig["load_cn_real_yield"]().loc[:cut]
            # derived cached series must be rebuilt from the truncated inputs
            M.equity_bond_spread.cache_clear()
            M._erp_percentile.cache_clear()
            ctx_cut = dict(ctx)
            ctx_cut["total"] = ctx["total"].loc[:cut]
            part = build(ctx_cut, base.loc[:cut])
            for name in full:
                diff = float((part[name] - full[name].loc[:cut]).abs().max().max())
                worst = max(worst, diff)
                print(f"{cutoff} {name}: max abs diff {diff:.2e}")
    finally:
        for k, v in orig.items():
            setattr(M, k, v)
        clear_caches()
    if worst > 1e-12:
        raise SystemExit(f"non-causal differences detected: {worst:.2e}")
    print("all second-pass overlay targets identical under truncation; max diff", f"{worst:.2e}")


if __name__ == "__main__":
    main()
