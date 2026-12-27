"""First pass: real-yield and equity-bond spread overlays on China panels."""
from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import macro_core as M  # noqa: E402
import dxy_core as C  # noqa: E402

DATASETS = {
    "cur515450": (("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
    "earlyprox": (("511010", "510880", "518880", "513100"), True, "guard-4"),
}
KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")


def safe_eval(ctx, tg, preset):
    M.check_targets(tg)
    try:
        return C.summarize_row(C.evaluate_china(ctx, tg, preset)), None
    except Exception as exc:
        return {k: float("nan") for k in KEYS}, f"{type(exc).__name__}: {exc}"


def main():
    rows = []
    for label, (syms, early, preset) in DATASETS.items():
        ctx = C.make_china_ctx(syms, early)
        base_tg = C.china_targets(ctx, preset)
        base, err = safe_eval(ctx, base_tg, preset)
        rows.append(dict(dataset=label, family="base", **base, error=err))
        print(label, "base", round(base["v4"], 2), err or "", flush=True)
        t0 = time.time()
        for family, m, lam, sign in itertools.product(("ry_gold_growth", "ry_risk_vs_bond"),
                                                      (20, 60, 120, 250), (0.1, 0.2, 0.3), (1, -1)):
            mode = "gold_growth" if family == "ry_gold_growth" else "risk_vs_bond"
            tg = M.ry_tilt_targets(ctx, base_tg, m=m, lam=lam, mode=mode, sign=sign)
            mm, err = safe_eval(ctx, tg, preset)
            rows.append(dict(dataset=label, family=family, m=m, lam=lam, sign=sign, **mm, error=err))
        for W, lam, sign in itertools.product((250, 500, 750), (0.1, 0.2, 0.3), (1, -1)):
            tg = M.erp_tilt_targets(ctx, base_tg, market="cn", window=W, lam=lam, sign=sign)
            mm, err = safe_eval(ctx, tg, preset)
            rows.append(dict(dataset=label, family="erp_tilt", m=W, lam=lam, sign=sign, **mm, error=err))
        print(label, "done", f"{time.time()-t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/macro_china.csv", index=False)
    print("wrote", len(df))


if __name__ == "__main__":
    main()
