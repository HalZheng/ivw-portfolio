"""Aggregate the first-pass real-yield / equity-bond-spread results."""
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
PANELS = ["cur515450", "earlyprox", "us_tlt", "us_ief", "cn_2005_2014"]
BASE = {"cur515450": 82.52, "earlyprox": 66.25, "us_tlt": 43.09, "us_ief": 44.32,
        "cn_2005_2014": 45.19}


def bootstrap_mean(x, block=3, reps=20000, seed=20261227):
    rng = np.random.default_rng(seed)
    x = np.asarray(x, dtype=float)
    n = len(x)
    nb = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=(reps, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(reps, -1)[:, :n] % n
    means = x[idx].mean(axis=1)
    return np.percentile(means, [2.5, 97.5]), float((means > 0).mean())


def china_candidate(spec, syms, early, preset):
    ctx = D.make_china_ctx(syms, early)
    base = D.china_targets(ctx, preset)
    fam = spec["family"]
    if fam.startswith("ry_"):
        tg = M.ry_tilt_targets(ctx, base, m=spec["m"], lam=spec["lam"],
                               mode="gold_growth" if fam == "ry_gold_growth" else "risk_vs_bond",
                               sign=spec["sign"])
    else:
        tg = M.erp_tilt_targets(ctx, base, market="cn", window=spec["m"], lam=spec["lam"],
                                sign=spec["sign"])
    M.check_targets(tg)
    rb = run(ctx, base, preset=preset)
    rt = run(ctx, tg, preset=preset)
    mb = rb.equity.resample("ME").last().pct_change().dropna()
    mt = rt.equity.resample("ME").last().pct_change().dropna()
    diff = (mt - mb.reindex(mt.index)).dropna().to_numpy() * 100
    t = diff.mean() / (diff.std(ddof=1) / np.sqrt(len(diff)))
    (lo, hi), p = bootstrap_mean(diff)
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


def signal_stats():
    """Same-month vs next-month correlations of the two signals."""
    out = {}
    for label, syms, early in [("cur515450", ("511270", "515450", "518880", "513100"), False),
                               ("earlyprox", ("511010", "510880", "518880", "513100"), True)]:
        ctx = D.make_china_ctx(syms, early)
        total = ctx["total"]
        idx = total.index
        me = pd.DatetimeIndex(idx.to_series().groupby(idx.to_period("M")).max().values)
        mr = total.loc[me].pct_change(fill_method=None)
        zr = M.real_yield_signal(me, 60)
        ze = M.erp_signal(me, "cn", 500)
        assets = {}
        for c in syms:
            fwd = mr[c].shift(-1)
            df = pd.DataFrame({"r": mr[c], "fwd": fwd, "zr": zr, "ze": ze}).dropna()
            assets[c] = dict(ry_same=round(float(df["zr"].corr(df["r"])), 2),
                             ry_next=round(float(df["zr"].corr(df["fwd"])), 2),
                             erp_same=round(float(df["ze"].corr(df["r"])), 2),
                             erp_next=round(float(df["ze"].corr(df["fwd"])), 2))
        div = "515450" if "515450" in syms else "510880"
        bond = "511270" if not early else "511010"
        rel = mr[div] - mr[bond]
        fwd = rel.shift(-1)
        df = pd.DataFrame({"rel": rel, "fwd": fwd, "ze": ze, "zr": zr}).dropna()
        out[label] = dict(months=int(len(df)), assets=assets,
                          erp_rel_same=round(float(df["ze"].corr(df["rel"])), 2),
                          erp_rel_next=round(float(df["ze"].corr(df["fwd"])), 2),
                          ry_rel_same=round(float(df["zr"].corr(df["rel"])), 2),
                          ry_rel_next=round(float(df["zr"].corr(df["fwd"])), 2),
                          first_valid_ry=str(zr.first_valid_index().date()) if zr.notna().any() else None,
                          first_valid_erp=str(ze.first_valid_index().date()) if ze.notna().any() else None)
    # US ETF pool: monthly returns from Yahoo
    close = {}
    for s in ("TLT", "IEF", "SPY", "GLD", "QQQ"):
        d = M._load_yahoo_ohlc(s)
        close[s] = d["adj"]
    px = pd.DataFrame(close).dropna()
    idx = px.index
    me = pd.DatetimeIndex(idx.to_series().groupby(idx.to_period("M")).max().values)
    mr = px.loc[me].pct_change(fill_method=None)
    zr = M.real_yield_signal(me, 60)
    ze = M.erp_signal(me, "us", 500)
    assets = {}
    for c in px.columns:
        df = pd.DataFrame({"r": mr[c], "fwd": mr[c].shift(-1), "zr": zr, "ze": ze}).dropna()
        assets[c] = dict(ry_same=round(float(df["zr"].corr(df["r"])), 2),
                         ry_next=round(float(df["zr"].corr(df["fwd"])), 2),
                         erp_same=round(float(df["ze"].corr(df["r"])), 2),
                         erp_next=round(float(df["ze"].corr(df["fwd"])), 2))
    for bond in ("TLT", "IEF"):
        rel = mr["SPY"] - mr[bond]
        df = pd.DataFrame({"rel": rel, "fwd": rel.shift(-1), "ze": ze}).dropna()
        assets[f"SPY-{bond}"] = dict(erp_rel_same=round(float(df["ze"].corr(df["rel"])), 2),
                                     erp_rel_next=round(float(df["ze"].corr(df["fwd"])), 2))
    out["us_pool"] = dict(months=int(len(me)), assets=assets,
                          first_valid_ry=str(zr.first_valid_index().date()) if zr.notna().any() else None,
                          first_valid_erp=str(ze.first_valid_index().date()) if ze.notna().any() else None)
    return out


def main():
    RES.mkdir(parents=True, exist_ok=True)
    cn = pd.read_csv(OUT / "macro_china.csv")
    ex = pd.read_csv(OUT / "macro_external.csv")
    df = pd.concat([cn, ex], ignore_index=True)
    df["dv4"] = df.v4 - df.dataset.map(BASE)
    summary = {"date": "2026-12-27", "baselines_v4": BASE,
               "data": {
                   "us_real10": {"start": str(M.load_real_yield().index[0].date()),
                                 "end": str(M.load_real_yield().index[-1].date()),
                                 "last": float(M.load_real_yield().iloc[-1])},
                   "cn10": {"last": float(M.load_treasury()["cn10"].dropna().iloc[-1])},
                   "us10": {"last": float(M.load_treasury()["us10"].dropna().iloc[-1])},
                   "cn_dividend_yield": {"last": float(M.load_cn_dividend_yield().iloc[-1])},
                   "us_dividend_yield": {"last": float(M.load_us_dividend_yield().iloc[-1])},
                   "cn_erp_spread": {"last": float(M.equity_bond_spread("cn").iloc[-1])},
                   "us_erp_spread": {"last": float(M.equity_bond_spread("us").iloc[-1])},
               },
               "signal_stats": signal_stats()}
    # family summaries
    fams = {}
    for fam, g in df[df.family != "base"].groupby("family"):
        piv = g.pivot_table(index=["m", "lam", "sign"], columns="dataset", values="dv4")
        for p in PANELS:
            if p not in piv:
                piv[p] = np.nan
        entry = {
            "configs": int(len(piv)), "errors": int(g.error.notna().sum()),
            "mean_dv4_by_panel": {p: round(float(piv[p].mean()), 2) for p in PANELS},
            "all_nonneg_count": int((piv[PANELS] >= -1e-9).all(axis=1).sum()),
        }
        for s in sorted(g.sign.unique()):
            q = g[g.sign == s]
            entry[f"mean_by_panel_sign_{int(s):+d}"] = {
                p: round(float(q[q.dataset == p].dv4.mean()), 2) for p in PANELS}
        fams[fam] = entry
    summary["families"] = fams
    # candidate details
    cands = {
        "ry_gold_growth_m60_l0.2_sign-1": dict(family="ry_gold_growth", m=60, lam=0.2, sign=-1),
        "ry_gold_growth_m20_l0.3_sign-1": dict(family="ry_gold_growth", m=20, lam=0.3, sign=-1),
        "ry_risk_vs_bond_m120_l0.1_sign+1": dict(family="ry_risk_vs_bond", m=120, lam=0.1, sign=1),
        "erp_tilt_m250_l0.2_sign+1": dict(family="erp_tilt", m=250, lam=0.2, sign=1),
        "erp_tilt_m500_l0.2_sign+1": dict(family="erp_tilt", m=500, lam=0.2, sign=1),
        "erp_tilt_m250_l0.1_sign-1": dict(family="erp_tilt", m=250, lam=0.1, sign=-1),
    }
    out = {}
    for name, spec in cands.items():
        row = {"spec": spec}
        for ds, syms, early, preset in [
                ("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
                ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]:
            row[ds] = china_candidate(spec, syms, early, preset)
        q = df[(df.family == spec["family"]) & (df.m == spec["m"]) & (df.lam == spec["lam"]) &
               (df.sign == spec["sign"])]
        row["external_dv4"] = {r.dataset: round(float(r.dv4), 2) for r in q.itertuples()}
        row["all_five_nonneg"] = bool(all(r.dv4 >= -1e-9 for r in q.itertuples()) and len(q) == 5)
        out[name] = row
    summary["candidates"] = out
    (RES / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8")
    print("wrote", RES / "summary.json")
    for name, row in out.items():
        c, e = row["cur515450"], row["earlyprox"]
        print(f"{name:36s} | cur {c['dv4']:+.2f} ann {c['ann_return_diff']:+.2f}% t {c['t_stat']:+.2f} | "
              f"early {e['dv4']:+.2f} ann {e['ann_return_diff']:+.2f}% t {e['t_stat']:+.2f} | ext {row['external_dv4']}")


if __name__ == "__main__":
    main()
