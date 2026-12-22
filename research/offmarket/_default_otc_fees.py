"""Default strategy (guard-cash-4 + 515450) under Alipay off-market fund fees.

Outputs out/research/default_otc_fees.json and prints tables.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "examples")
sys.path.insert(0, "src")
import compare_asset_swaps as m  # noqa: E402
from ivw.backtest import compute_metrics  # noqa: E402

m.ALLOWED_GAPS["511270"] = set(m.ALLOWED_GAPS["511270"]) | {"2019-11-07", "2020-01-07"}
BARS_DIR = Path("out/research/window2019/bars")
for symbol in ("511270", "515450", "518880", "513100", "512890"):
    frame = pd.read_csv(BARS_DIR / f"{symbol}.csv", index_col="date", parse_dates=["date"])
    m.BARS[symbol] = frame.sort_index()

OUT = Path("out/research")
UNIVERSE = ("511270", "515450", "518880", "513100")
PRESET = "guard-cash-4"


@dataclass(frozen=True)
class FeeProfile:
    code: str
    name: str
    sub_list: float  # 原价申购费
    sub_discount: float  # 平台折扣，1折=0.1
    redeem: tuple[tuple[int, float], ...]  # (天数上界, 费率)，-1=以上
    service: float = 0.0  # 年销售服务费
    has_c: bool = True  # 是否有 C 类


# 费率来自 2026-12-21 公开资料核验（基金公司/招募说明书/天天基金）
PROFILES = {
    "511270": {
        "A": FeeProfile("006961", "南方中债7-10年国开行债券指数A", 0.006, 0.1,
                        ((7, 0.015), (30, 0.001), (-1, 0.0)), 0.0, True),
        "C": FeeProfile("006962", "南方中债7-10年国开行债券指数C", 0.0, 0.1,
                        ((7, 0.015), (30, 0.001), (-1, 0.0)), 0.001, True),
    },
    "515450": {
        "A": FeeProfile("008163", "南方标普红利低波50ETF联接A", 0.012, 0.1,
                        ((7, 0.015), (-1, 0.0)), 0.0, True),
        "C": FeeProfile("008164", "南方标普红利低波50ETF联接C", 0.0, 0.1,
                        ((7, 0.015), (-1, 0.0)), 0.004, True),
    },
    "518880": {
        "A": FeeProfile("000216", "华安黄金ETF联接A", 0.006, 0.1,
                        ((7, 0.015), (365, 0.001), (-1, 0.0)), 0.0, True),
        "C": FeeProfile("000217", "华安黄金ETF联接C", 0.0, 0.1,
                        ((7, 0.015), (30, 0.001), (-1, 0.0)), 0.0035, True),
    },
    "513100": {
        "A": FeeProfile("160213", "国泰纳斯达克100指数(QDII)", 0.015, 0.1,
                        ((7, 0.015), (365, 0.005), (730, 0.0025), (-1, 0.0)), 0.0, False),
        # 160213 无 C 类；组合 C 方案中该腿仍走 A 类
        "C": FeeProfile("160213", "国泰纳斯达克100指数(QDII)", 0.015, 0.1,
                        ((7, 0.015), (365, 0.005), (730, 0.0025), (-1, 0.0)), 0.0, False),
    },
}


def tier(table, days: int) -> float:
    for upper, rate in table:
        if upper < 0 or days < upper:
            return rate
    return table[-1][1]


def purchase_cost(amount: float, rate: float) -> float:
    # 外扣法：净申购金额 = 申购金额/(1+费率)
    return amount - amount / (1.0 + rate)


def fee_scenario(trades: pd.DataFrame, mode: str, discount: float | None = None):
    """mode: venue | A | C.  Returns total fee, per-symbol breakdown, cashflow, hold_days."""
    lots: dict[str, deque] = defaultdict(deque)
    hold_days: dict[str, list[int]] = defaultdict(list)
    by_symbol = defaultdict(lambda: defaultdict(float))
    cashflow = defaultdict(float)

    if mode == "venue":
        for row in trades.itertuples(index=False):
            day = pd.Timestamp(row.date)
            cashflow[day] += float(row.fee)
            by_symbol[row.symbol]["venue"] += float(row.fee)
        return sum(by_symbol[s]["venue"] for s in by_symbol), by_symbol, pd.Series(cashflow), hold_days

    for row in trades.itertuples(index=False):
        day = pd.Timestamp(row.date)
        symbol = row.symbol
        amount = float(row.amount)
        shares = float(row.shares)
        cls = "C" if mode == "C" and PROFILES[symbol]["C"].has_c else "A"
        prof = PROFILES[symbol][cls]
        eff_discount = prof.sub_discount if discount is None else discount
        if row.side == "BUY":
            if cls == "A":
                rate = prof.sub_list * eff_discount
                cost = purchase_cost(amount, rate)
                by_symbol[symbol]["purchase"] += cost
            else:
                cost = 0.0
            lots[symbol].append([shares, day, amount])
        else:
            remaining = shares
            cost = 0.0
            while remaining > 1e-9 and lots[symbol]:
                lot = lots[symbol][0]
                lot_shares, buy_day, _ = lot
                used = min(remaining, lot_shares)
                days = (day - buy_day).days
                hold_days[symbol].append(days)
                cost += amount * (used / shares) * tier(prof.redeem, days)
                lot[0] -= used
                remaining -= used
                if lot[0] <= 1e-9:
                    lots[symbol].popleft()
            by_symbol[symbol]["redeem"] += cost
        cashflow[day] += cost
    total = sum(sum(d.values()) for d in by_symbol.values())
    return total, by_symbol, pd.Series(cashflow), hold_days


def service_series(weights: pd.DataFrame, equity: pd.Series, mode: str) -> pd.Series:
    if mode != "C":
        return pd.Series(0.0, index=equity.index)
    out = pd.Series(0.0, index=equity.index)
    w = weights.copy()
    w.index = pd.to_datetime(w.index)
    w = w.reindex(equity.index).fillna(0.0)
    for symbol in weights.columns:
        if symbol == "CASH" or symbol not in weights.columns:
            continue
        prof = PROFILES[symbol]["C"]
        if not prof.has_c or prof.service == 0:
            continue
        out += w[symbol].astype(float) * equity * prof.service / 252.0
    return out


def adjusted(equity: pd.Series, venue_cf: pd.Series, cf: pd.Series, service: pd.Series | None) -> pd.Series:
    diff = (cf - venue_cf).reindex(equity.index).fillna(0.0)
    if service is not None:
        diff = diff + service.reindex(equity.index).fillna(0.0)
    return equity - diff.cumsum()


def summary(result, cfg, eq: pd.Series):
    metrics = compute_metrics(eq, result.weights, result.trades, cfg)
    return dict(
        v4=round(metrics["scorecard_v4"]["total"], 2),
        cagr=round(100 * metrics["cagr"], 3),
        mdd=round(100 * metrics["max_drawdown"], 3),
        sharpe=round(metrics["sharpe"], 3),
        final_equity=round(float(eq.iloc[-1]), 2),
        total_return=round(100 * (eq.iloc[-1] / cfg.initial_cash - 1), 2),
        worst_year=round(100 * metrics["scorecard_v4"]["values"]["worst_year"], 2),
        underwater=int(metrics["scorecard_v4"]["values"]["longest_underwater"]),
        es1=round(100 * metrics["scorecard_v4"]["values"]["es_1"], 2),
        worst3=round(100 * metrics["scorecard_v4"]["values"]["worst_three_year_cagr"], 2),
    )


def main():
    out = {}
    for start, tag in (("2021-01-04", "2021_01"), ("2020-09-01", "2020_09")):
        cfg, result, _, status = m.run(PRESET, UNIVERSE, start=start, end="2026-11-30")
        assert result is not None, status
        trades, equity, weights = result.trades, result.equity, result.weights
        years = (equity.index[-1] - equity.index[0]).days / 365.25

        venue_total, venue_sym, venue_cf, _ = fee_scenario(trades, "venue")
        a_total, a_sym, a_cf, hold = fee_scenario(trades, "A")
        c_total, c_sym, c_cf, _ = fee_scenario(trades, "C")
        a_full_total, a_full_sym, a_full_cf, _ = fee_scenario(trades, "A", discount=1.0)
        a30_total, a30_sym, a30_cf, _ = fee_scenario(trades, "A", discount=0.3)

        service = service_series(weights, equity, "C")
        service_total = float(service.sum())
        w_aligned = weights.copy()
        w_aligned.index = pd.to_datetime(w_aligned.index)
        w_aligned = w_aligned.reindex(equity.index).fillna(0.0)
        service_by = {}
        for symbol in UNIVERSE:
            prof = PROFILES[symbol]["C"]
            if prof.has_c and prof.service:
                w = w_aligned[symbol].astype(float)
                service_by[symbol] = float((w * equity * prof.service / 252.0).sum())
            else:
                service_by[symbol] = 0.0

        eq_a = adjusted(equity, venue_cf, a_cf, None)
        eq_c = adjusted(equity, venue_cf, c_cf, service)
        eq_a_full = adjusted(equity, venue_cf, a_full_cf, None)
        eq_a30 = adjusted(equity, venue_cf, a30_cf, None)

        rows = {
            "venue": summary(result, cfg, equity),
            "A": summary(result, cfg, eq_a),
            "C": summary(result, cfg, eq_c),
            "A_full": summary(result, cfg, eq_a_full),
            "A_30pct": summary(result, cfg, eq_a30),
        }
        print(f"\n===== {tag} {cfg.start.date()}..{cfg.end.date()} days={len(equity)} years={years:.2f} =====")
        for k, v in rows.items():
            print(f"{k:8s} v4={v['v4']:6.2f} cagr={v['cagr']:6.3f}% mdd={v['mdd']:7.3f}% "
                  f"final={v['final_equity']:,.2f} sharpe={v['sharpe']:.3f}")
        print(f"fees total: venue={venue_total:,.0f} ({venue_total/years:,.0f}/yr)  "
              f"A={a_total:,.0f} ({a_total/years:,.0f}/yr)  "
              f"C_exch+service={c_total+service_total:,.0f} ({(c_total+service_total)/years:,.0f}/yr, service={service_total:,.0f})  "
              f"A_full={a_full_total:,.0f} A30={a30_total:,.0f}")
        print("A fees by symbol:")
        for s in UNIVERSE:
            d = a_sym.get(s, {})
            print(f"  {s} {PROFILES[s]['A'].code} buy={d.get('purchase',0):,.0f} redeem={d.get('redeem',0):,.0f} total={d.get('purchase',0)+d.get('redeem',0):,.0f}")
        print("C fees by symbol (tx + service):")
        for s in UNIVERSE:
            d = c_sym.get(s, {})
            print(f"  {s} {PROFILES[s]['C'].code} buy={d.get('purchase',0):,.0f} redeem={d.get('redeem',0):,.0f} service={service_by[s]:,.0f} total={d.get('purchase',0)+d.get('redeem',0)+service_by[s]:,.0f}")
        print("hold days (FIFO sell batches):")
        for s in UNIVERSE:
            arr = np.array(hold[s]) if hold[s] else np.array([0])
            print(f"  {s} n={len(hold.get(s,[]))} median={int(np.median(arr))} p90={int(np.percentile(arr,90))} "
                  f"<7={100*(arr<7).mean():.1f}% <30={100*(arr<30).mean():.1f}% >=365={100*(arr>=365).mean():.1f}%")

        out[tag] = dict(
            start=str(cfg.start.date()), end=str(cfg.end.date()), days=len(equity), years=years,
            scores=rows,
            fees=dict(
                venue=venue_total, venue_yr=venue_total / years,
                A=a_total, A_yr=a_total / years,
                C_tx=c_total, C_service=service_total, C_total=c_total + service_total,
                C_yr=(c_total + service_total) / years,
                A_full=a_full_total, A30=a30_total,
                A_by_symbol={s: dict(a_sym.get(s, {})) for s in UNIVERSE},
                C_by_symbol={s: {**dict(c_sym.get(s, {})), "service": service_by[s]} for s in UNIVERSE},
            ),
            hold_days={s: dict(n=len(hold.get(s, [])),
                               median=float(np.median(hold[s])) if hold.get(s) else None,
                               p90=float(np.percentile(hold[s], 90)) if hold.get(s) else None,
                               lt7=float(np.mean(np.array(hold[s]) < 7)) if hold.get(s) else None,
                               lt30=float(np.mean(np.array(hold[s]) < 30)) if hold.get(s) else None,
                               ge365=float(np.mean(np.array(hold[s]) >= 365)) if hold.get(s) else None)
                       for s in UNIVERSE},
            nav=dict(dates=[str(d.date()) for d in equity.index],
                     venue=[float(v) for v in equity.values],
                     A=[float(v) for v in eq_a.values],
                     C=[float(v) for v in eq_c.values]),
        )
    (OUT / "default_otc_fees.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf8")
    print("\nwrote out/research/default_otc_fees.json")


if __name__ == "__main__":
    main()
