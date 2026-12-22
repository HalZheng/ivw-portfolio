"""Frontier screen 1: ensembles, trend/vol overlays, turnover smoothing, correlation triggers."""
import sys
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd

from _lab import config_for, load, run, targets_for  # noqa: E402
from _gc_robust import defense_targets, full_metrics, trigger_dates  # noqa: E402
from _core import fusion_targets  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402

OUT = Path("out/research")
TAG = {False: "current", True: "early"}


def evaluate(ctx, cfg, tg, preset="guard-4", **kw):
    res = run(ctx, tg, preset=preset, **kw)
    return res, full_metrics(res, cfg)


def overlay_trend(tg, ctx, kind, lookback=200, frac=1.0, to_bond=False):
    cols = list(ctx["symbols"])
    bond, risky = cols[0], cols[1:]
    total = ctx["total"][cols]
    out = tg.copy()
    for d in tg.index:
        hist = total.loc[:d]
        w = out.loc[d].copy()
        cuts = {}
        for c in risky:
            sig = 0.0
            if kind == "ma":
                if len(hist) >= lookback:
                    sig = float(hist[c].iloc[-1] < hist[c].tail(lookback).mean())
            elif kind == "abs":
                if len(hist) >= lookback + 1:
                    sig = float(hist[c].iloc[-1] / hist[c].iloc[-1 - lookback] - 1 < 0)
            elif kind == "tsmom":
                if len(hist) >= lookback + 22:
                    sig = float(hist[c].iloc[-22] / hist[c].iloc[-1 - lookback] - 1 < 0)
            if sig:
                freed = w[c] * frac
                cuts[c] = freed
        if not cuts:
            continue
        for c, freed in cuts.items():
            w[c] -= freed
        freed_total = sum(cuts.values())
        if to_bond:
            add_bond = min(freed_total, max(0.0, 0.45 - w[bond]))
            w[bond] += add_bond
            w["CASH"] += freed_total - add_bond
        else:
            w["CASH"] += freed_total
        out.loc[d] = w
    return out


def overlay_rank(tg, ctx, lookback=120, keep=2, direction="top", frac=1.0):
    cols = list(ctx["symbols"])
    bond, risky = cols[0], cols[1:]
    total = ctx["total"][cols]
    out = tg.copy()
    for d in tg.index:
        hist = total.loc[:d]
        if len(hist) < lookback + 1:
            continue
        mom = hist[risky].iloc[-1] / hist[risky].iloc[-1 - lookback] - 1
        order = list(mom.sort_values(ascending=(direction == "bottom")).index)
        drop = order[keep:]
        if not drop:
            continue
        w = out.loc[d].copy()
        freed = 0.0
        for c in drop:
            freed += w[c] * frac
            w[c] -= w[c] * frac
        w["CASH"] += freed
        out.loc[d] = w
    return out


def overlay_risk_vol(tg, ctx, kind, target=0.08):
    cols = list(ctx["symbols"])
    risky = cols[1:]
    ret = ctx["ret"][cols]
    out = tg.copy()
    for d in tg.index:
        w = out.loc[d].copy()
        rw = w[risky]
        budget = rw.sum()
        if budget <= 1e-9:
            continue
        if kind == "voltarget":
            hist = ret.loc[:d].tail(60)
            if len(hist) < 60 or hist.isna().any().any():
                continue
            cov = hist.cov().to_numpy() * 252
            vec = w[cols].to_numpy()
            # non-risky vector: bond weight, cash gets 0 variance
            idx = [cols.index(c) for c in cols]
            rvec = np.zeros(len(cols)); bvec = vec.copy()
            rvec[1:] = vec[1:]
            bvec[1:] = 0.0
            A = rvec @ cov @ rvec
            B = 2 * rvec @ cov @ bvec
            C = bvec @ cov @ bvec - target ** 2
            if A <= 0:
                continue
            disc = B * B - 4 * A * C
            if disc < 0:
                factor = 0.0
            else:
                roots = [(-B + np.sqrt(disc)) / (2 * A), (-B - np.sqrt(disc)) / (2 * A)]
                feasible = [r for r in roots if r >= 0]
                factor = min([1.0] + feasible) if feasible else 0.0
            if factor < 1.0:
                new_risk = rw * factor
                w[risky] = new_risk
                w["CASH"] += budget - new_risk.sum()
                out.loc[d] = w
        elif kind == "volratio":
            hist = ret.loc[:d].tail(120)
            if len(hist) < 120:
                continue
            ratio = float((hist.tail(60).std() / hist.tail(120).std()).mean())
            factor = float(np.clip(1 - 0.5 * (ratio - 1.0), 0.5, 1.0))
            new_risk = rw * factor
            w[risky] = new_risk
            w["CASH"] += budget - new_risk.sum()
            out.loc[d] = w
    return out


def smooth_targets(tg, alpha):
    out = tg.copy()
    prev = None
    for d in tg.index:
        raw = tg.loc[d]
        if prev is None:
            new = raw.copy()
        else:
            new = alpha * prev + (1 - alpha) * raw
        out.loc[d] = new
        prev = new
    return out


def skip_small_rebalance(tg, band):
    out = tg.copy()
    held = None
    for d in tg.index:
        raw = tg.loc[d]
        if held is None:
            new = raw.copy()
        elif float((raw - held).abs().sum()) < band:
            new = held
        else:
            new = raw
        out.loc[d] = new
        held = new
    return out


def main():
    contexts, cfgs, presets = {}, {}, {}
    names = ["classic-4", "adaptive-4", "fusion-4", "guard-4", "guard-cash-4", "shrink-4", "tail-4"]
    for early in (False, True):
        ctx = load(early)
        contexts[early] = ctx
        cfgs[early] = config_for(ctx, "guard-4")
        presets[early] = {}
        for name in names:
            presets[early][name] = targets_for(ctx, name)

    rows = []

    def record(name, cat, tgs, note=""):
        r = dict(name=name, cat=cat, note=note)
        for early in (False, True):
            tag = "cur" if not early else "early"
            try:
                res, m = evaluate(contexts[early], cfgs[early], tgs[early])
            except InvVolError as exc:
                r[f"{tag}_error"] = exc.code
                for k in ("v2", "v3", "cagr", "mdd", "turnover", "sharpe", "underwater", "es1"):
                    r[f"{tag}_{k}"] = np.nan
                continue
            for k in ("v2", "v3", "cagr", "mdd", "turnover", "sharpe", "underwater", "es1"):
                r[f"{tag}_{k}"] = m[k]
        r["sum_v2"] = r.get("cur_v2", np.nan) + r.get("early_v2", np.nan)
        r["sum_v3"] = r.get("cur_v3", np.nan) + r.get("early_v3", np.nan)
        rows.append(r)
        print(f"{name:32s} {cat:12s} cur v2 {r['cur_v2']:.2f} v3 {r['cur_v3']:.2f} cagr {r['cur_cagr']:.2f} "
              f"mdd {r['cur_mdd']:.2f} to {r['cur_turnover']:.0f} | early v2 {r['early_v2']:.2f} "
              f"v3 {r['early_v3']:.2f} cagr {r['early_cagr']:.2f} mdd {r['early_mdd']:.2f} "
              f"to {r['early_turnover']:.0f} | sum {r['sum_v2']:.2f}/{r['sum_v3']:.2f}"
              f"{' ERR:' + r.get('cur_error','') + r.get('early_error','') if r.get('cur_error') or r.get('early_error') else ''}",
              flush=True)

    # ---- baselines ----
    for name in names:
        record(name, "baseline", {e: presets[e][name] for e in (False, True)})

    # ---- ensembles ----
    def combo(name, weights):
        tgs = {}
        for e in (False, True):
            frame = None
            for pname, wt in weights.items():
                t = presets[e][pname]
                frame = t * wt if frame is None else frame + t * wt
            tgs[e] = frame
        record(name, "ensemble", tgs)

    combo("ens_g4_gc4_50", {"guard-4": .5, "guard-cash-4": .5})
    combo("ens_g4_gc4_25", {"guard-4": .75, "guard-cash-4": .25})
    combo("ens_g4_gc4_75", {"guard-4": .25, "guard-cash-4": .75})
    combo("ens_fusion_family5", {"fusion-4": .2, "guard-4": .2, "guard-cash-4": .2,
                                 "shrink-4": .2, "tail-4": .2})
    combo("ens_all7", {n: 1 / 7 for n in names})
    combo("ens_guard_adaptive", {"guard-4": .5, "adaptive-4": .5})
    combo("ens_cash_adaptive", {"guard-cash-4": .5, "adaptive-4": .5})
    combo("ens_guard_adaptive_cash", {"guard-4": 1 / 3, "adaptive-4": 1 / 3, "guard-cash-4": 1 / 3})
    combo("ens_g4_shrink_tail", {"guard-4": 1 / 3, "shrink-4": 1 / 3, "tail-4": 1 / 3})

    # ---- guard covariance overlays ----
    for guard_name in ("multi_cap", "shrink_cap", "tail_guard"):
        for hc in (0.1, 0.55):
            if guard_name == "multi_cap" and hc in (0.1, 0.55):
                continue  # already baseline
            tgs = {e: fusion_targets(contexts[e], guard=guard_name, hot_cash=hc) for e in (False, True)}
            record(f"{guard_name}_cash{hc}", "guard", tgs)

    # ---- trend / momentum overlays ----
    for base_name in ("guard-4", "guard-cash-4"):
        for kind, lb, frac, to_bond, label in [
            ("ma", 200, 0.5, False, "ma200_half"),
            ("ma", 200, 1.0, False, "ma200_zero"),
            ("ma", 120, 0.5, False, "ma120_half"),
            ("ma", 120, 1.0, False, "ma120_zero"),
            ("abs", 120, 1.0, False, "absmom120_zero"),
            ("abs", 252, 1.0, False, "absmom252_zero"),
            ("tsmom", 252, 1.0, False, "tsmom12_1_zero"),
            ("ma", 200, 1.0, True, "ma200_zero_tobond"),
        ]:
            tgs = {e: overlay_trend(presets[e][base_name], contexts[e], kind, lb, frac, to_bond)
                   for e in (False, True)}
            record(f"{base_name}_{label}", "trend", tgs)

    for base_name in ("guard-4", "guard-cash-4"):
        for lb in (60, 120, 252):
            for keep in (1, 2):
                for d in ("top", "bottom"):
                    tgs = {e: overlay_rank(presets[e][base_name], contexts[e], lb, keep, d)
                           for e in (False, True)}
                    record(f"{base_name}_{d}{keep}_{lb}", "rank", tgs)

    # ---- vol-managed overlays ----
    for base_name in ("guard-4", "guard-cash-4"):
        for target in (0.06, 0.07, 0.08, 0.09, 0.10, 0.12):
            tgs = {e: overlay_risk_vol(presets[e][base_name], contexts[e], "voltarget", target)
                   for e in (False, True)}
            record(f"{base_name}_voltarget{target:.2f}", "vol", tgs)
        tgs = {e: overlay_risk_vol(presets[e][base_name], contexts[e], "volratio")
               for e in (False, True)}
        record(f"{base_name}_volratio_scale", "vol", tgs)

    # ---- bond-risk correlation triggers ----
    for base_name in ("guard-4",):
        for th in (0.10, 0.20, 0.30):
            for combine in ("only", "or_vol"):
                tgs = {}
                for e in (False, True):
                    ctx = contexts[e]
                    cols = list(ctx["symbols"])
                    ret = ctx["ret"][cols]
                    tg = presets[e][base_name]
                    dates = []
                    for d in tg.index:
                        hist = ret.loc[:d].tail(60)
                        if len(hist) < 60:
                            continue
                        corr = hist.corr().loc[cols[0], cols[1:]].mean()
                        cond = corr > th
                        if cond:
                            dates.append(d)
                    if combine == "or_vol":
                        dates = sorted(set(dates) | set(trigger_dates(ctx, tg)))
                    tgs[e] = defense_targets(tg, dates)
                record(f"{base_name}_bondcorr{th:.2f}_{combine}", "corr", tgs)

    # ---- smoothing / deadband ----
    for base_name in ("guard-4", "guard-cash-4"):
        for alpha in (0.25, 0.5, 0.75):
            tgs = {e: smooth_targets(presets[e][base_name], alpha) for e in (False, True)}
            record(f"{base_name}_smooth{alpha}", "smooth", tgs)
        for band in (0.05, 0.10, 0.15, 0.20):
            tgs = {e: skip_small_rebalance(presets[e][base_name], band) for e in (False, True)}
            record(f"{base_name}_skip{band}", "smooth", tgs)

    table = pd.DataFrame(rows).sort_values("sum_v2", ascending=False)
    table.to_csv(OUT / "_frontier1_results.csv", index=False)
    print("\nTOP 25 by sum_v2:")
    print(table.head(25)[["name", "cat", "cur_v2", "cur_v3", "cur_cagr", "cur_mdd", "cur_turnover",
                          "early_v2", "early_v3", "early_cagr", "early_mdd", "early_turnover",
                          "sum_v2", "sum_v3"]].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
