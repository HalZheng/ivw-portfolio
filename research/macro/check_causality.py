"""Check that real-yield and ERP overlays do not use future data (truncation test)."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M  # noqa: E402
import dxy_core as D  # noqa: E402


def main():
    syms = ("511270", "515450", "518880", "513100")
    ctx = D.make_china_ctx(syms, False)
    base = D.china_targets(ctx, "guard-4-515450")

    def build(c, b):
        return {
            "ry_gold_growth": M.ry_tilt_targets(c, b, m=60, lam=0.2, mode="gold_growth", sign=1),
            "ry_risk_vs_bond": M.ry_tilt_targets(c, b, m=60, lam=0.2, mode="risk_vs_bond", sign=1),
            "erp_tilt": M.erp_tilt_targets(c, b, market="cn", window=500, lam=0.2, sign=1),
        }

    full = build(ctx, base)
    orig_ry, orig_tr, orig_dy = M.load_real_yield, M.load_treasury, M.load_cn_dividend_yield
    worst = 0.0
    try:
        for cutoff in ("2021-12-31", "2022-09-30", "2024-06-28", "2026-11-30"):
            cut = pd.Timestamp(cutoff)
            M.load_real_yield = lambda cut=cut: orig_ry().loc[:cut]
            M.load_treasury = lambda cut=cut: orig_tr().loc[:cut]
            M.load_cn_dividend_yield = lambda cut=cut: orig_dy().loc[:cut]
            ctx_cut = dict(ctx)
            ctx_cut["total"] = ctx["total"].loc[:cut]
            part = build(ctx_cut, base.loc[:cut])
            for name in full:
                diff = float((part[name] - full[name].loc[:cut]).abs().max().max())
                worst = max(worst, diff)
                print(f"{cutoff} {name}: max abs diff {diff:.2e}")
    finally:
        M.load_real_yield, M.load_treasury, M.load_cn_dividend_yield = orig_ry, orig_tr, orig_dy
    if worst > 1e-12:
        raise SystemExit(f"non-causal differences detected: {worst:.2e}")
    print("all macro overlay targets identical under truncation; max diff", f"{worst:.2e}")


if __name__ == "__main__":
    main()
