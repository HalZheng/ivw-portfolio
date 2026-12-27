"""First pass: real-yield and equity-bond spread overlays on the three external panels."""
from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M  # noqa: E402
import dxy_core as C  # noqa: E402
import dxy_external as E  # noqa: E402

KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")


def safe_eval(ctx, tg):
    M.check_targets(tg)
    try:
        return C.summarize_row(E.run_external(ctx, tg)), None
    except Exception as exc:
        return {k: float("nan") for k in KEYS}, f"{type(exc).__name__}: {exc}"


def main():
    panels = [
        ("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
        ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
        ("cn_2005_2014", E.cn_2005_ctx, "cn"),
    ]
    rows = []
    for label, build, erp_market in panels:
        ctx = build()
        base_tg = ctx["targets"]
        base, err = safe_eval(ctx, base_tg)
        rows.append(dict(dataset=label, family="base", **base, error=err))
        print(label, "base", round(base["v4"], 2), err or "", flush=True)
        t0 = time.time()
        for family, m, lam, sign in itertools.product(("ry_gold_growth", "ry_risk_vs_bond"),
                                                      (20, 60, 120, 250), (0.1, 0.2, 0.3), (1, -1)):
            mode = "gold_growth" if family == "ry_gold_growth" else "risk_vs_bond"
            tg = M.ry_tilt_targets(ctx, base_tg, m=m, lam=lam, mode=mode, sign=sign)
            mm, err = safe_eval(ctx, tg)
            rows.append(dict(dataset=label, family=family, m=m, lam=lam, sign=sign, **mm, error=err))
        for W, lam, sign in itertools.product((250, 500, 750), (0.1, 0.2, 0.3), (1, -1)):
            tg = M.erp_tilt_targets(ctx, base_tg, market=erp_market, window=W, lam=lam, sign=sign)
            mm, err = safe_eval(ctx, tg)
            rows.append(dict(dataset=label, family="erp_tilt", m=W, lam=lam, sign=sign, **mm, error=err))
        print(label, "done", f"{time.time()-t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/macro_external.csv", index=False)
    print("wrote", len(df))


if __name__ == "__main__":
    main()
