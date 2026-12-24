"""Daily downside dependence and next-session spillovers, using existing ETF data."""

from dataclasses import replace
from itertools import permutations

import numpy as np
import pandas as pd
from compare_fusion_overlays import sample
from compare_recovery import candidates
from validate_research import window

from ivw.backtest import run_backtest
from ivw.strategy import cap_row


def diagnostics(daily, cfg):
    # Use only earlier closes for each day's threshold. Exclude the last unobserved lead.
    limit = daily.rolling(120).quantile(.1).shift()
    assert limit.loc[cfg.start:cfg.end].notna().all().all()
    hits = (daily <= limit).loc[cfg.start:cfg.end]
    print("sessions, days with >=2 hits:", len(hits), (hits.sum(axis=1) >= 2).sum())
    print("source target hits same% next% unconditional_next%")
    for src, dst in permutations(hits, 2):
        mask = hits[src].iloc[:-1].to_numpy()
        other = hits[dst].to_numpy()
        print(src, dst, mask.sum(), *(round(100 * x, 2) for x in (
            other[:-1][mask].mean(), other[1:][mask].mean(), other[1:].mean())))
    data = daily.loc[cfg.start:cfg.end]
    print("Pearson / negative-part correlation")
    print(pd.concat([data.corr(), data.clip(upper=0).corr()], axis=1).round(3))


def variants(base, ret):
    reference = next(w for name, w, _ in candidates(base, ret) if name == "multi-cap")
    yield "multi-cap", reference
    bond, *risky = base.columns[:-1]
    daily = ret[risky]
    for n in (60, 120):
        scores = {}
        joint = {}
        for day in base.index:
            hist = daily.loc[:day].tail(n)
            assert len(hist) == n and np.isfinite(hist).all().all()
            downside = hist.clip(upper=0).corr()
            extra = (downside - hist.corr()).sum(skipna=False).to_numpy()
            scores.setdefault("extra", {})[day] = extra
            scores.setdefault("positive", {})[day] = np.maximum(extra, 0)
            for q in (.1, .2):
                hits = (hist <= hist.quantile(q)).to_numpy(dtype=float)
                # Rows: source shock. Columns: exposed asset. Never use the next
                # day's return after the signal, or an asset's own autocorrelation.
                for lag in (0, 1):
                    src = hits[:-1] if lag else hits
                    dst = hits[lag:]
                    excess = src.T @ dst / src.sum(axis=0)[:, None] - dst.mean(axis=0)
                    np.fill_diagonal(excess, 0)
                    key = f"{'lag' if lag else 'joint'}{int(q * 100)}"
                    scores.setdefault(key, {})[day] = excess.sum(axis=0)
                if q == .1:
                    joint[day] = int((hits[-20:].sum(axis=1) >= 2).sum())
            scores.setdefault("down", {})[day] = downside.to_numpy().sum(axis=0) - 1
        for key, rows in scores.items():
            weights = reference.copy()
            for day, score in rows.items():
                raw = reference.loc[day, risky]
                weights.loc[day, risky] = raw.sum() * cap_row(raw * np.exp(-score), .45 / raw.sum())
            yield f"{key}-{n}", weights
            if key in ("extra", "lag10", "joint10"):
                for count in ((1, 2, 3) if key == "extra" and n == 120 else (2,)):
                    conditional = reference.copy()
                    active = pd.Series(joint) >= count
                    conditional.loc[active] = weights.loc[active]
                    yield f"active{count}-{key}-{n}", conditional
        for count in (2, 3):
            hot = pd.Series(joint) >= count
            weights = reference.copy()
            weights.loc[hot, bond] = .45
            weights[risky] = reference[risky].mul((.9 - weights[bond]) / (.9 - reference[bond]), axis=0)
            yield f"brake{count}-{n}", weights


def study(early):
    cfg, close, op, actions, fp, base, ret = sample(early)
    print("early" if early else "current", fp)
    diagnostics(ret[base.columns[1:4]], cfg)
    rows = {}
    for name, targets in variants(base, ret):
        assert np.isfinite(targets).all().all() and np.allclose(targets.CASH, .1)
        assert np.allclose(targets.sum(axis=1), 1) and targets.min().min() >= 0
        assert targets.max().max() <= .45 + 1e-10
        signals = targets.to_dict("index")
        result = run_backtest(cfg, close, op, actions, fp, research_targets=signals.__getitem__)
        card = result.metrics["scorecard_v4"]
        scores = np.array([window(result, cfg, day) for day in result.equity.index[755:][::-63]])
        if name == "multi-cap":
            reference, baseline = scores, targets
        daily = result.equity / result.equity.shift(fill_value=cfg.initial_cash) - 1
        row = rows[name] = {"v2": card["total"], "wins": sum(scores > reference),
                            "changed": ((targets - baseline).abs().max(axis=1) > 1e-9).sum()}
        for key in ("cagr", "max_drawdown", "annual_turnover"):
            row[key] = 100 * card["values"][key]
        for p in (1, 5):
            row[f"ES{p}"] = 100 * daily.nsmallest(int(np.ceil(len(daily) * p / 100))).mean()
        if name in ("multi-cap", "brake2-60", "brake2-120") or name.startswith("active"):
            stress = replace(cfg, initial_cash=100_000, slippage_bps=10)
            for key, config, delay in (("stress", stress, 0), ("delay", cfg, 1)):
                test = run_backtest(config, close, op, actions, fp,
                                    research_targets=signals.__getitem__, execution_delay=delay)
                row[key] = test.metrics["scorecard_v4"]["total"]
    return pd.DataFrame(rows).T


if __name__ == "__main__":
    early, current = (study(flag) for flag in (True, False))
    print(early.round(3).to_string())
    print(current.round(3).to_string())
    print((early.v2 + current.v2).sort_values(ascending=False))
