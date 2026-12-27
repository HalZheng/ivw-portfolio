"""Aggregate second-pass macro-signal experiments into results/summary_second.json."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M  # noqa: E402
import dxy_core as D  # noqa: E402
from _lab import config_for, run  # noqa: E402

OUT = D.OUT
RES = Path(__file__).resolve().parent / "results"
BASE = {"cur515450": 82.52, "earlyprox": 66.25, "us_tlt": 43.09, "us_ief": 44.32,
        "cn_2005_2014": 45.19}
PANELS = list(BASE)


def boot(x, block=3, reps=20000, seed=20261227):
    rng = np.random.default_rng(seed)
    x = np.asarray(x, float)
    n = len(x)
    nb = int(np.ceil(n / block))
    st = rng.integers(0, n, size=(reps, nb))
    idx = (st[:, :, None] + np.arange(block)[None, None, :]).reshape(reps, -1)[:, :n] % n
    means = x[idx].mean(axis=1)
    return np.percentile(means, [2.5, 97.5]), float((means > 0).mean())


def china_candidate(fn, syms, early, preset):
    ctx = D.make_china_ctx(syms, early)
    base = D.china_targets(ctx, preset)
    tg = fn(ctx, base)
    M.check_targets(tg)
    rb, rt = run(ctx, base, preset=preset), run(ctx, tg, preset=preset)
    mb = rb.equity.resample("ME").last().pct_change().dropna()
    mt = rt.equity.resample("ME").last().pct_change().dropna()
    diff = (mt - mb.reindex(mt.index)).dropna().to_numpy() * 100
    t = diff.mean() / (diff.std(ddof=1) / np.sqrt(len(diff)))
    (lo, hi), p = boot(diff)
    ann = 100 * ((1 + diff / 100).prod() ** (12 / len(diff)) - 1)
    chg = (tg - base).abs()
    cb, ct = rb.metrics["scorecard_v4"], rt.metrics["scorecard_v4"]
    return dict(
        v4_base=float(cb["total"]), v4=float(ct["total"]), dv4=float(ct["total"] - cb["total"]),
        cagr_base=100 * float(rb.metrics["cagr"]), cagr=100 * float(rt.metrics["cagr"]),
        mdd_base=100 * float(rb.metrics["max_drawdown"]), mdd=100 * float(rt.metrics["max_drawdown"]),
        turnover=100 * float(rt.metrics["annual_turnover"]),
        ann_return_diff=float(ann), mean_monthly_diff_pct=float(diff.mean()), t_stat=float(t),
        boot_ci=[float(lo), float(hi)], p_mean_gt_0=float(p),
        pos_months=int((diff > 0).sum()), months=int(len(diff)),
        avg_abs_weight_change_pct=100 * float(chg.mean().mean()),
        max_abs_weight_change_pct=100 * float(chg.max().max()),
    )


def family_summary(df, fam):
    d = df[(df.family == fam) & df.error.isna()]
    ps = [p for p in PANELS if p in set(d.dataset)]
    idx = [c for c in ("m", "lam", "sign", "thr", "k", "delta", "hi", "lo")
           if c in d.columns and d[c].notna().any()]
    piv = d.pivot_table(index=idx, columns="dataset", values="dv4")
    for p in ps:
        if p not in piv:
            piv[p] = np.nan
    return piv, ps


def main():
    cn = pd.read_csv(OUT / "macro2_china.csv")
    ex = pd.read_csv(OUT / "macro2_external.csv")
    df = pd.concat([cn, ex], ignore_index=True)
    df["dv4"] = df.v4 - df.dataset.map(BASE)
    ncn = pd.read_csv(OUT / "macro2_neighbors_china.csv")
    nex = pd.read_csv(OUT / "macro2_neighbors_external.csv")
    ndf = pd.concat([ncn, nex], ignore_index=True)
    ndf["dv4"] = ndf.v4 - ndf.dataset.map(BASE)

    out = {"date": "2026-12-27", "baselines_v4": BASE, "families": {}, "neighbors": {}}
    for fam in ["ry_defense", "ry_derisk", "ry_level_gold_growth", "ry_level_risk_vs_bond",
                "erp_pct", "erp_extreme", "cnry_mom_risk", "cnry_level_risk"]:
        d = df[(df.family == fam) & df.error.isna()]
        if d.empty:
            continue
        ps = [p for p in PANELS if p in set(d.dataset)]
        idx = [c for c in ("m", "lam", "sign", "thr", "k", "delta") if c in d.columns and d[c].notna().any()]
        piv = d.pivot_table(index=idx, columns="dataset", values="dv4")
        out["families"][fam] = {
            "configs": int(len(piv)),
            "mean_dv4_by_panel": {p: round(float(piv[p].mean()), 2) for p in ps},
            "all_nonneg_count": int((piv[ps] >= -1e-9).all(axis=1).sum()),
        }
        best = piv.mean(axis=1).idxmax()
        out["families"][fam]["best_mean_config"] = {
            "params": list(best) if isinstance(best, tuple) else [best],
            "dv4_by_panel": {p: round(float(piv.loc[best, p]), 2) for p in ps},
        }
    for fam in ["erp_pct", "erp_extreme"]:
        d = ndf[(ndf.family == fam) & ndf.error.isna()]
        idx = [c for c in ("m", "lam", "sign", "delta", "hi", "lo")
               if c in d.columns and d[c].notna().any()]
        piv = d.pivot_table(index=idx, columns="dataset", values="dv4")
        rows = []
        for key, r in piv.iterrows():
            rows.append({
                "params": list(key) if isinstance(key, tuple) else [key],
                **{p: round(float(r[p]), 2) for p in PANELS},
                "all_nonneg": bool(all(r[p] >= -1e-9 for p in PANELS)),
                "n_pos": int((r[PANELS] > 0).sum()),
            })
        out["neighbors"][fam] = rows

    cands = {
        "ry_level_gg_w1000_l0.3_s-1": lambda c, b: M.ry_level_targets(c, b, window=1000, lam=0.3, mode="gold_growth", sign=-1),
        "erp_extreme_w1000_d0.05": lambda c, b: M.erp_extreme_targets(c, b, market="cn", window=1000, delta=0.05),
        "erp_pct_w1000_l0.15_s+1": lambda c, b: M.erp_percentile_targets(c, b, market="cn", window=1000, lam=0.15, sign=1),
        "erp_pct_w1000_l0.2_s+1": lambda c, b: M.erp_percentile_targets(c, b, market="cn", window=1000, lam=0.2, sign=1),
        "erp_pct_w1000_l0.3_s+1": lambda c, b: M.erp_percentile_targets(c, b, market="cn", window=1000, lam=0.3, sign=1),
    }
    out["candidates"] = {}
    for name, fn in cands.items():
        row = {}
        for ds, syms, early, preset in [
                ("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
                ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]:
            row[ds] = china_candidate(fn, syms, early, preset)
        out["candidates"][name] = row
    (RES / "summary_second.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8")
    print("wrote", RES / "summary_second.json")
    for name, row in out["candidates"].items():
        c, e = row["cur515450"], row["earlyprox"]
        print(f"{name:30s} | cur dv4 {c['dv4']:+.2f} ann {c['ann_return_diff']:+.2f}% t {c['t_stat']:+.2f} | "
              f"early dv4 {e['dv4']:+.2f} ann {e['ann_return_diff']:+.2f}% t {e['t_stat']:+.2f}")


if __name__ == "__main__":
    main()
