"""Check that DXY overlays do not use future data.

For several cut-off dates, truncate both the asset panel and the DXY series at
the cut-off and recompute overlay targets for all signal dates up to it; the
result must match the full-sample computation exactly.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402


def build(ctx, base, specs):
    return {
        "tilt_beta_w250_m250_l0.2": C.tilt_targets(ctx, base, corr_window=250, mom_window=250,
                                                   lam=0.2, kind="beta", scope="risky"),
        "derisk_all_m250_thr1_k0.4": C.derisk_targets(ctx, base, mom_window=250, k=0.4, threshold=1.0),
        "corrpen_w60_g-0.4": C.corr_penalty_targets(ctx, base, corr_window=60, gamma=-0.4,
                                                    scope="risky"),
    }


def main():
    syms = ("511270", "515450", "518880", "513100")
    ctx = C.make_china_ctx(syms, False)
    base = C.china_targets(ctx, "guard-4-515450")
    full = build(ctx, base, None)
    worst = 0.0
    for cutoff in ("2021-12-31", "2022-09-30", "2024-06-28", "2026-11-30"):
        cut = pd.Timestamp(cutoff)
        # Truncated panel: only rows and columns dated on or before the cut-off.
        ctx_cut = dict(ctx)
        ctx_cut["total"] = ctx["total"].loc[:cut]
        base_cut = base.loc[:cut]
        # Truncated DXY: patch the module-global series for the duration of the call.
        saved = C.DXY
        C.DXY = saved.loc[:cut]
        try:
            part = build(ctx_cut, base_cut, None)
        finally:
            C.DXY = saved
        for name in full:
            diff = (part[name] - full[name].loc[:cut]).abs().max().max()
            worst = max(worst, float(diff))
            print(f"{cutoff} {name}: max abs diff {diff:.2e}")
    if worst > 1e-12:
        raise SystemExit(f"non-causal differences detected: {worst:.2e}")
    print("all overlay targets identical under truncation; max diff", f"{worst:.2e}")


if __name__ == "__main__":
    main()
