"""No-trade band / partial rebalancing experiments (Garleanu-Pedersen style)."""
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research/vol-risk-off")
sys.path.insert(0, "out/research")
from _lab import config_for, load, run, summarize, targets_for  # noqa: E402


def band_targets(ctx, base, band, lam=1.0, mode="portfolio", preset="guard-4", max_iter=8):
    """Iteratively build state-dependent targets: trade only when drift exceeds band."""
    cols = [c for c in base.columns if c != "CASH"]
    targets = base.copy()
    result = run(ctx, targets, preset=preset)
    for _ in range(max_iter):
        weights = result.weights.copy()
        weights.index = pd.to_datetime(weights.index)
        new = base.copy()
        for day in base.index:
            if day not in weights.index:
                continue
            w_cur = weights.loc[day, cols].astype(float)
            w_tgt = base.loc[day, cols].astype(float)
            drift = (w_cur - w_tgt).abs()
            if mode == "portfolio":
                if drift.max() <= band:
                    new.loc[day, cols] = w_cur
                elif lam < 1.0:
                    new.loc[day, cols] = w_cur + lam * (w_tgt - w_cur)
            else:
                move = drift > band
                new.loc[day, cols] = np.where(move, w_cur + lam * (w_tgt - w_cur), w_cur)
            new.loc[day, "CASH"] = 1.0 - new.loc[day, cols].sum()
        if (new - targets).abs().max().max() < 1e-6:
            targets = new
            break
        targets = new
        result = run(ctx, targets, preset=preset)
    return targets, result


if __name__ == "__main__":
    for early in (False, True):
        ctx = load(early)
        base = targets_for(ctx, "guard-4")
        ref_result = run(ctx, base)
        cfg = config_for(ctx, "guard-4")
        from validate_research import window
        reference = np.array([window(ref_result, cfg, d) for d in ref_result.equity.index[755:][::-63]])
        print("=" * 20, "early" if early else "current")
        print("base", summarize(ref_result, cfg, reference))
        for band in (0.02, 0.03, 0.05, 0.08):
            for lam in (1.0, 0.5):
                t, res = band_targets(ctx, base, band, lam)
                row = summarize(res, cfg, reference)
                changed = int(((t - base).abs().max(axis=1) > 1e-9).sum())
                print(f"band={band} lam={lam} changed={changed}", row, flush=True)
