"""Frontier screen 4: walk-forward ML overlays, correlation shrink grid, reversal tilt grid."""
import sys
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge, LogisticRegression
from sklearn.ensemble import RandomForestClassifier
from sklearn.preprocessing import StandardScaler

from _lab import config_for, load, run, targets_for  # noqa: E402
from _gc_robust import defense_targets, full_metrics, trigger_dates  # noqa: E402
from _frontier2 import Prep, build_targets  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402
from ivw.strategy import cap_row  # noqa: E402

OUT = Path("out/research")


def feature_frame(ctx, dates):
    cols = list(ctx["symbols"])
    bond, risky = cols[0], cols[1:]
    total = ctx["total"][cols]
    ret = total.pct_change()
    rows = {}
    for d in dates:
        ht = total.loc[:d]
        hr = ret.loc[:d]
        feats = {}
        for c in risky:
            r60 = hr[c].tail(60)
            r20 = hr[c].tail(20)
            r120 = hr[c].tail(120)
            def mom(n):
                if len(ht) < n + 1:
                    return 0.0
                return float(ht[c].iloc[-1] / ht[c].iloc[-1 - n] - 1)
            vol60 = float(hr[c].tail(60).std())
            vol20 = float(hr[c].tail(20).std())
            vol120 = float(hr[c].tail(120).std())
            feats[f"{c}_m1"] = mom(21) / (vol60 * np.sqrt(21) + 1e-12)
            feats[f"{c}_m3"] = mom(63) / (vol60 * np.sqrt(63) + 1e-12)
            feats[f"{c}_m6"] = mom(126) / (vol60 * np.sqrt(126) + 1e-12)
            feats[f"{c}_m12"] = mom(252) / (vol60 * np.sqrt(252) + 1e-12)
            feats[f"{c}_volratio"] = vol20 / (vol120 + 1e-12)
            feats[f"{c}_dd"] = float(ht[c].iloc[-1] / ht[c].tail(252).max() - 1)
            other = [x for x in risky if x != c]
            corr = hr[risky].tail(60).corr()
            feats[f"{c}_corr"] = float(corr.loc[c, other].mean())
            feats[f"{c}_bc"] = float(hr[[bond, c]].tail(60).corr().iloc[0, 1])
        rows[d] = feats
    return pd.DataFrame(rows).T


def ml_walkforward(ctx, dates, min_train=24, alpha=10.0):
    cols = list(ctx["symbols"])
    bond, risky = cols[0], cols[1:]
    feats = feature_frame(ctx, dates)
    total = ctx["total"][cols]
    # next month returns by signal date
    idx = list(dates)
    nxt = {}
    for i in range(len(idx) - 1):
        nxt[idx[i]] = (total.loc[idx[i + 1]] / total.loc[idx[i]] - 1)
    preds = {}
    probs = {}
    for i, d in enumerate(idx):
        if i < min_train:
            preds[d] = pd.Series(0.0, index=risky)
            probs[d] = 0.5
            continue
        train_dates = idx[:i]
        X = feats.loc[train_dates].to_numpy(dtype=float)
        scaler = StandardScaler().fit(X)
        Xs = scaler.transform(X)
        xt = scaler.transform(feats.loc[[d]].to_numpy(dtype=float))
        y_ex = []
        for td in train_dates:
            if td in nxt:
                y_ex.append(float((nxt[td][risky] - nxt[td][bond]).mean()))
        # per-asset ridge on excess return
        p = {}
        for c in risky:
            y = np.array([float(nxt[td][c] - nxt[td][bond]) for td in train_dates if td in nxt])
            if len(y) < 6:
                p[c] = 0.0
                continue
            model = Ridge(alpha=alpha).fit(Xs[:len(y)], y)
            p[c] = float(model.predict(xt)[0])
        preds[d] = pd.Series(p)
        # classifier: next-month composite risky return < 0
        y_cls = np.array([1 if (nxt[td][risky].mean() < 0) else 0
                          for td in train_dates if td in nxt])
        if len(np.unique(y_cls)) < 2:
            probs[d] = 0.5
        else:
            clf = LogisticRegression(C=0.5, max_iter=500).fit(Xs[:len(y_cls)], y_cls)
            probs[d] = float(clf.predict_proba(xt)[0, 1])
    return preds, probs, feats


def overlay_ml_tilt(base_tg, prep, preds, lam=0.5, c=0.3):
    cols = prep.cols
    risky = prep.risky
    bond = prep.bond
    out = base_tg.copy()
    for d in out.index:
        if d not in preds:
            continue
        w = out.loc[d].copy()
        # skip if already defended (all risky zero)
        if w[risky].sum() <= 1e-9:
            continue
        p = preds[d].reindex(risky)
        if p.std() < 1e-12:
            z = p * 0
        else:
            z = (p - p.mean()) / p.std()
        mult = 1 + c * np.tanh(z)
        # convert current risky weights to new relative tilt scaled to same budget
        budget = w[risky].sum()
        new = w[risky] * mult
        new = new.clip(lower=0)
        s = new.sum()
        if s <= 1e-12:
            continue
        # cap each at .45 total
        capped = cap_row(new / s, 0.45 / budget) * budget
        w[risky] = capped
        out.loc[d] = w
    return out


def main():
    contexts, cfgs, tgs, preps, hots = {}, {}, {}, {}, {}
    for early in (False, True):
        ctx = load(early)
        contexts[early] = ctx
        cfgs[early] = config_for(ctx, "guard-4")
        tgs[early] = targets_for(ctx, "guard-4")
        preps[early] = Prep(ctx, tgs[early])
        hots[early] = set(trigger_dates(ctx, tgs[early]))

    base = {e: tgs[e] for e in (False, True)}
    cash = {e: defense_targets(tgs[e], hots[e]) for e in (False, True)}

    rows = []

    def record(name, cat, tgs_map):
        r = dict(name=name, cat=cat)
        for early in (False, True):
            tag = "cur" if not early else "early"
            try:
                res = run(contexts[early], tgs_map[early], preset="guard-4")
                m = full_metrics(res, cfgs[early])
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
        print(f"{name:36s} {cat:10s} cur v2 {r['cur_v2']:.2f} v3 {r['cur_v3']:.2f} cagr {r['cur_cagr']:.2f} "
              f"mdd {r['cur_mdd']:.2f} to {r['cur_turnover']:.0f} | early v2 {r['early_v2']:.2f} "
              f"v3 {r['early_v3']:.2f} cagr {r['early_cagr']:.2f} mdd {r['early_mdd']:.2f} "
              f"to {r['early_turnover']:.0f} | sum {r['sum_v2']:.2f}/{r['sum_v3']:.2f}", flush=True)

    record("guard-4", "base", base)
    record("guard-cash-4", "base", cash)

    # ---- correlation shrink factor grid (90d and multi-window) ----
    def custom_score_targets(e, factor, mode):
        prep = preps[e]
        tg = tgs[e]
        risky = prep.risky
        bw = prep.bond_weight()
        sc = prep.corr_scores() if mode == "multi" else None
        out = tg.copy()
        for d in prep.dates:
            budget = 0.9 - bw[d]
            rw = prep.core_weights(d, "baseline")
            raw = pd.Series(rw, index=risky) * budget
            raw = raw / raw.sum()
            raw = cap_row(raw, 0.45 / budget) * budget
            if mode == "multi":
                score = sc[d] * factor
            else:
                hist = prep.ret[risky].loc[:d].tail(90)
                score = (hist.corr().sum(skipna=False) - 1) * factor
            risky_w = budget * cap_row(raw * np.exp(-score), 0.45 / budget)
            if d in hots[e]:
                risky_w = pd.Series(0.0, index=risky)
                w = {prep.bond: 0.45, **risky_w.to_dict(), "CASH": 0.55}
            else:
                w = {prep.bond: bw[d], **risky_w.to_dict(), "CASH": 0.1}
            out.loc[d] = w
        return out

    for mode in ("multi", "corr90"):
        for factor in (0.0, 0.25, 0.5, 0.75, 1.0, 1.25):
            tgmap = {e: custom_score_targets(e, factor, mode) for e in (False, True)}
            record(f"cash_{mode}_shrink{factor}", "shrink", tgmap)

    # ---- reversal tilt grid with cash defense ----
    def tilt_targets(e, power, c):
        prep = preps[e]
        tg = build_targets(prep, core="baseline", hot_cash=0.55, hot_dates=hots[e], overlay=True)
        return tg

    # build custom core via Prep with method name
    def build_tilt(e, power, c):
        prep = preps[e]
        # temporarily monkey: construct via core_weights custom is embedded in method name
        method = f"baseline_tilt_p{power}_c{c}"
        # custom build_targets copy for core method
        cols, risky, bond = prep.cols, prep.risky, prep.bond
        bw = prep.bond_weight()
        scores = prep.corr_scores()
        out = {}
        for d in prep.dates:
            budget = 0.9 - bw[d]
            shares = pd.Series(prep.core_weights(d, method), index=risky)
            shares = cap_row(shares / shares.sum(), 0.45 / budget)
            raw = shares * budget
            risky_w = budget * cap_row(raw * np.exp(-scores[d]), 0.45 / budget)
            if d in hots[e]:
                risky_w = pd.Series(0.0, index=risky)
                w = {bond: 0.45, **risky_w.to_dict(), "CASH": 0.55}
            else:
                w = {bond: bw[d], **risky_w.to_dict(), "CASH": 0.1}
            out[d] = w
        return pd.DataFrame(out).T[[*cols, "CASH"]]

    for c in (0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5):
        tgmap = {e: build_tilt(e, 1.5, c) for e in (False, True)}
        record(f"cash_tilt_p1.5_c{c}", "tilt", tgmap)
    for power in (1.25, 1.75, 2.0):
        tgmap = {e: build_tilt(e, power, 0.3) for e in (False, True)}
        record(f"cash_tilt_p{power}_c0.3", "tilt", tgmap)

    # ---- ML overlays ----
    preds, probs = {}, {}
    for e in (False, True):
        preds[e], probs[e], _ = ml_walkforward(contexts[e], list(tgs[e].index), min_train=24, alpha=10.0)
        print("ML done", "early" if e else "current", "n_pred", len(preds[e]))
    for base_name, base_map in (("g4", base), ("cash", cash)):
        for c in (0.2, 0.4, 0.6):
            tgmap = {e: overlay_ml_tilt(base_map[e], preps[e], preds[e], c=c) for e in (False, True)}
            record(f"{base_name}_ml_tilt_c{c}", "ml", tgmap)
    for th in (0.5, 0.55, 0.6):
        for base_name, base_map in (("g4", base), ("cash", cash)):
            tgmap = {}
            for e in (False, True):
                dates = [d for d in base_map[e].index if probs[e].get(d, 0.5) > th]
                tgmap[e] = defense_targets(base_map[e], dates)
            record(f"{base_name}_ml_bear_p{th}", "ml", tgmap)
    # ridge mean prediction bear rule
    for plain in (True,):
        for base_name, base_map in (("g4", base), ("cash", cash)):
            tgmap = {}
            for e in (False, True):
                dates = [d for d in base_map[e].index
                         if d in preds[e] and preds[e][d].mean() < 0]
                tgmap[e] = defense_targets(base_map[e], dates)
            record(f"{base_name}_ml_ridge_bear", "ml", tgmap)

    table = pd.DataFrame(rows).sort_values("sum_v2", ascending=False)
    table.to_csv(OUT / "_frontier4_results.csv", index=False)
    print("\nTOP 25:")
    cols = ["name", "cat", "cur_v2", "cur_v3", "cur_cagr", "cur_mdd", "cur_turnover",
            "early_v2", "early_v3", "early_cagr", "early_mdd", "early_turnover", "sum_v2", "sum_v3"]
    print(table.head(25)[cols].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
