"""Deep robustness comparison of top frontier candidates vs guard-cash-4."""
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd

from _lab import config_for, load, run, targets_for  # noqa: E402
from _gc_robust import defense_targets, full_metrics, trigger_dates  # noqa: E402
from _frontier1 import skip_small_rebalance  # noqa: E402
from _frontier2 import Prep, build_targets  # noqa: E402
from _frontier4 import ml_walkforward, overlay_ml_tilt  # noqa: E402
from ivw.backtest import compute_metrics  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402
from ivw.strategy import cap_row  # noqa: E402

OUT = Path("out/research")


def score_shrink_base(prep, factor):
    """No-hot-guard shrink_cap base targets (factor on 90d correlation score)."""
    cols, risky, bond = prep.cols, prep.risky, prep.bond
    bw = prep.bond_weight()
    out = {}
    for d in prep.dates:
        budget = 0.9 - bw[d]
        shares = pd.Series(prep.core_weights(d, "baseline"), index=risky)
        shares = cap_row(shares / shares.sum(), 0.45 / budget)
        raw = shares * budget
        hist = prep.ret[risky].loc[:d].tail(90)
        score = (hist.corr().sum(skipna=False) - 1) * factor
        risky_w = budget * cap_row(raw * np.exp(-score), 0.45 / budget)
        out[d] = {bond: bw[d], **risky_w.to_dict(), "CASH": 0.1}
    return pd.DataFrame(out).T[[*cols, "CASH"]]


def tilt_base(prep, power, c):
    cols, risky, bond = prep.cols, prep.risky, prep.bond
    bw = prep.bond_weight()
    scores = prep.corr_scores()
    out = {}
    method = f"baseline_tilt_p{power}_c{c}"
    for d in prep.dates:
        budget = 0.9 - bw[d]
        shares = pd.Series(prep.core_weights(d, method), index=risky)
        shares = cap_row(shares / shares.sum(), 0.45 / budget)
        raw = shares * budget
        risky_w = budget * cap_row(raw * np.exp(-scores[d]), 0.45 / budget)
        out[d] = {bond: bw[d], **risky_w.to_dict(), "CASH": 0.1}
    return pd.DataFrame(out).T[[*cols, "CASH"]]


def period_stats(res, cfg, start, end):
    eq = res.equity
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    curve = eq.loc[start:end]
    if len(curve) < 2:
        return None
    pos = eq.index.get_loc(curve.index[0])
    anchor = float(eq.iloc[pos - 1]) if pos > 0 else cfg.initial_cash
    daily = pd.concat([pd.Series([anchor]), curve.reset_index(drop=True)]).pct_change().dropna()
    n = len(curve)
    out = dict(total=100 * (curve.iloc[-1] / anchor - 1),
               cagr=100 * ((curve.iloc[-1] / anchor) ** (252 / n) - 1),
               mdd=100 * (curve / curve.cummax().clip(lower=anchor) - 1).min())
    if n >= 756:
        trades = res.trades[pd.to_datetime(res.trades.date).between(curve.index[0], end)]
        weights = res.weights.copy()
        weights.index = pd.to_datetime(weights.index)
        weights = weights.loc[curve.index[0]:end]
        m = compute_metrics(curve, weights, trades, replace(cfg, initial_cash=anchor))
        out["v4"] = m["scorecard_v4"]["total"]
        out["v2"] = out["v4"]
    return out


def main():
    contexts, cfgs, tgs, preps, hots, triggers = {}, {}, {}, {}, {}, {}
    bases = {}
    for early in (False, True):
        ctx = load(early)
        contexts[early] = ctx
        cfgs[early] = config_for(ctx, "guard-4")
        tgs[early] = targets_for(ctx, "guard-4")
        preps[early] = Prep(ctx, tgs[early])
        triggers[early] = trigger_dates(ctx, tgs[early])
        hots[early] = set(triggers[early])

    candidates = {}
    # build no-hot base for each candidate, then apply defense at official trigger dates
    def nh(early, base):
        return defense_targets(base, triggers[early])

    candidates["guard-4"] = {e: tgs[e] for e in (False, True)}
    candidates["guard-cash-4"] = {e: nh(e, tgs[e]) for e in (False, True)}
    candidates["cash-shrink0.75"] = {e: nh(e, score_shrink_base(preps[e], 0.75)) for e in (False, True)}
    candidates["cash-shrink0.50"] = {e: nh(e, score_shrink_base(preps[e], 0.50)) for e in (False, True)}
    candidates["cash-shrink0.25"] = {e: nh(e, score_shrink_base(preps[e], 0.25)) for e in (False, True)}
    candidates["cash-tilt-c0.25"] = {e: nh(e, tilt_base(preps[e], 1.5, 0.25)) for e in (False, True)}
    candidates["cash-tilt-c0.30"] = {e: nh(e, tilt_base(preps[e], 1.5, 0.30)) for e in (False, True)}
    candidates["cash-nooverlay"] = {e: nh(e, build_targets(preps[e], core="baseline", guard="multi_cap",
                                                           hot_cash=0.55, hot_dates=set(), overlay=False))
                                   for e in (False, True)}
    # skip0.05 applied after full cash target
    candidates["cash-skip0.05"] = {e: skip_small_rebalance(candidates["guard-cash-4"][e], 0.05)
                                   for e in (False, True)}
    candidates["shrink0.75-skip0.05"] = {e: skip_small_rebalance(candidates["cash-shrink0.75"][e], 0.05)
                                         for e in (False, True)}
    # ML tilt on shrink-cash base and on cash base
    preds = {}
    for e in (False, True):
        preds[e], _, _ = ml_walkforward(contexts[e], list(tgs[e].index), min_train=24, alpha=10.0)
    candidates["cash-mltilt0.2"] = {e: nh(e, overlay_ml_tilt(tgs[e], preps[e], preds[e], c=0.2))
                                     for e in (False, True)}
    candidates["shrink0.75-mltilt0.2"] = {
        e: overlay_ml_tilt(candidates["cash-shrink0.75"][e], preps[e], preds[e], c=0.2)
        for e in (False, True)}
    # also shrink0.75 + tilt c=0.25 combination? approximate averaging target? skip

    # ---- standard + scenario metrics ----
    scenarios = {
        "std": {},
        "stress": dict(initial_cash=100_000, slippage_bps=10),
        "small50k": dict(initial_cash=50_000),
        "delay1": dict(delay=1),
        "delay2": dict(delay=2),
        "slip20": dict(slippage_bps=20),
        "slip50": dict(slippage_bps=50),
    }
    rows = []
    for name, tgs_map in candidates.items():
        for e in (False, True):
            tag = "cur" if not e else "early"
            for sc, kw in scenarios.items():
                try:
                    res = run(contexts[e], tgs_map[e], preset="guard-4", **kw)
                    m = full_metrics(res, cfgs[e])
                except InvVolError as exc:
                    rows.append(dict(name=name, sample=tag, scenario=sc, status=exc.code))
                    continue
                rows.append(dict(name=name, sample=tag, scenario=sc, status="OK",
                                 v2=m["v2"], v3=m["v3"], cagr=m["cagr"], mdd=m["mdd"],
                                 turnover=m["turnover"], sharpe=m["sharpe"], uw=m["underwater"],
                                 es1=m["es1"]))
    table = pd.DataFrame(rows)
    table.to_csv(OUT / "_candidate_deep_scenarios.csv", index=False)
    piv = table[table.status == "OK"].pivot_table(index="name", columns=["sample", "scenario"],
                                                  values="v2", aggfunc="first")
    print("\nV2 by candidate and scenario:")
    print(piv.round(2).to_string())

    # ---- scenarios differences vs guard-cash-4 ----
    for e_tag in ("cur", "early"):
        base = table[(table.name == "guard-cash-4") & (table["sample"] == e_tag)].set_index("scenario")
        print(f"\n{ e_tag } dv2 vs guard-cash-4:")
        for name in candidates:
            sub = table[(table.name == name) & (table["sample"] == e_tag)].set_index("scenario")
            if sub.status.iloc[0] != "OK":
                continue
            diffs = (sub["v2"] - base["v2"]).round(2)
            print(f"  {name:26s} " + " ".join(f"{sc}:{diffs.get(sc, np.nan):+.2f}" for sc in scenarios))

    # ---- rolling 756d windows and subperiods for top candidates ----
    top = ["guard-cash-4", "cash-shrink0.75", "cash-shrink0.50", "cash-shrink0.25",
           "cash-tilt-c0.25", "cash-skip0.05", "cash-mltilt0.2", "shrink0.75-mltilt0.2"]
    from validate_research import window  # noqa: E402
    print("\nrolling 756d windows (vs guard-cash-4):")
    for e in (False, True):
        tag = "cur" if not e else "early"
        res_base = run(contexts[e], candidates["guard-cash-4"][e], preset="guard-4")
        days = res_base.equity.index[755:][::-63]
        base_scores = pd.Series({d: window(res_base, cfgs[e], d) for d in days})
        for name in top:
            res = run(contexts[e], candidates[name][e], preset="guard-4")
            scores = pd.Series({d: window(res, cfgs[e], d) for d in days})
            diff = scores - base_scores
            print(f"  {tag:5s} {name:24s} wins {int((diff>0).sum())}/{len(diff)} "
                  f"mean {diff.mean():+.2f} min {diff.min():+.2f} max {diff.max():+.2f}")

    # ---- subperiods ----
    print("\nsubperiods:")
    periods = ([("2015-2017", "2015-01-05", "2017-12-29"), ("2018-2020", "2018-01-02", "2020-12-31")]
               if False else None)
    for e in (False, True):
        if e:
            periods = [("2015-2017", "2015-01-05", "2017-12-29"), ("2018-2020", "2018-01-02", "2020-12-31")]
        else:
            periods = [("2021-2022", "2021-01-04", "2022-12-30"), ("2023-2026", "2023-01-03", "2026-11-30")]
        tag = "cur" if not e else "early"
        for name in ["guard-cash-4", *top[1:]]:
            res = run(contexts[e], candidates[name][e], preset="guard-4")
            vals = " ".join(
                f"{pn}:{period_stats(res, cfgs[e], s, en)['cagr']:+.2f}%/{period_stats(res, cfgs[e], s, en)['mdd']:.2f}%"
                + (f"/v4 {period_stats(res, cfgs[e], s, en)['v4']:.1f}" if "v4" in period_stats(res, cfgs[e], s, en) else "")
                for pn, s, en in periods)
            print(f"  {tag:5s} {name:24s} {vals}")


if __name__ == "__main__":
    main()
