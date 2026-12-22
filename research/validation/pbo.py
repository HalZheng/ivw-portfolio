"""CSCV PBO helpers shared by the full study and the offline smoke test.

Only numpy/pandas are required here so CI can exercise the statistic without
installing the optional research dependencies (scipy, scikit-learn).
"""

from __future__ import annotations

from itertools import combinations

import numpy as np
import pandas as pd


def sharpe(x: pd.Series) -> float:
    sd = x.std(ddof=1)
    return 0.0 if not np.isfinite(sd) or sd == 0 else float(x.mean() / sd)


def cscv_pbo(R: pd.DataFrame, S: int = 8) -> dict:
    """Bailey et al. CSCV: split T rows into S contiguous blocks.

    The train set has S/2 blocks and the test set the remaining blocks.  PBO
    is the share of splits where the highest-Sharpe train variant lands in the
    worse half of test rankings.
    """
    T, N = R.shape
    block = T // S
    parts = [R.iloc[i * block:(i + 1) * block] for i in range(S)]
    splits = list(combinations(range(S), S // 2))
    ranks, beats_base, selected_names = [], [], []
    names = list(R.columns)
    base_idx = names.index("guard-cash-4") if "guard-cash-4" in names else None
    for train_idx in splits:
        test_idx = [i for i in range(S) if i not in train_idx]
        train = pd.concat([parts[i] for i in train_idx])
        test = pd.concat([parts[i] for i in test_idx])
        tr_sr = np.array([sharpe(train[c]) for c in names])
        te_sr = np.array([sharpe(test[c]) for c in names])
        best = int(np.argmax(tr_sr))
        ranks.append(int((te_sr > te_sr[best]).sum()))
        selected_names.append(names[best])
        if base_idx is not None:
            beats_base.append(bool(te_sr[best] > te_sr[base_idx]))
    ranks = np.array(ranks)
    return {
        "pbo": float((ranks >= N / 2).mean()),
        "n_splits": len(splits),
        "n_variants": N,
        "median_rank_pct": float(np.median(ranks) / (N - 1)),
        "mean_rank_pct": float(ranks.mean() / (N - 1)),
        "beat_baseline": float(np.mean(beats_base)) if beats_base else np.nan,
        "top_pick": pd.Series(selected_names).value_counts().head(5).to_dict(),
    }
