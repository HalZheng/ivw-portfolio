"""Block-bootstrap the monthly increment of round candidates over guard-cash-4."""
import sys
from pathlib import Path

sys.path.insert(0, "research/validation")

import numpy as np
import pandas as pd

OUT = Path("out/research")
CANDS = ["s0.75_c0.3", "s0.5_c0.35", "s0.75_c0.3_skip05", "cash-skip0.05",
         "cash-shrink0.75", "cash-tilt-c0.30", "guard-4"]
RNG = np.random.default_rng(20261217)


def block_bootstrap_mean(x, block=3, reps=20000):
    n = len(x)
    nb = int(np.ceil(n / block))
    starts = RNG.integers(0, n, size=(reps, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(reps, -1)[:, :n] % n
    means = x[idx].mean(axis=1)
    return means


def main():
    for tag in ("current", "early"):
        R = pd.read_csv(OUT / f"_pbo_returns_{tag}.csv", index_col=0, parse_dates=True)
        M = (1 + R).resample("ME").prod() - 1
        base = M["guard-cash-4"]
        print(f"\n===== {tag}: {len(M)} months =====")
        for c in CANDS:
            if c not in M:
                continue
            d = (M[c] - base).dropna().to_numpy() * 100
            t = d.mean() / (d.std(ddof=1) / np.sqrt(len(d)))
            means = block_bootstrap_mean(d)
            lo, hi = np.percentile(means, [2.5, 97.5])
            p = float((means <= 0).mean())
            print(f"{c:22s} mean {d.mean():+.3f}%/mo  t {t:+.2f}  boot95% [{lo:+.3f}, {hi:+.3f}]  "
                  f"P(mean<=0) {p:.3f}  P(mean>0) {1 - p:.3f}")


if __name__ == "__main__":
    main()
