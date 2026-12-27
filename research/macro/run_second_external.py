"""Second pass external panels: US TLT/IEF pools and CN 2005-2014 proxy."""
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


def build_configs(label, market):
    """Return list of (family, params, callable(ctx, base) -> targets)."""
    out = []
    for m, thr in itertools.product((20, 60, 120), (0.5, 1.0, 1.5)):
        p = dict(m=m, thr=thr)
        out.append(("ry_defense", p, lambda ctx, base, p=p: M.ry_defense_targets(
            ctx, base, m=p["m"], z_thr=p["thr"], mode="defense")))
    for m, thr, k in itertools.product((20, 60, 120), (0.5, 1.0), (0.3, 0.6)):
        p = dict(m=m, thr=thr, k=k)
        out.append(("ry_derisk", p, lambda ctx, base, p=p: M.ry_defense_targets(
            ctx, base, m=p["m"], z_thr=p["thr"], mode="derisk", k=p["k"])))
    for w, lam, sign in itertools.product((500, 750, 1000), (0.15, 0.3), (1, -1)):
        p = dict(m=w, lam=lam, sign=sign)
        out.append(("ry_level_gold_growth", p, lambda ctx, base, p=p: M.ry_level_targets(
            ctx, base, window=p["m"], lam=p["lam"], mode="gold_growth", sign=p["sign"])))
        out.append(("ry_level_risk_vs_bond", p, lambda ctx, base, p=p: M.ry_level_targets(
            ctx, base, window=p["m"], lam=p["lam"], mode="risk_vs_bond", sign=p["sign"])))
    for w, lam, sign in itertools.product((500, 750, 1000), (0.2, 0.4), (1, -1)):
        p = dict(m=w, lam=lam, sign=sign)
        out.append(("erp_pct", p, lambda ctx, base, p=p, market=market: M.erp_percentile_targets(
            ctx, base, market=market, window=p["m"], lam=p["lam"], sign=p["sign"])))
    for w, delta in itertools.product((750, 1000), (0.05, 0.10)):
        p = dict(m=w, delta=delta)
        out.append(("erp_extreme", p, lambda ctx, base, p=p, market=market: M.erp_extreme_targets(
            ctx, base, market=market, window=p["m"], delta=p["delta"])))
    if label == "cn_2005_2014":
        for m, lam, sign in itertools.product((60, 120, 250), (0.1, 0.2, 0.3), (1, -1)):
            p = dict(m=m, lam=lam, sign=sign)
            out.append(("cnry_mom_risk", p, lambda ctx, base, p=p: M.cn_ry_targets(
                ctx, base, m=p["m"], kind="change", lam=p["lam"], mode="risk_vs_bond", sign=p["sign"])))
        for w, lam, sign in itertools.product((500, 750, 1000), (0.15, 0.3), (1, -1)):
            p = dict(m=w, lam=lam, sign=sign)
            out.append(("cnry_level_risk", p, lambda ctx, base, p=p: M.cn_ry_targets(
                ctx, base, m=p["m"], kind="level", lam=p["lam"], mode="risk_vs_bond", sign=p["sign"])))
    return out


def main():
    panels = [
        ("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
        ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
        ("cn_2005_2014", E.cn_2005_ctx, "cn"),
    ]
    rows = []
    for label, build, market in panels:
        ctx = build()
        base_tg = ctx["targets"]
        base, err = safe_eval(ctx, base_tg)
        rows.append(dict(dataset=label, family="base", **base, error=err))
        print(label, "base", round(base["v4"], 2), err or "", flush=True)
        configs = build_configs(label, market)
        t0 = time.time()
        for fam, p, fn in configs:
            try:
                tg = fn(ctx, base_tg)
            except Exception as exc:
                rows.append(dict(dataset=label, family=fam, **p,
                                 **{k: float("nan") for k in KEYS}, error=f"{type(exc).__name__}: {exc}"))
                continue
            mm, err = safe_eval(ctx, tg)
            rows.append(dict(dataset=label, family=fam, **p, **mm, error=err))
        print(label, "done", len(configs), f"{time.time()-t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/macro2_external.csv", index=False)
    print("wrote", len(df))


if __name__ == "__main__":
    main()
