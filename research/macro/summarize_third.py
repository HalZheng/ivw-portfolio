"""Aggregate third-pass ERP refinements into results/summary_third.json."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dollar"))
import macro_core as M  # noqa: E402
import dxy_core as C  # noqa: E402
from _lab import config_for, run  # noqa: E402

OUT = C.OUT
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
    m = x[idx].mean(axis=1)
    return np.percentile(m, [2.5, 97.5]), float((m > 0).mean())


def candidate_stats(ctx, base, preset, **kw):
    tg = M.erp_percentile_targets(ctx, base, market="cn", sign=1, **kw)
    M.check_targets(tg)
    cfg = config_for(ctx, preset)
    rb, rt = run(ctx, base, preset=preset), run(ctx, tg, preset=preset)
    mb = rb.equity.resample("ME").last().pct_change().dropna()
    mt = rt.equity.resample("ME").last().pct_change().dropna()
    diff = (mt - mb.reindex(mt.index)).dropna()
    x = diff.to_numpy() * 100
    t = x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))
    (lo, hi), p = boot(x)
    ann = 100 * ((1 + diff).prod() ** (12 / len(diff)) - 1)
    chg = (tg - base).abs()
    cb, ct = rb.metrics["scorecard_v4"], rt.metrics["scorecard_v4"]
    yearly = diff.groupby(diff.index.year).apply(lambda s: 100 * ((1 + s).prod() - 1))
    return dict(
        v4_base=float(cb["total"]), v4=float(ct["total"]), dv4=float(ct["total"] - cb["total"]),
        cagr_base=100 * float(rb.metrics["cagr"]), cagr=100 * float(rt.metrics["cagr"]),
        mdd_base=100 * float(rb.metrics["max_drawdown"]), mdd=100 * float(rt.metrics["max_drawdown"]),
        turnover_base=100 * float(rb.metrics["annual_turnover"]),
        turnover=100 * float(rt.metrics["annual_turnover"]),
        ann_return_diff=float(ann), mean_monthly_diff_pct=float(x.mean()), t_stat=float(t),
        boot_ci=[float(lo), float(hi)], p_mean_gt_0=float(p),
        pos_months=int((diff > 0).sum()), months=int(len(diff)),
        yearly_diff={int(k): round(float(v), 2) for k, v in yearly.items()},
        avg_abs_weight_change_pct=100 * float(chg.mean().mean()),
        max_abs_weight_change_pct=100 * float(chg.max().max()),
        stress_100k_dv4=None, small_50k_dv4=None,
    )


def family_summary(df, fam, idx_cols):
    d = df[(df.family == fam) & (df.error.isna() if "error" in df else True)].copy()
    if d.empty:
        return None
    d["dv4"] = d.v4 - d.dataset.map(BASE)
    idx = [c for c in idx_cols if c in d.columns and d[c].notna().any()]
    piv = d.pivot_table(index=idx, columns="dataset", values="dv4")
    ps = [p for p in PANELS if p in piv.columns]
    return {
        "configs": int(len(piv)),
        "mean_by_panel": {p: round(float(piv[p].mean()), 2) for p in ps},
        "all_nonneg_count": int((piv[ps] >= -1e-9).all(axis=1).sum()),
        "rows": [
            {"params": list(k) if isinstance(k, tuple) else [k],
             **{p: round(float(piv.loc[k, p]), 2) for p in ps},
             "all_nonneg": bool(all(piv.loc[k, p] >= -1e-9 for p in ps))}
            for k in piv.index
        ],
    }


def main():
    RES.mkdir(parents=True, exist_ok=True)
    cn3 = pd.read_csv(OUT / "macro3_china.csv")
    ex3 = pd.read_csv(OUT / "macro3_external.csv")
    d3 = pd.concat([cn3, ex3], ignore_index=True)
    cn4 = pd.read_csv(OUT / "macro4_china.csv")
    ex4 = pd.read_csv(OUT / "macro4_external.csv")
    d4 = pd.concat([cn4, ex4], ignore_index=True)
    ncn = pd.read_csv(OUT / "macro4_smooth_china.csv")
    nex = pd.read_csv(OUT / "macro4_smooth_external.csv")
    dn = pd.concat([ncn, nex], ignore_index=True)

    out = {"date": "2026-12-27", "baselines_v4": BASE}
    # official dividend yield validation (last 20 days)
    off = pd.read_excel(OUT / "_csi_000922_indicator.xls", header=0)
    off["date"] = pd.to_datetime(off.iloc[:, 0].astype(str))
    off_y = pd.to_numeric(off.set_index("date").iloc[:, 8], errors="coerce").dropna().sort_index()
    proxy = M.load_cn_dividend_yield()
    j = pd.DataFrame({"official": off_y, "proxy": proxy.reindex(off_y.index)}).dropna()
    out["official_yield_check"] = {
        "days": int(len(j)), "last_official": float(j["official"].iloc[-1]),
        "last_proxy": float(j["proxy"].iloc[-1]),
        "mean_diff_proxy_minus_official": float((j["proxy"] - j["official"]).mean()),
        "corr": float(j.corr().iloc[0, 1]),
    }
    fams3 = {}
    for fam in ("erp_partial", "erp_smooth", "erp_band", "erp_ep"):
        fams3[fam] = family_summary(d3, fam, ["m", "lam", "minp", "smooth", "band"])
    fams3["erp_trend"] = family_summary(d4, "erp_trend", ["m", "minp", "lam", "mode", "ma"])
    out["third_pass"] = fams3
    out["smooth_neighbors"] = family_summary(dn, "erp_smooth_nb", ["m", "smooth", "lam"])
    # finalist stats
    cands = {
        "erp_pct_w1000_l0.3_full": dict(window=1000, lam=0.3),
        "erp_smooth_w1000_s3_l0.3_full": dict(window=1000, lam=0.3, smooth=3),
        "erp_smooth_w1000_s3_l0.2_full": dict(window=1000, lam=0.2, smooth=3),
    }
    out["candidates"] = {}
    for name, kw in cands.items():
        row = {}
        for ds, syms, early, preset in [
                ("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
                ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]:
            ctx = C.make_china_ctx(syms, early)
            base = C.china_targets(ctx, preset)
            r = candidate_stats(ctx, base, preset, **kw)
            # stress/small for finalist
            if name == "erp_smooth_w1000_s3_l0.3_full":
                from dataclasses import replace
                from _lab import config_for as _cfg
                cfg = _cfg(ctx, preset)
                tg = M.erp_percentile_targets(ctx, base, market="cn", sign=1, **kw)
                for tag, cash, slip in [("stress_100k", 100000, 10), ("small_50k", 50000, 0)]:
                    c2 = replace(cfg, initial_cash=cash, slippage_bps=slip)
                    b = run(ctx, base, preset=preset, initial_cash=cash, slippage_bps=slip)
                    tt = run(ctx, tg, preset=preset, initial_cash=cash, slippage_bps=slip)
                    r[f"{tag}_dv4"] = float(tt.metrics["scorecard_v4"]["total"] - b.metrics["scorecard_v4"]["total"])
            row[ds] = r
        out["candidates"][name] = row
    (RES / "summary_third.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8")
    print("wrote", RES / "summary_third.json")
    for name, row in out["candidates"].items():
        c, e = row["cur515450"], row["earlyprox"]
        print(f"{name:32s} cur {c['dv4']:+.2f} ann {c['ann_return_diff']:+.2f}% t {c['t_stat']:+.2f} | "
              f"early {e['dv4']:+.2f} ann {e['ann_return_diff']:+.2f}% t {e['t_stat']:+.2f} | "
              f"stress {c.get('stress_100k_dv4')} small {c.get('small_50k_dv4')}")


if __name__ == "__main__":
    main()
