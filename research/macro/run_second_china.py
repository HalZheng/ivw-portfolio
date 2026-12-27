"""Second pass: risk-budget/defense, level/percentile and China-real-yield variants on China panels."""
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


def build_configs():
    """Yield (family, params dict, callable(ctx, base, params) -> targets)."""
    for m, thr in itertools.product((20, 60, 120), (0.5, 1.0, 1.5)):
        p = dict(m=m, thr=thr)
        yield "ry_defense", p, lambda ctx, base, p=p: M.ry_defense_targets(
            ctx, base, m=p["m"], z_thr=p["thr"], mode="defense")
    for m, thr, k in itertools.product((20, 60, 120), (0.5, 1.0), (0.3, 0.6)):
        p = dict(m=m, thr=thr, k=k)
        yield "ry_derisk", p, lambda ctx, base, p=p: M.ry_defense_targets(
            ctx, base, m=p["m"], z_thr=p["thr"], mode="derisk", k=p["k"])
    for w, lam, sign in itertools.product((500, 750, 1000), (0.15, 0.3), (1, -1)):
        p = dict(m=w, lam=lam, sign=sign)
        yield "ry_level_gold_growth", p, lambda ctx, base, p=p: M.ry_level_targets(
            ctx, base, window=p["m"], lam=p["lam"], mode="gold_growth", sign=p["sign"])
        yield "ry_level_risk_vs_bond", p, lambda ctx, base, p=p: M.ry_level_targets(
            ctx, base, window=p["m"], lam=p["lam"], mode="risk_vs_bond", sign=p["sign"])
    for w, lam, sign in itertools.product((500, 750, 1000), (0.2, 0.4), (1, -1)):
        p = dict(m=w, lam=lam, sign=sign)
        yield "erp_pct", p, lambda ctx, base, p=p: M.erp_percentile_targets(
            ctx, base, market="cn", window=p["m"], lam=p["lam"], sign=p["sign"])
    for w, delta in itertools.product((750, 1000), (0.05, 0.10)):
        p = dict(m=w, delta=delta)
        yield "erp_extreme", p, lambda ctx, base, p=p: M.erp_extreme_targets(
            ctx, base, market="cn", window=p["m"], delta=p["delta"])
    for m, lam, sign in itertools.product((60, 120, 250), (0.1, 0.2, 0.3), (1, -1)):
        p = dict(m=m, lam=lam, sign=sign)
        yield "cnry_mom_risk", p, lambda ctx, base, p=p: M.cn_ry_targets(
            ctx, base, m=p["m"], kind="change", lam=p["lam"], mode="risk_vs_bond", sign=p["sign"])
    for w, lam, sign in itertools.product((500, 750, 1000), (0.15, 0.3), (1, -1)):
        p = dict(m=w, lam=lam, sign=sign)
        yield "cnry_level_risk", p, lambda ctx, base, p=p: M.cn_ry_targets(
            ctx, base, m=p["m"], kind="level", lam=p["lam"], mode="risk_vs_bond", sign=p["sign"])


def main():
    configs = list(build_configs())
    print("configs", len(configs), flush=True)
    rows = []
    for label, (syms, early, preset) in DATASETS.items():
        ctx = C.make_china_ctx(syms, early)
        base_tg = C.china_targets(ctx, preset)
        base, err = safe_eval(ctx, base_tg, preset)
        rows.append(dict(dataset=label, family="base", **base, error=err))
        print(label, "base", round(base["v4"], 2), flush=True)
        t0 = time.time()
        for fam, p, fn in configs:
            try:
                tg = fn(ctx, base_tg)
            except Exception as exc:
                rows.append(dict(dataset=label, family=fam, **p,
                                 **{k: float("nan") for k in KEYS}, error=f"{type(exc).__name__}: {exc}"))
                continue
            mm, err = safe_eval(ctx, tg, preset)
            rows.append(dict(dataset=label, family=fam, **p, **mm, error=err))
        print(label, "done", f"{time.time()-t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/macro2_china.csv", index=False)
    print("wrote", len(df))


if __name__ == "__main__":
    main()
