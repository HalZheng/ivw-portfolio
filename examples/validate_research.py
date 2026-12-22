"""Historical walk-forward comparisons, not live presets. See docs/VALIDATION.md."""

from dataclasses import replace

import pandas as pd
from compare_defense import BASE, FOLDER, market_sample, monthly_limits, premium, risk_weights

from ivw.backtest import compute_metrics, run_backtest
from ivw.errors import InvVolError
from ivw.strategy import weights_from_vol

CORE = ["classic", "cap25", "no_bond", "vol6", "step6", "blend"]
MEAL = ["meal50", "meal25", "meal6", "meal_step"]


def window(result, cfg, stop):
    """Exactly 756 sessions including stop; no rows after the decision close."""
    curve = result.equity.loc[:stop]
    if len(curve) < 756 or curve.index[-1] != stop:
        raise ValueError("Not enough history for selection")
    anchor = curve.iloc[-757] if len(curve) > 756 else cfg.initial_cash
    curve = curve.tail(756)
    trades = result.trades
    fills = trades[pd.to_datetime(trades.date).between(curve.index[0], stop)]
    weights = result.weights.loc[str(curve.index[0].date()):str(stop.date())]
    metrics = compute_metrics(curve, weights, fills, replace(cfg, initial_cash=anchor))
    return metrics["scorecard_v4"]["total"]


def signals_for(base, days, vol, limits, meal_limits, name):
    signals = {}
    for day in days:
        symbols = list(base)
        if name.startswith("meal"):
            symbols.append("159985")
        elif name == "energy":
            symbols.append("159981")
        v = vol.loc[day, symbols]
        if v.isna().any() or (v * 252**.5 < .005).any():
            raise ValueError(f"Insufficient volatility: {day}")
        weights = weights_from_vol(v, .5, .1)
        if name in ("cap25", "meal25", "no_bond"):
            weights = risk_weights(v, 0 if name == "no_bond" else .25)
        elif name in ("vol5", "vol6", "vol7", "step6", "blend", "meal5", "meal6", "meal7", "meal_step"):
            if name.startswith("meal"):
                cap = meal_limits.loc[day, "step6" if name == "meal_step" else "vol" + name[-1]]
            else:
                cap = limits.loc[day, name]
            weights = risk_weights(v, min(cap, weights[base[0]] / .9))
        assert abs(sum(weights.values()) - 1) < 1e-9 and min(weights.values()) >= 0
        signals[day] = weights
    return signals


def validation(early):
    base = ("511010", "510880", "518880", "513100") if early else BASE
    symbols = list(base) + ([] if early else ["159985", "159981"])
    cfg, close, op, actions, total, ret, vol, days, fingerprint = market_sample(symbols, early)
    limits = monthly_limits(total, ret, days, base)
    meal = None if early else monthly_limits(total, ret, days, (*base, "159985"))
    ratio = premium("513100", close["513100"].where(op["513100"].notna()))
    tag = "early" if early else "current"
    candidates = CORE + ([] if early else MEAL)
    # Neighbouring budgets are sensitivity checks, not candidates for annual selection.
    modes = candidates + ["block3", "block5", "vol5", "vol7"] + ([] if early else ["energy", "meal5", "meal7"])
    signals = {m: signals_for(base, days, vol, limits, meal, m) for m in modes}
    blocked = {}
    for lag in (3, 5):
        known = ratio.shift(lag).reindex(days)
        blocked[f"block{lag}"] = {d: {"513100"} for d in days[known > .03]}

    def run(config, targets, blocks=None):
        basket = tuple(s for s in symbols if s in next(iter(targets.values())))
        return run_backtest(replace(config, universe=basket), close, op,
                            actions[actions.symbol.isin(basket)], fingerprint,
                            research_targets=targets.__getitem__, research_buy_blocks=blocks)

    scenarios = {
        "standard": cfg,
        "stress": replace(cfg, initial_cash=100000, slippage_bps=10),
        "small": replace(cfg, initial_cash=50000),
        "amount_proxy": replace(cfg, initial_cash=50000, execution=replace(cfg.execution, lot=1),
                                fees=replace(cfg.fees, bps=15, minimum=0)),
    }
    full, rows = {}, []
    for name in modes:
        for scenario, config in scenarios.items():
            row = dict(mode=name, scenario=scenario, fingerprint=fingerprint)
            try:
                result = run(config, signals[name], blocked.get(name))
            except InvVolError as exc:
                if exc.code != "CASH_FLOOR_BREACH" or scenario == "standard":
                    raise
                rows.append(dict(**row, status=exc.code))
                continue
            if scenario == "standard":
                full[name] = result
                curve = result.equity
                rolling = [window(result, cfg, date) for date in curve.index[::-63] if date >= curve.index[755]]
                returns = curve.pct_change()
                returns.iloc[0] = curve.iloc[0] / cfg.initial_cash - 1
                annual = (1 + returns).groupby(returns.index.year).prod() - 1
                remaining = returns[returns.index.year != annual.idxmax()]
                row.update(rolling_min=min(rolling), rolling_max=max(rolling), best_year=annual.idxmax(),
                           without_best=(1 + remaining).prod() ** (252 / len(remaining)) - 1)
            card = result.metrics["scorecard_v4"]
            rows.append(dict(**row, status="OK", v1=result.metrics["scorecard"]["total"],
                             v2=card["total"], **card["values"]))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / f"validation_{tag}.csv", index=False)
    print(tag, table.pivot(index="mode", columns="scenario", values="v2").to_string())

    # Review at February closes. Hold the selected rule for 12 monthly decisions.
    reviews = [d for d in days if d.month == 2 and d.year >= cfg.start.year + 3]
    selections, history = {}, []
    for day in reviews:
        scores = {m: window(full[m], cfg, day) for m in candidates}
        selections[day] = max(scores, key=scores.get)
        history.append(dict(date=day, selected=selections[day], **scores))
    pd.DataFrame(history).to_csv(FOLDER / f"selection_{tag}.csv", index=False)
    start = close.index[close.index > reviews[0]][0]
    test = replace(cfg, start=start)
    universe = list(base) + ([] if early else ["159985"])
    chosen = {}
    for date in days[days >= reviews[0]]:
        name = selections[max(d for d in reviews if d <= date)]
        # Include zero targets to sell dropped assets, preserving cash and fees on switches.
        chosen[date] = {**dict.fromkeys(universe, 0.), **signals[name][date]}
    comparisons = []
    # Refit a constant bond fraction annually from 36 prior monthly targets.
    # No full-sample mean and no reliance on the next year's realized exposure.
    controls = {}
    for name in (["step6"] if early else ["step6", "meal_step"]):
        original = signals[name]
        cols = [s for s in original[days[0]] if s != "CASH"]
        constant = {}
        for day in days[days >= reviews[0]]:
            if day in reviews:
                history = days[days < day][-36:]
                assert len(history) == 36
                bond = sum(original[d][base[0]] for d in history) / (36 * .9)
            constant[day] = risk_weights(vol.loc[day, cols], bond)
        controls["past_" + name] = constant
    for name, targets in {"selector": chosen, **signals, **controls}.items():
        result = run(test, targets, blocked.get(name))
        curve = result.equity
        row = dict(mode=name, cagr=result.metrics["cagr"], drawdown=result.metrics["max_drawdown"],
                   turnover=result.metrics["annual_turnover"], bond=result.weights[base[0]].mean())
        for i, day in enumerate(reviews):
            end = reviews[i+1] if i+1 < len(reviews) else cfg.end
            initial = curve.at[day] if i else test.initial_cash
            row[str(day.date())] = curve.at[end] / initial - 1
        comparisons.append(row)
    comparison = pd.DataFrame(comparisons)
    comparison.to_csv(FOLDER / f"walk_{tag}.csv", index=False)
    print(selections, comparison.round(4).to_string(index=False))
    return table


def evidence(current, early):
    """Coverage and stability checklist; absent prospective evidence stays at zero."""
    rows = []
    for name, group in current.groupby("mode"):
        base = group.set_index("scenario").loc["standard"]
        stress = group[group.scenario.isin(["stress", "small"])]
        proxy = early[(early["mode"] == name) & (early.scenario == "standard")]
        # 20 per dimension. Proxy coverage is only half-credit.
        span = 10 if len(proxy) else 0
        rolling = 20 * max(0, 1 - (base.rolling_max - base.rolling_min) / 30)
        loss = max(0, base.v2 - stress.v2.min())
        cost = 20 * max(0, 1 - loss / 10) if (stress.status == "OK").all() else 0
        concentration = 20 * max(0, 1 - max(0, base.cagr - base.without_best) / .05)
        rows.append(dict(mode=name, history=span, rolling=rolling, costs=cost,
                         year_dependency=concentration, prospective=0,
                         total=span + rolling + cost + concentration))
    return pd.DataFrame(rows).round(2)


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    early = validation(True)
    current = validation(False)
    report = evidence(current, early)
    report.to_csv(FOLDER / "evidence.csv", index=False)
    print(report.to_string(index=False))
