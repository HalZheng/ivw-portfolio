"""Aggregate DXY overlay experiments into a compact results/summary.json."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402
from _lab import config_for, run  # noqa: E402

OUT = C.OUT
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


def china_candidate_stats(spec, syms, early, preset):
    ctx = C.make_china_ctx(syms, early)
    base = C.china_targets(ctx, preset)
    if spec["kind"] == "tilt":
        tg = C.tilt_targets(ctx, base, corr_window=spec["w"], mom_window=spec["m"],
                            lam=spec["lam"], kind=spec["kind_"], scope=spec["scope"])
    elif spec["kind"] == "derisk":
        tg = C.derisk_targets(ctx, base, mom_window=spec["m"], k=spec["k"],
                              threshold=spec["thr"])
    elif spec["kind"] == "corrpen":
        tg = C.corr_penalty_targets(ctx, base, corr_window=spec["w"], gamma=spec["gamma"],
                                    scope="risky")
    elif spec["kind"] == "defense":
        tg = C.defense_targets(ctx, base, C.dxy_shock_dates(ctx, base, mom_window=spec["m"],
                                                            z_thresh=spec["zthr"]))
    else:
        raise ValueError(spec)
    C.check_targets(tg)
    cfg = config_for(ctx, preset)
    rb = run(ctx, base, preset=preset)
    rt = run(ctx, tg, preset=preset)
    mb = rb.equity.resample("ME").last().pct_change().dropna()
    mt = rt.equity.resample("ME").last().pct_change().dropna()
    diff = (mt - mb.reindex(mt.index)).dropna().to_numpy() * 100
    t = diff.mean() / (diff.std(ddof=1) / np.sqrt(len(diff)))
    (lo, hi), p = bootstrap_mean(diff)
    ann = 100 * ((1 + diff / 100).prod() ** (12 / len(diff)) - 1)
    chg = (tg - base).abs()
    card_b = rb.metrics["scorecard_v4"]
    card_t = rt.metrics["scorecard_v4"]
    return dict(
        v4_base=float(card_b["total"]), v4=float(card_t["total"]),
        dv4=float(card_t["total"] - card_b["total"]),
        cagr_base=100 * float(rb.metrics["cagr"]), cagr=100 * float(rt.metrics["cagr"]),
        mdd_base=100 * float(rb.metrics["max_drawdown"]), mdd=100 * float(rt.metrics["max_drawdown"]),
        turnover=100 * float(rt.metrics["annual_turnover"]),
        ann_return_diff=float(ann), mean_monthly_diff_pct=float(diff.mean()),
        t_stat=float(t), boot_ci=[float(lo), float(hi)], p_mean_gt_0=float(p),
        pos_months=int((diff > 0).sum()), months=int(len(diff)),
        avg_abs_weight_change_pct=100 * float(chg.mean().mean()),
        max_abs_weight_change_pct=100 * float(chg.max().max()),
    )


def main():
    RES.mkdir(parents=True, exist_ok=True)
    df_china = pd.read_csv(OUT / "dollar_sweep_china.csv")
    df_ext = pd.read_csv(OUT / "dollar_sweep_external.csv")
    df_extn = pd.read_csv(OUT / "dollar_sweep_external_neighbors.csv")
    df_cn_cp = pd.read_csv(OUT / "dollar_sweep_corrpen_china.csv")
    df_ex_cp = pd.read_csv(OUT / "dollar_sweep_corrpen_external.csv")
    desc = json.loads((OUT / "dollar_describe.json").read_text(encoding="utf8"))

    summary = {"date": "2026-12-27", "baselines_v4": BASE, "describe": desc}

    # 1) China grid summaries
    grid = {}
    for (ds, fam), g in df_china[df_china.family != "base"].groupby(["dataset", "family"]):
        ok = g[g.error.isna()]
        dv = ok.dv4 if "dv4" in ok else ok.v4 - BASE[ds]
        grid[f"{ds}/{fam}"] = {
            "configs": int(len(g)), "failed": int(len(g) - len(ok)),
            "mean_dv4": round(float((ok.v4 - BASE[ds]).mean()), 3),
            "median_dv4": round(float((ok.v4 - BASE[ds]).median()), 3),
            "positive": int(((ok.v4 - BASE[ds]) > 0).sum()),
            "min_dv4": round(float((ok.v4 - BASE[ds]).min()), 3),
            "max_dv4": round(float((ok.v4 - BASE[ds]).max()), 3),
        }
        best = ok.loc[(ok.v4 - BASE[ds]).idxmax()]
        grid[f"{ds}/{fam}"]["best"] = {k: (None if pd.isna(best.get(k)) else best.get(k))
                                       for k in ("scope", "kind", "w", "m", "lam", "k", "thr",
                                                 "zthr", "v4")}
    summary["china_grid"] = grid

    # 2) corrpen five-panel grid
    cp = pd.concat([df_cn_cp, df_ex_cp], ignore_index=True)
    cp = cp[cp.scope != "base"].copy()
    cp["dv4"] = cp.v4 - cp.dataset.map(BASE)
    pv = cp.pivot_table(index=["w", "gamma"], columns="dataset", values="dv4").round(2)
    all_nonneg = pv[(pv[PANELS] >= -1e-9).all(axis=1)]
    summary["corrpen_all_nonneg"] = [
        {"w": int(w), "gamma": float(g), **{p: float(pv.loc[(w, g), p]) for p in PANELS}}
        for (w, g) in all_nonneg.index
    ]
    pv_mean = pv.mean(axis=1).sort_values(ascending=False)
    summary["corrpen_best_mean"] = [
        {"w": int(w), "gamma": float(g), "mean_dv4": round(float(pv_mean.loc[(w, g)]), 3),
         **{p: float(pv.loc[(w, g), p]) for p in PANELS}}
        for (w, g) in pv_mean.index[:8]
    ]

    # 3) candidate details
    candidates = [
        ("tilt_beta_w250_m250_l0.2_risky", dict(kind="tilt", kind_="beta", w=250, m=250, lam=0.2, scope="risky")),
        ("tilt_beta_w250_m250_l0.3_risky", dict(kind="tilt", kind_="beta", w=250, m=250, lam=0.3, scope="risky")),
        ("tilt_corr_w120_m60_l0.2_risky", dict(kind="tilt", kind_="corr", w=120, m=60, lam=0.2, scope="risky")),
        ("derisk_all_m250_thr1.0_k0.4", dict(kind="derisk", m=250, k=0.4, thr=1.0)),
        ("derisk_all_m250_thr1.0_k0.6", dict(kind="derisk", m=250, k=0.6, thr=1.0)),
        ("corrpen_w60_g-0.25_risky", dict(kind="corrpen", w=60, gamma=-0.25)),
        ("corrpen_w60_g-0.4_risky", dict(kind="corrpen", w=60, gamma=-0.4)),
        ("corrpen_w20_g-0.25_risky", dict(kind="corrpen", w=20, gamma=-0.25)),
        ("defense_m20_z1.5", dict(kind="defense", m=20, zthr=1.5)),
    ]
    ext_tables = {
        "tilt_beta_w250_m250_l0.2_risky": df_extn[(df_extn.scope == "risky") & (df_extn.w == 250) &
                                                  (df_extn.m == 250) & (df_extn.lam == 0.2)],
        "tilt_beta_w250_m250_l0.3_risky": df_extn[(df_extn.scope == "risky") & (df_extn.w == 250) &
                                                  (df_extn.m == 250) & (df_extn.lam == 0.3)],
    }
    out = {}
    for name, spec in candidates:
        row = {"spec": spec}
        for ds, syms, early, preset in [("cur515450", ("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
                                        ("earlyprox", ("511010", "510880", "518880", "513100"), True, "guard-4")]:
            row[ds] = china_candidate_stats(spec, syms, early, preset)
        if name in ext_tables:
            t = ext_tables[name]
            row["external_dv4"] = {r.dataset: round(float(r.v4 - BASE[r.dataset]), 2) for r in t.itertuples()}
        elif spec["kind"] == "corrpen":
            t = df_ex_cp[(df_ex_cp.w == spec["w"]) & (df_ex_cp.gamma == spec["gamma"])]
            row["external_dv4"] = {r.dataset: round(float(r.v4 - BASE[r.dataset]), 2) for r in t.itertuples()}
        else:
            t = df_ext[df_ext.name == name]
            row["external_dv4"] = {r.dataset: round(float(r.v4 - BASE[r.dataset]), 2) for r in t.itertuples()}
        d = row["external_dv4"]
        row["all_three_external_nonneg"] = bool(d and all(v >= 0 for v in d.values()))
        out[name] = row
    summary["candidates"] = out
    (RES / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8")
    print("wrote", RES / "summary.json")
    for name, row in out.items():
        c, e = row["cur515450"], row["earlyprox"]
        print(f"{name:34s} | cur dv4 {c['dv4']:+.2f} ann {c['ann_return_diff']:+.2f}% t {c['t_stat']:+.2f} | "
              f"early dv4 {e['dv4']:+.2f} ann {e['ann_return_diff']:+.2f}% t {e['t_stat']:+.2f} | ext {row['external_dv4']}")
    print("corrpen all-nonneg:", len(summary["corrpen_all_nonneg"]))
    for x in summary["corrpen_all_nonneg"]:
        print(" ", x)


if __name__ == "__main__":
    main()
