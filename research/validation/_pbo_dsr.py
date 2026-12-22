"""PBO (CSCV) and Deflated Sharpe on the round's candidate family."""
import sys
from math import sqrt
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd
from scipy.stats import kurtosis, norm, skew

from _lab import config_for, load, run, targets_for  # noqa: E402
from _gc_robust import defense_targets, trigger_dates  # noqa: E402
from _frontier2 import Prep, build_targets  # noqa: E402
from _frontier1 import skip_small_rebalance  # noqa: E402
from _combo_test import combo_base  # noqa: E402
from _candidate_deep import score_shrink_base, tilt_base  # noqa: E402
from pbo import cscv_pbo, sharpe  # noqa: E402

OUT = Path("out/research")


def build_candidates(e):
    ctx = load(e)
    tg = targets_for(ctx, "guard-4")
    prep = Prep(ctx, tg)
    trig = trigger_dates(ctx, tg)
    cands = {"guard-4": tg}
    cands["guard-cash-4"] = defense_targets(tg, trig)
    for factor in (0.25, 0.5, 0.75):
        for c in (0.2, 0.25, 0.3, 0.35):
            cands[f"s{factor}_c{c}"] = defense_targets(combo_base(prep, factor, c), trig)
    for base_name in ("s0.75_c0.25", "s0.5_c0.25", "s0.75_c0.3"):
        cands[base_name + "_skip05"] = skip_small_rebalance(cands[base_name], 0.05)
    cands["cash-shrink0.75"] = defense_targets(score_shrink_base(prep, 0.75), trig)
    cands["cash-shrink0.50"] = defense_targets(score_shrink_base(prep, 0.50), trig)
    cands["cash-shrink0.25"] = defense_targets(score_shrink_base(prep, 0.25), trig)
    cands["cash-tilt-c0.25"] = defense_targets(tilt_base(prep, 1.5, 0.25), trig)
    cands["cash-tilt-c0.30"] = defense_targets(tilt_base(prep, 1.5, 0.30), trig)
    cands["cash-nooverlay"] = defense_targets(
        build_targets(prep, core="baseline", guard="multi_cap", hot_cash=0.55,
                      hot_dates=set(), overlay=False), trig)
    cands["cash-skip0.05"] = skip_small_rebalance(cands["guard-cash-4"], 0.05)
    cands["shrink0.75-skip0.05"] = skip_small_rebalance(cands["cash-shrink0.75"], 0.05)
    return ctx, cands


def daily_returns(ctx, cands):
    cfg = config_for(ctx, "guard-4")
    out = {}
    for name, tm in cands.items():
        res = run(ctx, tm, preset="guard-4")
        eq = res.equity
        out[name] = eq.pct_change().dropna()
    frame = pd.DataFrame(out)
    return frame.dropna()


def dsr_stats(r, n_trials, trial_sr_var):
    T = len(r)
    sr = sharpe(r)  # per-day, non-annualised
    sk = float(skew(r))
    ku = float(kurtosis(r, fisher=False))
    g = 0.5772156649015329
    z1 = norm.ppf(1 - 1 / n_trials)
    z2 = norm.ppf(1 - 1 / (n_trials * np.e))
    sr0 = sqrt(trial_sr_var) * ((1 - g) * z1 + g * z2)
    denom = sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4 * sr ** 2))
    psr0 = norm.cdf(sr * sqrt(T - 1) / denom)
    dsr = norm.cdf((sr - sr0) * sqrt(T - 1) / denom)
    return dict(sr_ann=sr * sqrt(252), sr0_ann=sr0 * sqrt(252), psr0=psr0, dsr=dsr,
                skew=sk, kurt=ku, T=T)


def main():
    all_ret = {}
    for e in (False, True):
        tag = "current" if not e else "early"
        ctx, cands = build_candidates(e)
        R = daily_returns(ctx, cands)
        R.to_csv(OUT / f"_pbo_returns_{tag}.csv")
        all_ret[tag] = R
        N = R.shape[1]
        print(f"\n===== {tag}: {R.shape[0]} days x {N} variants =====")
        res = cscv_pbo(R, S=8)
        print(f"CSCV PBO (S=8, {res['n_splits']} splits): {res['pbo']:.3f}")
        print(f"  median test rank pct: {res['median_rank_pct']:.2f}  mean: {res['mean_rank_pct']:.2f}")
        print(f"  selected beats guard-cash-4 in test: {res['beat_baseline']:.2f}")
        print(f"  top picks: {res['top_pick']}")
        # per-variant sharpe (annualised) and DSR
        srs = pd.Series({c: sharpe(R[c]) for c in R.columns})
        print("\nannualised sharpe by variant:")
        print((srs * sqrt(252)).sort_values(ascending=False).round(3).to_string())
        trial_var = float(srs.var(ddof=1))
        print(f"\ntrial SR std (annualised): {sqrt(trial_var) * sqrt(252):.3f}")
        focus = [c for c in ("guard-4", "guard-cash-4", "s0.75_c0.30", "s0.5_c0.35",
                             "cash-skip0.05", "s0.75_c0.30_skip05") if c in R.columns]
        for n_trials in (100, 300, 500, 1000):
            print(f"\nDSR with N={n_trials} trials:")
            for c in focus:
                s = dsr_stats(R[c], n_trials, trial_var)
                print(f"  {c:22s} sr_ann {s['sr_ann']:.3f} sr0_ann {s['sr0_ann']:.3f} "
                      f"PSR0 {s['psr0']:.4f} DSR {s['dsr']:.4f} skew {s['skew']:+.2f} kurt {s['kurt']:.1f}")


if __name__ == "__main__":
    main()
