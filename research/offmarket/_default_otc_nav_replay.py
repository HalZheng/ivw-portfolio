"""Replay default strategy on real off-market fund NAVs (Alipay A/C shares).

Funds (replacement for each ETF leg):
  511270 -> 006961 / 006962  (南方中债7-10年国开行债券指数 A/C)
  515450 -> 008163 / 008164  (南方标普红利低波50ETF联接 A/C)
  518880 -> 000216 / 000217  (华安黄金ETF联接 A/C)
  513100 -> 160213           (国泰纳斯达克100指数, 仅A类/LOF, 无C类)

NAV growth uses Eastmoney Data_netWorthTrend equityReturn (dividend-reinvested,
net of management/custody and, for C shares, sales service fee). The backtest
engine runs with zero transaction fees on the fund NAVs; then purchase/redemption
fees are overlaid with FIFO lot matching.
"""
from __future__ import annotations

import json
import re
import sys
import time
from collections import defaultdict, deque
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, "examples")
sys.path.insert(0, "src")
import compare_asset_swaps as m  # noqa: E402
from ivw.backtest import FeesConfig, compute_metrics, run_backtest  # noqa: E402

OUT = Path("out/research")
CACHE = OUT / "default_otc_navs.csv"

CODES = {
    "A": {"bond": "006961", "div": "008163", "gold": "000216", "nasdaq": "160213"},
    "C": {"bond": "006962", "div": "008164", "gold": "000217", "nasdaq": "160213"},
}

# 基金代码 -> (申购费原价, 折扣, 赎回阶梯, 是否有C)
FEES = {
    "006961": (0.006, 0.1, ((7, 0.015), (30, 0.001), (-1, 0.0)), True),
    "006962": (0.0, 0.1, ((7, 0.015), (30, 0.001), (-1, 0.0)), True),
    "008163": (0.012, 0.1, ((7, 0.015), (-1, 0.0)), True),
    "008164": (0.0, 0.1, ((7, 0.015), (-1, 0.0)), True),
    "000216": (0.006, 0.1, ((7, 0.015), (365, 0.001), (-1, 0.0)), True),
    "000217": (0.0, 0.1, ((7, 0.015), (30, 0.001), (-1, 0.0)), True),
    "160213": (0.015, 0.1, ((7, 0.015), (365, 0.005), (730, 0.0025), (-1, 0.0)), False),
}


def fetch_navs() -> pd.DataFrame:
    if CACHE.exists():
        return pd.read_csv(CACHE, parse_dates=["date"], dtype={"code": str})
    s = requests.Session()
    s.trust_env = False
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    frames = []
    for code in sorted(FEES):
        r = s.get(f"https://fund.eastmoney.com/pingzhongdata/{code}.js", headers=headers, timeout=30)
        match = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", r.text, re.S)
        rows = json.loads(match.group(1))
        df = pd.DataFrame(rows)
        df["date"] = (pd.to_datetime(df["x"], unit="ms", utc=True)
                      .dt.tz_convert("Asia/Shanghai").dt.tz_localize(None).dt.normalize())
        df["r"] = pd.to_numeric(df["equityReturn"], errors="coerce") / 100.0
        df = df[(df.date >= "2020-01-01") & (df.date <= "2026-11-30")][["date", "r"]].copy()
        df["code"] = code
        frames.append(df)
        time.sleep(0.3)
    out = pd.concat(frames, ignore_index=True)
    out.to_csv(CACHE, index=False)
    return out


def build_panel(codes: dict[str, str], calendar: pd.DatetimeIndex):
    navs = fetch_navs()
    close = {}
    for key, code in codes.items():
        s = navs[navs.code == code].set_index("date")["r"].sort_index().reindex(calendar)
        if code == "160213":
            # QDII NAV for date T reflects US close of T, tradable in China on T+1
            s = s.shift(1).fillna(0.0)
        idx = (1.0 + s).cumprod()
        idx = idx / float(idx.iloc[0])
        aligned = idx.reindex(calendar).ffill()
        if aligned.isna().any():
            raise ValueError(f"{code} missing early NAV")
        close[key] = aligned
    close = pd.DataFrame(close)[list(codes)]
    # one NAV per day: open = close; execute next_open = next trading day's NAV
    opening = close.copy()
    actions = pd.DataFrame(columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"])
    return close, opening, actions


def tier(table, days):
    for upper, rate in table:
        if upper < 0 or days < upper:
            return rate
    return table[-1][1]


def purchase_cost(amount, rate):
    return amount - amount / (1.0 + rate)


def tx_fees(trades: pd.DataFrame, symbol_to_code: dict[str, str], discount: float | None = None):
    lots = defaultdict(deque)
    by_symbol = defaultdict(lambda: defaultdict(float))
    cashflow = defaultdict(float)
    hold = defaultdict(list)
    for row in trades.itertuples(index=False):
        day = pd.Timestamp(row.date)
        sym = row.symbol
        code = symbol_to_code[sym]
        sub_list, sub_disc, redeem, _ = FEES[code]
        amount, shares = float(row.amount), float(row.shares)
        if row.side == "BUY":
            rate = sub_list * (sub_disc if discount is None else discount)
            cost = purchase_cost(amount, rate) if rate else 0.0
            by_symbol[sym]["purchase"] += cost
            lots[sym].append([shares, day])
        else:
            remaining = shares
            cost = 0.0
            while remaining > 1e-9 and lots[sym]:
                lot = lots[sym][0]
                used = min(remaining, lot[0])
                days = (day - lot[1]).days
                hold[sym].append(days)
                cost += amount * (used / shares) * tier(redeem, days)
                lot[0] -= used
                remaining -= used
                if lot[0] <= 1e-9:
                    lots[sym].popleft()
            by_symbol[sym]["redeem"] += cost
        cashflow[day] += cost
    return by_symbol, pd.Series(cashflow), hold


def summarize(result, cfg, eq):
    metrics = compute_metrics(eq, result.weights, result.trades, cfg)
    values = metrics["scorecard_v4"]["values"]
    return dict(
        v4=round(metrics["scorecard_v4"]["total"], 2),
        cagr=round(100 * metrics["cagr"], 3),
        mdd=round(100 * metrics["max_drawdown"], 3),
        sharpe=round(metrics["sharpe"], 3),
        final_equity=round(float(eq.iloc[-1]), 2),
        total_return=round(100 * (eq.iloc[-1] / cfg.initial_cash - 1), 2),
        worst_year=round(100 * values["worst_year"], 2),
        underwater=int(values["longest_underwater"]),
        worst3=round(100 * values["worst_three_year_cagr"], 2),
    )


def main():
    # exchange calendar from local bars
    b = pd.read_csv(OUT / "window2019/bars/518880.csv", parse_dates=["date"])
    calendar = pd.DatetimeIndex(sorted(b[(b.date >= "2020-07-03") & (b.date <= "2026-11-30")].date))
    out = {}
    for mode in ("A", "C"):
        codes = CODES[mode]
        close, opening, actions = build_panel(codes, calendar)
        symbol_to_code = {k: v for k, v in codes.items()}  # keys are already fund codes? no
        # rename columns to actual fund codes so config universe is straightforward
        close.columns = list(codes.values())
        opening.columns = list(codes.values())
        code_to_role = {v: k for k, v in codes.items()}
        for start, tag in (("2021-01-04", "2021_01"), ("2020-09-01", "2020_09")):
            base = m.make_config("guard-cash-4", tuple(codes.values()), bond=codes["bond"],
                                 start=start, end="2026-11-30")
            cfg = replace(base, fees=FeesConfig(bps=0.0, minimum=0.0),
                          execution=replace(base.execution, lot=1))
            res = run_backtest(cfg, close, opening, actions, f"otc-{mode}-{tag}")
            sym_map = {code: code for code in codes.values()}
            # buy/sell fees
            by_sym, cf, hold = tx_fees(res.trades, sym_map)
            eq_net = res.equity - cf.reindex(res.equity.index).fillna(0.0).cumsum()
            years = (res.equity.index[-1] - res.equity.index[0]).days / 365.25
            gross = summarize(res, cfg, res.equity)
            net = summarize(res, cfg, eq_net)
            total_fee = float(cf.sum())
            print(f"\n===== real NAV {mode} {tag} {cfg.start.date()}..{cfg.end.date()} days={len(res.equity)} =====")
            print(f"gross(zero tx fee) v4={gross['v4']} cagr={gross['cagr']}% mdd={gross['mdd']}% final={gross['final_equity']:,.0f}")
            print(f"net              v4={net['v4']} cagr={net['cagr']}% mdd={net['mdd']}% final={net['final_equity']:,.0f}")
            print(f"tx fees total={total_fee:,.0f} ({total_fee/years:,.0f}/yr)")
            role_of = code_to_role
            for code in codes.values():
                d = by_sym.get(code, {})
                arr = np.array(hold[code]) if hold.get(code) else np.array([0])
                print(f"  {role_of[code]:6s} {code} buy={d.get('purchase',0):,.0f} redeem={d.get('redeem',0):,.0f} "
                      f"n={len(hold.get(code,[]))} med={int(np.median(arr))}d")
            out.setdefault(tag, {})[mode] = dict(codes=codes, gross=gross, net=net,
                                                 tx_fee=total_fee, tx_fee_yr=total_fee / years,
                                                 by_symbol={c: dict(by_sym.get(c, {})) for c in codes.values()},
                                                 hold_days={c: [int(x) for x in hold.get(c, [])] for c in codes.values()})
    (OUT / "default_otc_nav_replay.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf8")
    print("\nwrote out/research/default_otc_nav_replay.json")


if __name__ == "__main__":
    main()
