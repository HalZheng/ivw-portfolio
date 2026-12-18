"""Bond limits, rolling scores, extra assets and delayed QDII premium proxies."""

import json
import re
import urllib.request
from dataclasses import replace

import numpy as np
import pandas as pd
from compare_universes import BASE, FOLDER, load_prices, records

from ivw.backtest import compute_metrics, load_backtest_config, run_backtest
from ivw.data import build_total_return
from ivw.errors import InvVolError
from ivw.strategy import cap_row, weights_from_vol

EXTRAS = ["513520", "513030", "159985", "159980"]
RULES = ["trend120", "trend200", "stocks", "reverse", "vol5", "vol6", "vol7",
         "slow6", "step6", "blend"]
RESTARTS = ["cap50", "cap25", "cap0", "trend120", "trend200", "vol6", "slow6", "step6",
            "blend", "159985", "meal25"]


def premium(symbol, close):
    path = FOLDER / f"nav{symbol}.csv"
    if not path.exists():
        url = f"https://fund.eastmoney.com/pingzhongdata/{symbol}.js"
        with urllib.request.urlopen(url, timeout=25) as response:
            text = response.read().decode("utf8")
        data = json.loads(re.search(r"Data_netWorthTrend\s*=\s*(.*?);", text).group(1))
        dates = pd.to_datetime([item["x"] for item in data], unit="ms", utc=True)
        nav = pd.Series([item["y"] for item in data],
                        index=dates.tz_convert("Asia/Shanghai").tz_localize(None))
        nav.rename("nav").to_csv(path)
    nav = pd.read_csv(path, index_col=0, parse_dates=[0]).nav
    # Use same-date raw prices and NAVs, never a carried price across conversion.
    ratio = close / nav.reindex(close.index) - 1
    if ratio.abs().max() > .5:
        raise ValueError("Check NAV unit conversion")
    return ratio


def risk_weights(v, bond):
    """bond is a fraction of invested assets, not of total capital."""
    risky = cap_row(1 / v.iloc[1:], .5 / (1 - bond))
    return {v.index[0]: .9 * bond, **(risky * (.9 * (1 - bond))).to_dict(), "CASH": .1}


def risk_limits(history, v, budgets):
    """Least defensive grid point meeting each trailing annual volatility budget."""
    covariance = history.cov().to_numpy() * 252
    risk = {}
    for b in range(10, 51, 5):
        w = np.array(list(risk_weights(v, b / 100).values())[:-1])
        risk[b / 100] = w @ covariance @ w
    return [next((b for b, var in risk.items() if var <= limit**2), .5) for limit in budgets]


def bond_limits(total, ret, day):
    prices = total.loc[:day].iloc[:, 1:]
    history = ret.loc[:day].tail(60)
    v = history.std()
    rising = prices.iloc[-1] > prices.tail(120).mean()
    breadth = int(rising.sum())
    long = int((prices.iloc[-1] > prices.tail(200).mean()).sum())
    vol5, vol6, vol7 = risk_limits(history, v, [.05, .06, .07])
    slow6, = risk_limits(ret.loc[:day].tail(120), v, [.06])
    return dict(trend120=.5 - .1 * breadth,
                trend200=.5 - .1 * long if len(prices) >= 200 else .35,
                stocks=.5 - .15 * int(rising.iloc[[0, 2]].sum()),
                reverse=.2 + .1 * breadth, vol5=vol5, vol6=vol6, vol7=vol7, slow6=slow6)


def rolling_scores(result, cfg):
    """756 daily returns, shifted by 63 sessions; inherit the existing portfolio."""
    curve = result.equity
    trades = result.trades
    dates = pd.to_datetime(trades.date)
    scores = []
    for stop in range(len(curve), 755, -63):
        start = stop - 756
        window = curve.iloc[start:stop]
        anchor = curve.iloc[start-1] if start else cfg.initial_cash
        fills = trades[dates.between(window.index[0], window.index[-1])]
        metrics = compute_metrics(window, result.weights.iloc[start:stop], fills,
                                  replace(cfg, initial_cash=anchor))
        scores.append(metrics["scorecard"]["total"])
    return scores


def market_sample(symbols, early):
    data, fingerprint = load_prices(FOLDER, symbols, early=early)
    actions = pd.DataFrame([e for s, d in data.items() for e in records(s, d)],
                           columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"])
    raw = pd.DataFrame({s: d.close for s, d in data.items()}).loc["2014-01-15":]
    op = pd.DataFrame({s: d.open for s, d in data.items()}).loc[raw.index]
    gaps = {(str(day.date()), s) for (day, s), gap in raw.isna().stack().items() if gap}
    expected = {("2020-08-14", "511270"), ("2021-10-13", "511270"), ("2022-01-13", "513100"),
                ("2022-03-29", "513500"), ("2025-01-23", "513030")}
    if gaps != (set() if early else {g for g in expected if g[1] in symbols}):
        raise ValueError(f"Check missing quotes {gaps}")
    close = raw.ffill(limit=1)
    total = build_total_return(close, actions)
    ret = total.pct_change()
    vol = ret.rolling(60).std()
    start, end = ("2015-01-05", "2020-12-31") if early else ("2021-01-04", "2026-11-30")
    config = replace(load_backtest_config("config/backtest.yaml", apply_preset=False), start=pd.Timestamp(start),
                     end=pd.Timestamp(end), end_latest=False, universe=tuple(symbols))
    # Only full month ends that precede an execution in the sample.
    days = close.index[:-1][close.index[:-1].month != close.index[1:].month]
    days = days[days >= config.start - pd.Timedelta(days=15)]
    return config, close, op, actions, total, ret, vol, days, fingerprint


def monthly_limits(total, ret, days, base):
    limits = pd.DataFrame({d: bond_limits(total[list(base)], ret[list(base)], d) for d in days}).T
    previous = .3
    for day in days:
        previous = np.clip(limits.loc[day, "vol6"], previous - .1, previous + .1)
        limits.loc[day, "step6"] = previous
    limits["blend"] = (limits.trend200 + limits.vol6) / 2
    return limits


def study(early):
    base = ("511010", "510880", "518880", "513100") if early else BASE
    symbols = list(base) + ["513500"] + ([] if early else [*EXTRAS, "511260", "511010"])
    config, close, op, actions, total, ret, vol, days, fingerprint = market_sample(symbols, early)
    limits = monthly_limits(total, ret, days, base)
    lagged = pd.DataFrame({s: premium(s, close[s].where(op[s].notna())) for s in ["513100", "513500"]})
    for lag in (3, 5):
        observed = lagged.shift(lag).reindex(days)
        limits[f"premium{lag}"] = observed["513100"]
        limits[f"spread{lag}"] = observed["513100"] - observed["513500"]
    tag = "early" if early else "current"
    limits.to_csv(FOLDER / f"signals_{tag}.csv")
    modes = ["cap50", "cap45", "cap40", "cap35", "cap30", "cap25", "cap20", "cap10",
             "cap0", "fixed30", "fixed40", *RULES, "split_us", "tilt3", "tilt5",
             "filter3", "filter5"]
    if not early:
        modes += ["duration", "short", "meal25", *EXTRAS]
    rows = []
    restarts = []
    matched = {}
    for mode in modes + ["match_" + k for k in RULES]:
        basket = base
        if mode in EXTRAS:
            basket += (mode,)
        if mode in ("duration", "short"):
            basket += ("511260" if mode == "duration" else "511010",)
        if mode == "meal25":
            basket += ("159985",)
        if mode.startswith("tilt") or mode == "split_us":
            basket += ("513500",)
        signals = {}
        for day in days:
            v = vol.loc[day, list(basket)]
            # Sleeve substitutes are not inputs to the inverse-volatility calculation.
            inputs = v if mode in EXTRAS or mode == "meal25" else v.loc[list(base)]
            if inputs.isna().any() or (inputs * 252**.5 < .005).any():
                raise ValueError(f"Invalid risk window for {mode}: {day}")
            if mode == "meal25":
                w = risk_weights(v, .25)
            elif mode in EXTRAS:
                w = weights_from_vol(v, .5, .1)
            else:
                core = v.loc[list(base)]
                w = weights_from_vol(core, .5, .1)
                if mode.startswith("fixed"):
                    w = risk_weights(core, int(mode[5:]) / 100)
                if mode.startswith("cap") or mode in RULES or mode.startswith("match_"):
                    if mode.startswith("cap"):
                        limit = int(mode[3:]) / 100
                    elif mode in RULES:
                        limit = limits.loc[day, mode]
                    else:
                        # Hindsight diagnostic only; never use this in live signals.
                        limit = matched[mode[6:]]
                    w = risk_weights(core, min(limit, w[base[0]] / .9))
                if mode in ("duration", "short"):
                    w[base[0]] /= 2
                    w[basket[-1]] = w[base[0]]
                if mode.startswith("filter") and limits.loc[day, "premium" + mode[-1]] > .03:
                    w["513100"] *= .5
                    w["CASH"] += w["513100"]
                if mode.startswith("tilt") or mode == "split_us":
                    diff = 0 if mode == "split_us" else limits.loc[day, "spread" + mode[-1]]
                    share = .25 if diff > .02 else .75 if diff < -.02 else .5
                    w["513500"] = w["513100"] * (1 - share)
                    w["513100"] *= share
            assert abs(sum(w.values()) - 1) < 1e-9 and min(w.values()) >= 0
            signals[day] = w
        if mode in RULES:
            matched[mode] = np.mean([w[base[0]] for w in signals.values()]) / .9
        for capital, slip in [(1e6, 0), (1e5, 10)]:
            cfg = replace(config, universe=basket, initial_cash=capital, slippage_bps=slip)
            row = dict(mode=mode, capital=capital, fingerprint=fingerprint)
            try:
                result = run_backtest(cfg, close, op, actions[actions.symbol.isin(basket)],
                                      fingerprint, research_targets=signals.__getitem__)
            except InvVolError as exc:
                if exc.code != "CASH_FLOOR_BREACH":
                    raise
                rows.append(dict(**row, status=exc.code))
                continue
            card = result.metrics["scorecard"]
            scores = rolling_scores(result, cfg)
            pts = card["points"]
            shift = 10*pts["cagr"]/35 - 5*pts["max_drawdown"]/15 - 5*pts["longest_underwater"]/10
            bond_cols = [base[0], basket[-1]] if mode in ("duration", "short") else [base[0]]
            rows.append(dict(**row, status="OK", score=card["total"], **card["values"],
                             bond=result.weights[bond_cols].sum(axis=1).mean(),
                             defensive=card["total"]-shift, growth=card["total"]+shift,
                             rolling_min=min(scores), rolling_median=np.median(scores),
                             rolling_max=max(scores), volatility=result.metrics["annual_volatility"],
                             **{str(a["year"]): a["return"] for a in result.metrics["annual_returns"]}))
            if capital == 1e6 and mode in RESTARTS:
                for year in range(cfg.start.year, cfg.start.year + 3):
                    sessions = close.loc[str(year):].index[:756]
                    restart = replace(cfg, start=sessions[0], end=sessions[-1])
                    try:
                        sample = run_backtest(restart, close, op, actions[actions.symbol.isin(basket)],
                                              fingerprint, research_targets=signals.__getitem__)
                    except InvVolError as exc:
                        if exc.code != "CASH_FLOOR_BREACH":
                            raise
                        restarts.append(dict(mode=mode, year=year, status=exc.code))
                        continue
                    card = sample.metrics["scorecard"]
                    restarts.append(dict(mode=mode, year=year, status="OK", score=card["total"],
                                         end=sessions[-1].date(), **card["values"]))
    table = pd.DataFrame(rows)
    pd.DataFrame(restarts).to_csv(FOLDER / f"restarts_{tag}.csv", index=False)
    table.to_csv(FOLDER / f"defense_{tag}.csv", index=False)
    print(tag, fingerprint, table.status.value_counts().to_dict())
    print(table.pivot(index="mode", columns="capital", values="score").to_string())


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    study(True)
    study(False)
