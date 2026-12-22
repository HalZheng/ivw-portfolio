"""Robustness evaluation of guard-cash-4 vs guard-4 on both research samples."""
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd

from _lab import config_for, load, run, targets_for  # noqa: E402
from validate_research import window  # noqa: E402
from ivw.backtest import compute_metrics  # noqa: E402

OUT = Path("out/research")
TAG = {False: "current", True: "early"}
SEEDS = (pd.Timestamp("2014-12-31"), pd.Timestamp("2020-12-31"))


def full_metrics(res, cfg):
    m = res.metrics
    # v2/v3 were removed from production scoring.  These scripts now report
    # v4; the v2/v3 keys remain as aliases so older research call sites still
    # run, but results are NOT comparable to the historical v2/v3 logs.
    card = m["scorecard_v4"]
    daily = res.equity / res.equity.shift(fill_value=cfg.initial_cash) - 1
    return dict(
        v4=card["total"], v2=card["total"], v3=card["total"],
        cagr=100 * m["cagr"], mdd=100 * m["max_drawdown"],
        sharpe=m["sharpe"], turnover=100 * m["annual_turnover"],
        underwater=card["values"]["longest_underwater"],
        worst_year=100 * card["values"]["worst_year"],
        worst3=100 * card["values"]["worst_three_year_cagr"],
        es1=100 * daily.nsmallest(int(np.ceil(len(daily) / 100))).mean(),
        es5=100 * daily.nsmallest(int(np.ceil(len(daily) / 20))).mean(),
        mean_dd=100 * (res.equity / res.equity.cummax().clip(lower=cfg.initial_cash) - 1).mean(),
        fees=float(res.trades.amount.sum()) if "amount" in res.trades else np.nan,
        exposure=float((1 - res.weights["CASH"]).mean()),
        risk_exposure=float(res.weights[[c for c in res.weights.columns if c != "CASH"]].drop(
            columns=["CASH"], errors="ignore").sum(axis=1).mean()),
    )


def defense_targets(guard_targets, dates, cash=0.55, bond_cap=0.45):
    """Replace targets on dates with the hot-defense allocation (based on guard-4 targets)."""
    out = guard_targets.copy()
    cols = [c for c in guard_targets.columns if c != "CASH"]
    bond = cols[0]
    risky = cols[1:]
    for d in dates:
        if d not in out.index:
            continue
        bond_w = min(bond_cap, 1.0 - cash)
        budget = max(0.0, 1.0 - bond_w - cash)
        base = guard_targets.loc[d, risky].astype(float)
        total = base.sum()
        out.loc[d, :] = 0.0
        out.loc[d, bond] = bond_w
        if budget > 0 and total > 0:
            out.loc[d, risky] = base / total * budget
        out.loc[d, "CASH"] = cash
    return out


def trigger_dates(ctx, guard_targets, *, short=60, long=120, thresh=1.2,
                  agg="mean", count_k=2, recover=True, use_ewma=False):
    """Monthly hot-defense trigger dates using non-bond ETF total returns."""
    cols = [c for c in guard_targets.columns if c != "CASH"]
    risky = cols[1:]
    ret = ctx["ret"][risky]

    def stat(hist):
        if use_ewma:
            ratios = hist.ewm(halflife=short).std().iloc[-1] / hist.ewm(halflife=long).std().iloc[-1]
        else:
            ratios = hist.tail(short).std() / hist.tail(long).std()
        if agg == "mean":
            return float(ratios.mean())
        if agg == "median":
            return float(ratios.median())
        if agg == "max":
            return float(ratios.max())
        if agg == "min":
            return float(ratios.min())
        if agg == "count":
            return float((ratios > thresh).sum())
        raise ValueError(agg)

    def hot_at(hist):
        value = stat(hist)
        if agg == "count":
            return value >= count_k
        return value > thresh

    dates = []
    for d in guard_targets.index:
        hist = ret.loc[:d].tail(long)
        if len(hist) < long:
            continue
        hot = hot_at(hist)
        if hot and recover:
            recovered = False
            if (hist.tail(10).sum() > 0).sum() >= 2 and d not in SEEDS:
                previous = d.replace(day=1) - pd.Timedelta(days=1)
                prior = ret.loc[:previous]
                if len(prior) >= long:
                    recovered = hot_at(prior.tail(long))
            hot = not recovered
        if hot:
            dates.append(d)
    return dates


def period_stats(res, cfg, start, end):
    eq = res.equity
    start = pd.Timestamp(start)
    end = pd.Timestamp(end)
    curve = eq.loc[start:end]
    if len(curve) < 2:
        return None
    pos = eq.index.get_loc(curve.index[0])
    anchor = float(eq.iloc[pos - 1]) if pos > 0 else cfg.initial_cash
    daily = pd.concat([pd.Series([anchor]), curve.reset_index(drop=True)]).pct_change().dropna()
    n = len(curve)
    out = dict(
        total=round(100 * (curve.iloc[-1] / anchor - 1), 2),
        cagr=round(100 * ((curve.iloc[-1] / anchor) ** (252 / n) - 1), 2),
        mdd=round(100 * (curve / curve.cummax().clip(lower=anchor) - 1).min(), 2),
        sharpe=round(float(daily.mean() / daily.std() * np.sqrt(252)), 2) if daily.std() > 0 else np.nan,
    )
    if n >= 756:
        trades = res.trades[pd.to_datetime(res.trades.date).between(curve.index[0], end)]
        weights = res.weights.copy()
        weights.index = pd.to_datetime(weights.index)
        weights = weights.loc[curve.index[0]:end]
        m = compute_metrics(curve, weights, trades, replace(cfg, initial_cash=anchor))
        out["v4"] = m["scorecard_v4"]["total"]
        out["v2"] = out["v4"]
        out["v3"] = out["v4"]
    return out


def eval_targets(ctx, cfg, targets, *, preset="guard-4", **kwargs):
    res = run(ctx, targets, preset=preset, **kwargs)
    return res, full_metrics(res, cfg)


def main():
    summary_rows = []
    for early in (False, True):
        tag = TAG[early]
        ctx = load(early)
        cfg = config_for(ctx, "guard-4")
        cfg_c = config_for(ctx, "guard-cash-4")
        tg_g = targets_for(ctx, "guard-4")
        tg_c = targets_for(ctx, "guard-cash-4")
        cols = list(ctx["symbols"])
        risky = cols[1:]
        diffs = (tg_c - tg_g).abs().max(axis=1)
        actual_dates = list(diffs[diffs > 1e-9].index)
        trig_default = trigger_dates(ctx, tg_g)
        print(f"\n===== {tag} =====")
        print("actual differing dates", [str(d.date()) for d in actual_dates])
        print("default trigger dates ", [str(d.date()) for d in trig_default])
        recon = defense_targets(tg_g, trig_default, cash=0.55)
        print("max diff recon vs production cash4:", float((recon - tg_c).abs().max().max()))

        # ---- trigger diagnostics with non-bond only ----
        ret = ctx["ret"][risky]
        rows = []
        for d in tg_g.index:
            hist = ret.loc[:d].tail(120)
            ratio = float((hist.tail(60).std() / hist.tail(120).std()).mean())
            hot = ratio > 1.2
            rec = False
            if hot and (hist.tail(10).sum() > 0).sum() >= 2 and d not in SEEDS:
                prev = d.replace(day=1) - pd.Timedelta(days=1)
                prior = ret.loc[:prev]
                if len(prior) >= 120:
                    rec = float((prior.tail(60).std() / prior.tail(120).std()).mean()) > 1.2
            rows.append(dict(date=d, ratio=ratio, hot=hot, recover=rec, differ=d in actual_dates))
        diag = pd.DataFrame(rows).set_index("date")
        print(diag[(diag.hot) | (diag.differ)].round(3).to_string())

        # ---- base results ----
        res_g, mg = eval_targets(ctx, cfg, tg_g)
        res_c, mc = eval_targets(ctx, cfg_c, tg_c, preset="guard-cash-4")
        print("\nbase guard-4 :", {k: round(v, 3) if isinstance(v, float) else v for k, v in mg.items()})
        print("base cash-4  :", {k: round(v, 3) if isinstance(v, float) else v for k, v in mc.items()})
        print("delta        :", {k: round(mc[k] - mg[k], 3) for k in mg})

        # ---- annual returns ----
        annual_g = {a["year"]: 100 * a["return"] for a in res_g.metrics["annual_returns"]}
        annual_c = {a["year"]: 100 * a["return"] for a in res_c.metrics["annual_returns"]}
        print("\nannual returns (%):")
        print(pd.DataFrame({"guard4": annual_g, "cash4": annual_c}).assign(
            diff=lambda x: x.cash4 - x.guard4).round(2).to_string())

        # ---- subperiods ----
        periods = ([("full", "2015-01-05", "2020-12-31"), ("2015-2017", "2015-01-05", "2017-12-29"),
                    ("2018-2020", "2018-01-02", "2020-12-31"), ("2019-2020", "2019-01-02", "2020-12-31")]
                   if early else
                   [("full", "2021-01-04", "2026-11-30"), ("2021-2022", "2021-01-04", "2022-12-30"),
                    ("2023-2026", "2023-01-03", "2026-11-30"), ("2025-2026", "2025-01-02", "2026-11-30")])
        print("\nsubperiods:")
        for name, start, end in periods:
            pg = period_stats(res_g, cfg, start, end)
            pc = period_stats(res_c, cfg_c, start, end)
            print(f"  {name:10s} guard4 {pg} \n             cash4  {pc}")

        # ---- scenarios ----
        scenarios = {
            "standard": dict(),
            "stress_100k_10bp": dict(initial_cash=100_000, slippage_bps=10),
            "small_50k": dict(initial_cash=50_000),
            "small_100k": dict(initial_cash=100_000),
            "slip_10bp": dict(slippage_bps=10),
            "slip_20bp": dict(slippage_bps=20),
            "slip_50bp": dict(slippage_bps=50),
            "delay_1": dict(delay=1),
            "delay_2": dict(delay=2),
        }
        print("\nscenarios (v2 / v3 / cagr / mdd / turnover / ES1):")
        for name, kw in scenarios.items():
            _, a = eval_targets(ctx, cfg, tg_g, **kw)
            _, b = eval_targets(ctx, cfg_c, tg_c, preset="guard-cash-4", **kw)
            print(f"  {name:16s} guard4 {a['v2']:.2f}/{a['v3']:.2f}/{a['cagr']:.2f}/{a['mdd']:.2f}/"
                  f"{a['turnover']:.0f}/{a['es1']:.3f}   cash4 {b['v2']:.2f}/{b['v3']:.2f}/"
                  f"{b['cagr']:.2f}/{b['mdd']:.2f}/{b['turnover']:.0f}/{b['es1']:.3f}  "
                  f"dv2 {b['v2']-a['v2']:+.2f}")

        # ---- static de-risking matched on average non-bond exposure ----
        exp_g = float(res_g.weights[risky].sum(axis=1).mean())
        exp_c = float(res_c.weights[risky].sum(axis=1).mean())
        lam = exp_c / exp_g
        print(f"\nrisk-asset avg exposure guard4 {exp_g:.4f} cash4 {exp_c:.4f} matched lambda {lam:.4f}")
        for l in (0.80, 0.85, 0.90, 0.95, lam):
            tg_s = tg_g.copy()
            rb = tg_g[risky].sum(axis=1)
            tg_s[risky] = tg_g[risky].mul(l)
            tg_s["CASH"] = tg_g["CASH"] + (1 - l) * rb
            _, ms = eval_targets(ctx, cfg, tg_s)
            print(f"  static risk*(1-{(1-l)*100:.2f}%) : v2 {ms['v2']:.2f} v3 {ms['v3']:.2f} "
                  f"cagr {ms['cagr']:.2f} mdd {ms['mdd']:.2f} turn {ms['turnover']:.0f} "
                  f"uw {ms['underwater']} es1 {ms['es1']:.3f}")

        # ---- threshold sweep ----
        print("\nthreshold sweep (cash 0.55):")
        for th in (1.05, 1.10, 1.15, 1.20, 1.25, 1.30, 1.40):
            ds = trigger_dates(ctx, tg_g, thresh=th)
            tg_v = defense_targets(tg_g, ds)
            _, mv = eval_targets(ctx, cfg, tg_v)
            print(f"  th={th:.2f} n={len(ds):2d} v2 {mv['v2']:.2f} v3 {mv['v3']:.2f} "
                  f"cagr {mv['cagr']:.2f} mdd {mv['mdd']:.2f} turn {mv['turnover']:.0f} "
                  f"uw {mv['underwater']} es1 {mv['es1']:.3f}")

        # ---- cash sweep ----
        print("\ncash sweep (threshold 1.20):")
        for c in (0.15, 0.25, 0.35, 0.45, 0.55, 0.65, 0.75):
            tg_v = defense_targets(tg_g, trig_default, cash=c)
            _, mv = eval_targets(ctx, cfg, tg_v)
            print(f"  cash={c:.2f} v2 {mv['v2']:.2f} v3 {mv['v3']:.2f} cagr {mv['cagr']:.2f} "
                  f"mdd {mv['mdd']:.2f} turn {mv['turnover']:.0f} uw {mv['underwater']} "
                  f"es1 {mv['es1']:.3f}")

        # ---- hot_level/cash combination ----
        print("\nbond cap sweep (cash 0.55):")
        for bc in (0.25, 0.30, 0.35, 0.40, 0.45):
            tg_v = defense_targets(tg_g, trig_default, cash=0.55, bond_cap=bc)
            _, mv = eval_targets(ctx, cfg, tg_v)
            print(f"  bond_cap={bc:.2f} v2 {mv['v2']:.2f} v3 {mv['v3']:.2f} cagr {mv['cagr']:.2f} "
                  f"mdd {mv['mdd']:.2f} turn {mv['turnover']:.0f}")

        # ---- trigger variants ----
        print("\ntrigger variants:")
        variants = [
            ("base", trig_default),
            ("no_recovery", trigger_dates(ctx, tg_g, recover=False)),
            ("median_agg", trigger_dates(ctx, tg_g, agg="median")),
            ("max_agg", trigger_dates(ctx, tg_g, agg="max")),
            ("count>=2", trigger_dates(ctx, tg_g, agg="count", count_k=2)),
            ("count>=3", trigger_dates(ctx, tg_g, agg="count", count_k=3)),
            ("win40_80", trigger_dates(ctx, tg_g, short=40, long=80)),
            ("win20_60", trigger_dates(ctx, tg_g, short=20, long=60)),
            ("win20_120", trigger_dates(ctx, tg_g, short=20, long=120)),
            ("win90_180", trigger_dates(ctx, tg_g, short=90, long=180)),
            ("win120_240", trigger_dates(ctx, tg_g, short=120, long=240)),
            ("ewma_10_20", trigger_dates(ctx, tg_g, short=10, long=20, use_ewma=True)),
            ("always_defend", list(tg_g.index)),
        ]
        for name, ds in variants:
            tg_v = defense_targets(tg_g, ds)
            _, mv = eval_targets(ctx, cfg, tg_v)
            print(f"  {name:14s} n={len(ds):2d} dates={[str(d.date()) for d in ds]} "
                  f"v2 {mv['v2']:.2f} v3 {mv['v3']:.2f} cagr {mv['cagr']:.2f} "
                  f"mdd {mv['mdd']:.2f} turn {mv['turnover']:.0f}")

        # ---- shifted trigger dates ----
        print("\nshift actual trigger dates (in monthly signal index):")
        idx = list(tg_g.index)
        for shift in (-3, -2, -1, 0, 1, 2, 3):
            ds = []
            for d in actual_dates:
                p = idx.index(d) + shift
                if 0 <= p < len(idx):
                    ds.append(idx[p])
            tg_v = defense_targets(tg_g, ds)
            _, mv = eval_targets(ctx, cfg, tg_v)
            print(f"  shift {shift:+d}: n={len(ds)} v2 {mv['v2']:.2f} v3 {mv['v3']:.2f} "
                  f"cagr {mv['cagr']:.2f} mdd {mv['mdd']:.2f}")

        # ---- rolling 756d windows ----
        rg = pd.Series({d: window(res_g, cfg, d) for d in res_g.equity.index[755:][::-63]})
        rc = pd.Series({d: window(res_c, cfg_c, d) for d in res_c.equity.index[755:][::-63]})
        dd = rc - rg
        print(f"\nrolling windows: wins {int((dd>0).sum())}/{len(dd)}; mean diff {dd.mean():+.2f}; "
              f"min {dd.min():+.2f}; max {dd.max():+.2f}")
        print(pd.DataFrame({"guard4": rg, "cash4": rc, "diff": dd}).round(2).to_string())

        summary_rows.append(dict(sample=tag, **{f"g_{k}": v for k, v in mg.items()},
                                 **{f"c_{k}": v for k, v in mc.items()}))

    pd.DataFrame(summary_rows).to_csv(OUT / "_gc_robust_summary.csv", index=False)
    print("\nsaved _gc_robust_summary.csv")


if __name__ == "__main__":
    main()
