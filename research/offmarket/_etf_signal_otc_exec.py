"""ETF public signal + real off-market fund execution (A/C), monthly rebalance.

Signals/target weights come from the project's guard-cash-4 backtest on ETF
data (as the strategy layer does in production); execution and valuation use
the actual Alipay fund NAVs. Purchase/redemption fees are charged on each trade.
"""
import sys
from collections import defaultdict, deque
import numpy as np
import pandas as pd

sys.path.insert(0, "examples")
sys.path.insert(0, "src")
import compare_asset_swaps as m
from ivw.backtest import _signal_dates, _target_weights, compute_metrics

m.ALLOWED_GAPS["511270"] = set(m.ALLOWED_GAPS["511270"]) | {"2019-11-07", "2020-01-07"}
for s in ("511270", "515450", "518880", "513100"):
    f = pd.read_csv(f"out/research/window2019/bars/{s}.csv", index_col="date", parse_dates=["date"])
    m.BARS[s] = f.sort_index()

ETF_CODES = ("511270", "515450", "518880", "513100")
MAP_A = {"511270": "006961", "515450": "008163", "518880": "000216", "513100": "160213"}
MAP_C = {"511270": "006962", "515450": "008164", "518880": "000217", "513100": "160213"}
FEES = {
    "006961": (0.006, 0.1, ((7, 0.015), (30, 0.001), (-1, 0.0))),
    "006962": (0.0, 0.1, ((7, 0.015), (30, 0.001), (-1, 0.0))),
    "008163": (0.012, 0.1, ((7, 0.015), (-1, 0.0))),
    "008164": (0.0, 0.1, ((7, 0.015), (-1, 0.0))),
    "000216": (0.006, 0.1, ((7, 0.015), (365, 0.001), (-1, 0.0))),
    "000217": (0.0, 0.1, ((7, 0.015), (30, 0.001), (-1, 0.0))),
    "160213": (0.015, 0.1, ((7, 0.015), (365, 0.005), (730, 0.0025), (-1, 0.0))),
}


def tier(table, days):
    for upper, rate in table:
        if upper < 0 or days < upper:
            return rate
    return table[-1][1]


def nav_levels(mapping, calendar):
    navs = pd.read_csv("out/research/default_otc_navs.csv", parse_dates=["date"], dtype={"code": str})
    cols = {}
    for etf, code in mapping.items():
        s = navs[navs.code == code].set_index("date")["r"].sort_index()
        idx = (1 + s).cumprod()
        idx = idx.reindex(calendar).ffill()
        cols[etf] = idx / float(idx.iloc[0])
    return pd.DataFrame(cols)


def simulate(mode, start="2021-01-04", end="2026-11-30"):
    mapping = MAP_A if mode == "A" else MAP_C
    close_etf, opening_etf, actions_etf, digest = m.universe_panel(ETF_CODES)
    cfg0 = m.make_config("guard-cash-4", ETF_CODES, start=start, end=end)
    calendar = close_etf.index[(close_etf.index >= pd.Timestamp("2020-07-03")) & (close_etf.index <= pd.Timestamp(end))]
    nav = nav_levels(mapping, calendar)
    signal_dates = _signal_dates(cfg0, close_etf.index)
    targets = {}
    for sd in signal_dates:
        ex = close_etf.index[close_etf.index > sd]
        if len(ex) == 0 or ex[0] > cfg0.end or ex[0] < cfg0.start:
            continue
        tw = _target_weights(cfg0, close_etf, actions_etf, sd)
        targets[ex[0]] = tw
    days = calendar[calendar >= cfg0.start]
    cash = cfg0.initial_cash
    shares = {s: 0.0 for s in ETF_CODES}
    lots = {s: deque() for s in ETF_CODES}
    trades = []
    weights = {}
    equity = {}
    cash_daily = 1.015 ** (1 / 252) - 1
    for day in days:
        prices = {s: float(nav.at[day, s]) for s in ETF_CODES}
        # rebalance at today's NAV
        if day in targets:
            tw = targets[day]
            total = cash + sum(shares[s] * prices[s] for s in ETF_CODES)
            deltas = {}
            for s in ETF_CODES:
                target_val = float(tw.get(s, 0.0)) * total
                cur_val = shares[s] * prices[s]
                d = target_val - cur_val
                if abs(d) < 0.005 * total:
                    d = 0.0
                deltas[s] = d
            # sells first
            for s in ETF_CODES:
                d = deltas[s]
                if d >= 0:
                    continue
                amount = -d
                code = mapping[s]
                _, _, redeem = FEES[code]
                remain = amount / prices[s]
                redeem_shares = remain
                fee = 0.0
                while remain > 1e-12 and lots[s]:
                    lot = lots[s][0]
                    used = min(remain, lot[0])
                    days_held = (day - lot[1]).days
                    fee += (used * prices[s]) * tier(redeem, days_held)
                    lot[0] -= used
                    remain -= used
                    if lot[0] <= 1e-12:
                        lots[s].popleft()
                shares[s] -= redeem_shares
                cash += amount - fee
                trades.append(dict(date=day, symbol=s, side="SELL", shares=redeem_shares,
                                   amount=amount, fee=fee, target_weight=float(tw.get(s, 0.0))))
            # then buys
            for s in ETF_CODES:
                d = deltas[s]
                if d <= 0:
                    continue
                cost_amount = d
                code = mapping[s]
                sub_list, disc, _ = FEES[code]
                rate = sub_list * disc
                fee = cost_amount - cost_amount / (1 + rate) if rate else 0.0
                # target value = d shares value; extra fee from cash
                shares_bought = cost_amount / prices[s]
                shares[s] += shares_bought
                lots[s].append([shares_bought, day])
                cash -= cost_amount + fee
                trades.append(dict(date=day, symbol=s, side="BUY", shares=shares_bought,
                                   amount=cost_amount, fee=fee, target_weight=float(tw.get(s, 0.0))))
        # mark to market
        cash *= 1 + cash_daily
        total = cash + sum(shares[s] * prices[s] for s in ETF_CODES)
        equity[day] = total
        row = {s: shares[s] * prices[s] / total for s in ETF_CODES}
        row["CASH"] = cash / total
        weights[day] = row
    eq = pd.Series(equity)
    wdf = pd.DataFrame(weights).T
    tdf = pd.DataFrame(trades)
    met = compute_metrics(eq, wdf, tdf, cfg0)
    ann = {}
    d = eq.pct_change()
    d.iloc[0] = eq.iloc[0] / cfg0.initial_cash - 1
    for y, v in (1 + d).groupby(d.index.year).prod().items():
        ann[str(y)] = round(100 * (v - 1), 2)
    return dict(mode=mode, v4=round(met["scorecard_v4"]["total"], 2),
                cagr=round(100 * met["cagr"], 3), mdd=round(100 * met["max_drawdown"], 3),
                sharpe=round(met["sharpe"], 3), final=round(float(eq.iloc[-1]), 2),
                fees=round(float(tdf["fee"].sum()), 0) if len(tdf) else 0.0,
                trades=len(tdf), annual=ann,
                avg_cash=round(100 * float(wdf["CASH"].mean()), 2))


if __name__ == "__main__":
    for mode in ("A", "C"):
        r = simulate(mode)
        print(r)
