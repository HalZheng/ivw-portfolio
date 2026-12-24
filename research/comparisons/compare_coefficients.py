"""Per-asset volatility coefficients: static tilts, dynamic rules and out-of-sample checks.

Run from the repository root after ``pip install -e .``:

    python research/comparisons/compare_coefficients.py              # quick tables (~3 min)
    python research/comparisons/compare_coefficients.py --full-grid  # also full static grid (~10 min)

All experiments reuse the checked cache in ``out/research/``.  Nothing here is a
production preset: the point is to separate in-sample fitting from repeatable edges.
"""

from __future__ import annotations

import argparse
import itertools
import math
import os
from dataclasses import replace
from multiprocessing import Pool

import numpy as np
import pandas as pd

from compare_defense import BASE, FOLDER, market_sample
from ivw.backtest import compute_metrics, run_backtest
from ivw.errors import InvVolError
from ivw.strategy import cap_row, weights_from_vol

EARLY_BASE = ("511010", "510880", "518880", "513100")
KS = [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.15, 1.3, 1.5, 2.0]
GRIDS = {
    "c0-270": {
        "bond": [1.0, 1.25, 1.5, 2.0],
        "div": [0.6, 0.75, 0.9, 1.0, 1.15, 1.3, 1.5, 1.75],
        "gold": [0.6, 0.75, 0.9, 1.0, 1.15, 1.3, 1.5],
        "nasdaq": [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.15, 1.3],
    },
    "adaptive-4": {
        "bond": [0.8, 1.0, 1.25, 1.5],
        "div": [0.6, 0.75, 0.9, 1.0, 1.15, 1.3, 1.5],
        "gold": [0.6, 0.75, 0.9, 1.0, 1.15, 1.3],
        "nasdaq": [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.15, 1.3],
    },
}
CANDIDATES = {
    "c0-270": {
        "baseline": (1.0, 1.0, 1.0, 1.0),
        "robust_C1": (1.0, 1.3, 1.0, 0.7),
        "insample_best": (2.0, 0.6, 0.6, 0.6),
    },
    "adaptive-4": {
        "baseline": (1.0, 1.0, 1.0, 1.0),
        "robust_A1": (1.25, 1.5, 0.75, 0.8),
        "insample_best": (0.8, 1.0, 0.9, 1.3),
    },
}


def load(early: bool) -> dict:
    base = EARLY_BASE if early else BASE
    cfg, close, op, actions, total, ret, vol, days, fingerprint = market_sample(list(base), early)
    return dict(early=early, base=base, cfg=cfg, close=close, op=op, actions=actions,
                total=total, ret=ret, vol=vol, days=list(days), fp=fingerprint)


def cfg_for(ctx: dict, capital: float = 1_000_000, slippage: float = 0.0):
    return replace(ctx["cfg"], initial_cash=capital, slippage_bps=slippage)


def run(ctx: dict, signals: dict, capital: float = 1_000_000, slippage: float = 0.0):
    cols = list(ctx["base"])
    events = ctx["actions"][ctx["actions"].symbol.isin(cols)]
    return run_backtest(cfg_for(ctx, capital, slippage), ctx["close"], ctx["op"],
                        events, ctx["fp"], research_targets=signals.__getitem__)


def summarize(result) -> dict:
    card = result.metrics["scorecard_v4"]
    return dict(v2=card["total"], cagr=result.metrics["cagr"], mdd=result.metrics["max_drawdown"],
                sharpe=result.metrics["sharpe"], turnover=result.metrics["annual_turnover"],
                worst_year=card["values"]["worst_year"],
                underwater=card["values"]["longest_underwater"])


def allocation(vol: pd.Series, bond: str, fraction: float, cash: float) -> dict:
    other = cap_row(1 / vol.drop(bond), .5 / (1 - fraction))
    invested = 1 - cash
    return {bond: invested * fraction, **(other * (invested * (1 - fraction))).to_dict(), "CASH": cash}


def inverse_signals(ctx: dict, k_fn) -> dict:
    cols = list(ctx["base"])
    signals = {}
    for day in ctx["days"]:
        vol = ctx["vol"].loc[day, cols].astype(float)
        if vol.isna().any() or (vol * math.sqrt(252) < .005).any():
            raise ValueError(f"Invalid volatility on {day}")
        k = k_fn(day, cols, ctx).reindex(cols).fillna(1.0).clip(lower=.05)
        signals[day] = weights_from_vol(vol * k, .5, .1)
    return signals


def adaptive_signals(ctx: dict, k=None) -> dict:
    """Chronological replay of adaptive-4 (verified against portfolio_targets).

    k may be a static Series or a callable(day, cols, ctx).  Scaling returns by k
    scales covariance by diag(k) C diag(k), exactly like strategy.py's estimator.
    """
    if "_win" not in ctx:
        cols = list(ctx["base"])
        ret = ctx["ret"][cols]
        ctx["_win"] = {d: (ret.loc[:d].tail(60).std(), ret.loc[:d].tail(60).cov().to_numpy() * 252)
                       for d in ctx["days"]}
    cols = list(ctx["base"])
    bond = cols[0]
    signals, prev = {}, .3
    for day in ctx["days"]:
        base_vol, base_cov = ctx["_win"][day]
        kk = k if isinstance(k, pd.Series) or k is None else k(day, cols, ctx)
        if kk is None:
            kk = pd.Series(1.0, index=cols)
        arr = kk.reindex(cols).fillna(1.0).astype(float).clip(lower=.05).to_numpy()
        vol = pd.Series(base_vol.to_numpy() * arr, index=cols)
        cov = base_cov * np.outer(arr, arr)
        raw = .5
        for pct in range(10, 51, 5):
            vec = pd.Series(allocation(vol, bond, pct / 100, .1)).loc[cols].to_numpy()
            if vec @ cov @ vec <= .06 ** 2:
                raw = pct / 100
                break
        limit = round(max(prev - .10, min(raw, prev + .10)), 12)
        prev = limit
        weights = weights_from_vol(vol, .5, .1)
        if weights[bond] > limit * .9:
            weights = allocation(vol, bond, limit, .1)
        signals[day] = weights
    return signals


def signals_for(ctx: dict, strategy: str, k=None, rule: str | None = None) -> dict:
    if rule is not None:
        kf = make_rule(rule[0], rule[1], ctx)
        if strategy == "adaptive-4":  # normalise so effective target vol stays comparable
            kf = (lambda f: lambda d, c, cx: normalise(f(d, c, cx)))(kf)
        k = kf
    if strategy == "c0-270":
        return inverse_signals(ctx, lambda d, c, cx: k if isinstance(k, pd.Series) else
                               (k(d, c, cx) if callable(k) else pd.Series(1.0, index=c)))
    return adaptive_signals(ctx, k)


def normalise(k: pd.Series) -> pd.Series:
    k = k.clip(lower=.05).astype(float)
    return k / float(np.exp(np.log(k).mean()))


def prepare_dynamic(ctx: dict) -> dict:
    if "dyn" in ctx:
        return ctx["dyn"]
    cols = list(ctx["base"])
    ret, total = ctx["ret"][cols], ctx["total"][cols]
    v60 = ctx["vol"][cols]
    dyn = {
        "vol60": v60,
        "vol250": ret.rolling(250, min_periods=120).std(),
        "down": np.sqrt((ret.clip(upper=0) ** 2).rolling(60, min_periods=40).mean()),
        "ma200": total.rolling(200, min_periods=120).mean(),
        "ma120": total.rolling(120, min_periods=60).mean(),
        "mom120": total.pct_change(120),
        "mom250": total.pct_change(250),
        "vov": v60.rolling(250, min_periods=120).std() / v60.rolling(250, min_periods=120).mean(),
        "avgcorr": {d: pd.Series((ret.loc[:d].tail(60).corr().sum(axis=1) - 1) / 3, index=cols)
                    for d in ctx["days"]},
    }
    ctx["dyn"] = dyn
    return dyn


def make_rule(name: str, param, ctx: dict):
    dyn = prepare_dynamic(ctx)
    cols = list(ctx["base"])

    def kf(day, c, cx):
        if name == "volratio":
            v60, vl = dyn["vol60"].loc[day, cols], dyn["vol250"].loc[day, cols].fillna(dyn["vol60"].loc[day, cols])
            return (v60 / vl) ** param
        if name == "downside":
            return (dyn["down"].loc[day, cols] / dyn["vol60"].loc[day, cols]) ** param
        if name == "trend_ma":
            c_, win = param
            score = ((ctx["total"].loc[day, cols] / dyn[win].loc[day, cols] - 1) / .08).clip(-1, 1)
            return 1 - c_ * score
        if name == "momentum":
            c_, win = param
            return 1 - c_ * (dyn[win].loc[day, cols] / .25).clip(-1, 1)
        if name == "corr":
            avg = dyn["avgcorr"][day]
            return 1 + param * (avg - avg.mean())
        if name == "vov":
            vv = dyn["vov"].loc[day, cols]
            return 1 + param * (vv - vv.mean())
        raise ValueError(name)
    return kf


RULES = [
    ("volratio", -1.0), ("volratio", -0.5), ("volratio", 0.25), ("volratio", 0.5), ("volratio", 1.0),
    ("trend_ma", (0.2, "ma200")), ("trend_ma", (0.2, "ma120")), ("trend_ma", (0.4, "ma200")),
    ("momentum", (0.2, "mom250")), ("momentum", (0.2, "mom120")),
    ("downside", -2.0), ("downside", -1.0), ("downside", -0.5), ("downside", 0.5), ("downside", 1.0),
    ("corr", 1.0), ("corr", 2.0), ("vov", 0.5), ("vov", 1.0),
]

_CTX = {}


def _ctx(early: bool) -> dict:
    if early not in _CTX:
        _CTX[early] = load(early)
    return _CTX[early]


def _grid_worker(task):
    early, strategy, combo = task
    ctx = _ctx(early)
    cols = list(ctx["base"])
    k = pd.Series(combo, index=cols, dtype=float)
    row = dict(period="early" if early else "current", strategy=strategy,
               bond=combo[0], div=combo[1], gold=combo[2], nasdaq=combo[3])
    try:
        res = run(ctx, signals_for(ctx, strategy, k))
        return {**row, "status": "OK", **summarize(res)}
    except InvVolError as exc:
        return {**row, "status": exc.code}


def simple_table():
    """The literal idea: multiply one asset's volatility by a fixed number."""
    rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        for k in [1.0, 1.1, 1.2, 1.3, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0]:
            ks = pd.Series(1.0, index=cols)
            ks[cols[0]] = k
            signals = signals_for(ctx, "c0-270", ks)
            weight = float(pd.DataFrame(signals).T[cols[0]].mean())
            rows.append(dict(period=tag, strategy="c0-270", test="bond_k", asset=cols[0], k=k,
                             asset_weight=weight, **summarize(run(ctx, signals))))
        for sym in cols:
            ks = pd.Series(1.0, index=cols)
            ks[sym] = 1.2
            signals = signals_for(ctx, "c0-270", ks)
            weight = float(pd.DataFrame(signals).T[cols[0]].mean())
            rows.append(dict(period=tag, strategy="c0-270", test="one_asset_1.2", asset=sym, k=1.2,
                             asset_weight=weight, **summarize(run(ctx, signals))))
        for k in [1.0, 1.2, 1.5, 2.0]:
            ks = pd.Series(1.0, index=cols)
            ks[cols[0]] = k
            signals = signals_for(ctx, "adaptive-4", ks)
            weight = float(pd.DataFrame(signals).T[cols[0]].mean())
            rows.append(dict(period=tag, strategy="adaptive-4", test="bond_k", asset=cols[0], k=k,
                             asset_weight=weight, **summarize(run(ctx, signals))))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "coef_simple_k.csv", index=False)
    print("simple fixed multiplier table written:", FOLDER / "coef_simple_k.csv")


def recent_table():
    """Dynamic coefficient from recent risk-adjusted return (contrarian direction)."""
    def reversal_k(day, ctx, cols, n, c):
        total = ctx["total"][cols]
        ret = total.loc[:day].pct_change(n).iloc[-1]
        vol = ctx["vol"].loc[day, cols]
        z = ret / (vol * math.sqrt(n))
        return 1 + c * np.tanh(z)

    rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        for strategy in ("c0-270", "adaptive-4"):
            rows.append(dict(period=tag, strategy=strategy, n=0, c=0.0, scenario="standard",
                             status="OK", **summarize(run(ctx, signals_for(ctx, strategy)))))
            for n in (20, 60, 120, 250):
                for c in (0.1, 0.15, 0.2, 0.25, 0.3, 0.4):
                    def kf(day, cc, cx, n=n, c=c):
                        k = reversal_k(day, ctx, cols, n, c)
                        return normalise(k) if strategy == "adaptive-4" else k
                    try:
                        signals = signals_for(ctx, strategy, kf)
                        rows.append(dict(period=tag, strategy=strategy, n=n, c=c, scenario="standard",
                                         status="OK", **summarize(run(ctx, signals))))
                    except InvVolError as exc:
                        rows.append(dict(period=tag, strategy=strategy, n=n, c=c, scenario="standard",
                                         status=exc.code))
    grid = pd.DataFrame(rows)
    grid.to_csv(FOLDER / "coef_reversal_grid.csv", index=False)
    selected = grid[grid.c == 0.2]
    print("\nRecent-performance reversal coefficient k = 1 + 0.2 * tanh(N-day return / (vol * sqrt(N))):")
    print(selected.pivot_table(index=["strategy", "n"], columns="period", values="v2").round(2).to_string())

    scenario_rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        tag = "early" if early else "current"
        for strategy in ("c0-270", "adaptive-4"):
            for scenario, capital, slip in [("standard", 1_000_000, 0.0), ("stress", 100_000, 10.0),
                                            ("small", 50_000, 0.0)]:
                for n in (0, 60, 120, 250):
                    if n == 0:
                        signals = signals_for(ctx, strategy)
                    else:
                        def kf(day, cc, cx, n=n):
                            k = reversal_k(day, ctx, cols, n, 0.2)
                            return normalise(k) if strategy == "adaptive-4" else k
                        signals = signals_for(ctx, strategy, kf)
                    try:
                        scenario_rows.append(dict(period=tag, strategy=strategy, n=n, scenario=scenario,
                                                  status="OK", **summarize(run(ctx, signals, capital, slip))))
                    except InvVolError as exc:
                        scenario_rows.append(dict(period=tag, strategy=strategy, n=n, scenario=scenario,
                                                  status=exc.code))
    pd.DataFrame(scenario_rows).to_csv(FOLDER / "coef_reversal_scenarios.csv", index=False)


def single_asset_table():
    rows = []
    for early in (False, True):
        ctx = load(early)
        cols = list(ctx["base"])
        for strategy in ("c0-270", "adaptive-4"):
            for sym in cols:
                for value in KS:
                    def kf(day, c, cx, sym=sym, value=value):
                        s = pd.Series(1.0, index=c)
                        s[sym] = value
                        return s
                    try:
                        res = run(ctx, signals_for(ctx, strategy, kf))
                        rows.append(dict(period="early" if early else "current", strategy=strategy,
                                         asset=sym, k=value, status="OK", **summarize(res)))
                    except InvVolError as exc:
                        rows.append(dict(period="early" if early else "current", strategy=strategy,
                                         asset=sym, k=value, status=exc.code))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "coef_single_tilt.csv", index=False)
    print("single-asset sensitivity written:", FOLDER / "coef_single_tilt.csv")


def dynamic_table():
    rows = []
    for early in (False, True):
        ctx = load(early)
        tag = "early" if early else "current"
        for strategy in ("c0-270", "adaptive-4"):
            rows.append(dict(period=tag, strategy=strategy, rule="identity", param="None",
                             status="OK", **summarize(run(ctx, signals_for(ctx, strategy)))))
            for name, param in RULES:
                try:
                    res = run(ctx, signals_for(ctx, strategy, rule=(name, param)))
                    rows.append(dict(period=tag, strategy=strategy, rule=name, param=str(param),
                                     status="OK", **summarize(res)))
                except InvVolError as exc:
                    rows.append(dict(period=tag, strategy=strategy, rule=name, param=str(param),
                                     status=exc.code))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "coef_dynamic.csv", index=False)
    print("\nDynamic rules (v2; adaptive-4 coefficients normalised to geometric mean 1):")
    print(table.pivot_table(index=["strategy", "rule", "param"], columns="period",
                            values="v2").round(2).to_string())


def candidate_scenarios():
    rows = []
    for early in (False, True):
        ctx = load(early)
        tag = "early" if early else "current"
        for strategy in ("c0-270", "adaptive-4"):
            cands = dict(CANDIDATES[strategy])
            cands["downside_-1"] = None
            cands["downside_-2"] = None
            for name, k in cands.items():
                rule = None if k is not None else ("downside", -1.0 if name.endswith("1") else -2.0)
                try:
                    signals = signals_for(ctx, strategy, None if k is None else pd.Series(k, index=ctx["base"]), rule)
                except InvVolError as exc:
                    rows.append(dict(period=tag, strategy=strategy, candidate=name, status=exc.code))
                    continue
                for scenario, capital, slip in [("standard", 1_000_000, 0.0), ("stress", 100_000, 10.0),
                                                ("small", 50_000, 0.0)]:
                    try:
                        rows.append(dict(period=tag, strategy=strategy, candidate=name, scenario=scenario,
                                         status="OK", **summarize(run(ctx, signals, capital, slip))))
                    except InvVolError as exc:
                        rows.append(dict(period=tag, strategy=strategy, candidate=name, scenario=scenario,
                                         status=exc.code))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "coef_candidates.csv", index=False)
    print("\nCandidates by scenario (v2):")
    print(table[table.status == "OK"].pivot_table(index=["strategy", "candidate"], columns=["scenario", "period"],
                                                   values="v2").round(2).to_string())


def window_score(result, cfg, stop):
    curve = result.equity.loc[:stop]
    if len(curve) < 756 or curve.index[-1] != stop:
        return None
    anchor = curve.iloc[-757] if len(curve) > 756 else cfg.initial_cash
    curve = curve.tail(756)
    fills = result.trades[pd.to_datetime(result.trades.date).between(curve.index[0], stop)]
    weights = result.weights.loc[str(curve.index[0].date()):str(stop.date())]
    return compute_metrics(curve, weights, fills, replace(cfg, initial_cash=anchor))["scorecard_v4"]["total"]


def walkforward():
    rows = []
    for strategy in ("c0-270", "adaptive-4"):
        for early in (False, True):
            ctx = load(early)
            tag = "early" if early else "current"
            cols = list(ctx["base"])
            cands = {"baseline": signals_for(ctx, strategy)}
            statics = {"robust_tilt": (1.0, 1.3, 1.0, 0.7),
                       "insample_best": CANDIDATES[strategy]["insample_best"],
                       "riskier_tilt": (1.25, 1.5, 0.75, 0.8) if strategy == "adaptive-4"
                       else (1.0, 1.5, 1.15, 0.8)}
            for name, values in statics.items():
                cands[name] = signals_for(ctx, strategy, pd.Series(values, index=cols))
            for name, param in [("downside_-1", ("downside", -1.0)), ("downside_-2", ("downside", -2.0)),
                                ("volratio_-0.5", ("volratio", -0.5)), ("corr_1", ("corr", 1.0)),
                                ("vov_1", ("vov", 1.0))]:
                cands[name] = signals_for(ctx, strategy, rule=param)
            full = {name: run(ctx, sig) for name, sig in cands.items()}
            days = [d for d in ctx["days"] if window_score(full["baseline"], cfg_for(ctx), d) is not None]
            reviews = days[::3]
            if not reviews:
                continue
            picks = {d: max((window_score(res, cfg_for(ctx), d), name) for name, res in full.items())[1]
                     for d in reviews}
            first = reviews[0]
            combined = {d: cands[picks[max(r for r in reviews if r <= d)]][d] for d in ctx["days"] if d >= first}
            test_cfg = replace(cfg_for(ctx), start=first, end=ctx["cfg"].end, end_latest=False)
            events = ctx["actions"][ctx["actions"].symbol.isin(cols)]
            selector = run_backtest(test_cfg, ctx["close"], ctx["op"], events, ctx["fp"],
                                    research_targets=combined.__getitem__)
            row = dict(strategy=strategy, period=tag, start=str(first.date()), candidate="selector",
                       picks=",".join(f"{d.date()}:{picks[d]}" for d in reviews), status="OK")
            row.update({k: v for k, v in summarize(selector).items() if k in ("cagr", "mdd", "sharpe", "turnover")})
            rows.append(row)
            for name, sig in cands.items():
                try:
                    res = run_backtest(test_cfg, ctx["close"], ctx["op"], events, ctx["fp"],
                                       research_targets=sig.__getitem__)
                    row = dict(strategy=strategy, period=tag, start=str(first.date()), candidate=name, status="OK")
                    row.update({k: v for k, v in summarize(res).items() if k in ("cagr", "mdd", "sharpe", "turnover")})
                    rows.append(row)
                except InvVolError as exc:
                    rows.append(dict(strategy=strategy, period=tag, start=str(first.date()), candidate=name,
                                     status=exc.code))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "coef_walkforward.csv", index=False)
    print("\nWalk-forward selection (same start; CAGR / max drawdown / Sharpe):")
    print(table[table.status == "OK"].round(4).to_string(index=False))


def full_grid():
    for strategy in ("c0-270", "adaptive-4"):
        grid = GRIDS[strategy]
        combos = list(itertools.product(grid["bond"], grid["div"], grid["gold"], grid["nasdaq"]))
        for early in (False, True):
            tag = "early" if early else "current"
            with Pool(min(8, os.cpu_count() or 1)) as pool:
                rows = pool.map(_grid_worker, [(early, strategy, c) for c in combos], chunksize=16)
            table = pd.DataFrame(rows)
            table.to_csv(FOLDER / f"coef_grid_{strategy}_{tag}.csv", index=False)
            print(f"grid {strategy} {tag}: {len(table)} combos, status={table.status.value_counts().to_dict()}")
    for strategy in ("c0-270", "adaptive-4"):
        cur = pd.read_csv(FOLDER / f"coef_grid_{strategy}_current.csv")
        ear = pd.read_csv(FOLDER / f"coef_grid_{strategy}_early.csv")
        merged = cur.merge(ear, on=["bond", "div", "gold", "nasdaq"], suffixes=("_cur", "_ear"))
        print(f"{strategy}: cross-period v2 correlation = {merged[['v2_cur', 'v2_ear']].corr().iloc[0, 1]:.3f}")
        print(merged.sort_values("v2_cur", ascending=False).head(5)[
            ["bond", "div", "gold", "nasdaq", "v2_cur", "v2_ear"]].round(3).to_string(index=False))


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    parser = argparse.ArgumentParser()
    parser.add_argument("--full-grid", action="store_true", help="run the full static coefficient grids")
    args = parser.parse_args()
    simple_table()
    recent_table()
    single_asset_table()
    dynamic_table()
    candidate_scenarios()
    walkforward()
    if args.full_grid:
        full_grid()
