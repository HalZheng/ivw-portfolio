"""Off-market ETF-feeder fee study: A-share vs C-share on the live strategies.

场内 ETF 每笔 5bps（最低 5 元）；场外联接基金是另一套成本：
  - A 类：一次性申购费（平台 1 折）+ 按持有天数的赎回费，无销售服务费
  - C 类：0 申购费 + 按日计提销售服务费 + 短期（<30 天）赎回费

本脚本不改生产代码、不改撮合。做法：
  1. 复用 compare_asset_swaps.run() 跑出各策略的逐笔成交（trades.csv 口径）。
  2. 对每个 symbol 用 FIFO 把每笔 SELL 配对到 BUY，得到该批份额的持有天数。
  3. 按持有天数套赎回费阶梯，算场内费用与场外 A / C 费用。
  4. 把费用差额按成交日从净值序列中扣除，重算 v2/v3 评分与 CAGR。
  5. 另算"临界持有期"表：给定 A/C 费率，持有多久两者成本相等。

费用差额法是一阶近似：只重算费用对净值的直接扣减，不二次影响后续调仓的
份额取整与目标权重。费用占净值比例很小（年化几十 bp），误差按 bp 计。

Run from repository root:
    python research/comparisons/compare_offmarket_fees.py

Outputs in out/research/:
    offmarket_fee_table.csv    各策略 场内/A/C 的成本与评分对比
    offmarket_holdings.csv     各标的卖出批次持有天数分布
    offmarket_breakeven.csv    A/C 临界持有期
    offmarket_nav.json         费用调整后净值曲线（供 HTML 用）
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare_asset_swaps as m  # noqa: E402
from compare_combinations import (  # noqa: E402
    U4, U4_512, U4_SPX, U4_10Y, U5_512,
)
from ivw.backtest import compute_metrics  # noqa: E402

FOLDER = Path("out/research")


@dataclass(frozen=True)
class FeederFee:
    """一只场外联接基金的费率。费率均为小数（0.0012 = 0.12%）。"""

    name: str
    feed_a: str  # A 类代码
    feed_c: str  # C 类代码
    sub_fee_list: float  # A 申购费原价（平台 1 折后另算）
    sub_discount: float  # 代销折扣，支付宝常见 0.1（1 折）
    redeem_a: tuple[tuple[int, float], ...]  # A 赎回费阶梯：(天数上界, 费率)，上界 -1 = 无穷
    redeem_c: tuple[tuple[int, float], ...]  # C 赎回费阶梯
    service_c: float  # C 销售服务费年率
    note: str = ""


def tier(rate_table: tuple[tuple[int, float], ...], days: int) -> float:
    for upper, r in rate_table:
        if upper < 0 or days < upper:
            return r
    return rate_table[-1][1]


# 费率来自招募说明书/基金公司官网/代销页面，2026-12 查证。
# 未查到官方赎回阶梯的，用股票指数联接通用档（<7天1.5%、7-30天0.5%、30天-1年0.1%）并标注。
COMMON_A = ((7, 0.015), (30, 0.005), (365, 0.001), (-1, 0.0))
COMMON_C = ((7, 0.015), (30, 0.0), (-1, 0.0))  # C 满 30 天免赎回费为行业惯例
GOLD_A = ((7, 0.015), (365, 0.001), (-1, 0.0))
GOLD_C = ((7, 0.015), (30, 0.001), (-1, 0.0))

FEES: dict[str, FeederFee] = {
    # 红利低波：A 007466 申购原价 1.20%，1 折 0.12%（天天基金查证）；赎回阶梯为通用假设
    "512890": FeederFee("华泰柏瑞中证红利低波ETF联接", "007466", "007467",
                        0.012, 0.1, COMMON_A, COMMON_C, 0.0020,
                        "申购费查证；赎回阶梯/C 服务费为同类通用假设"),
    # 地方债 ETF 511270 无场外联接：用场外 7-10 年利率债指数近似（广发 003376/003377，久期 7-10 年匹配）
    # 同口径替换实测（十年国债 511260）：guard-4+512890 v2 82.82→81.69，年化 12.94%→12.69%，回撤 -4.41%→-4.37%
    "511270": FeederFee("（无同款联接）用场外7-10年利率债指数近似", "003376", "003377",
                        0.005, 0.1, ((7, 0.015), (30, 0.0), (-1, 0.0)), COMMON_C, 0.0020,
                        "511270 无联接；广发中债7-10年国开债指数A003376/C003377，1元起购、1折0.05%申购，替代品非同标的"),
    # 黄金：华安易富黄金 ETF 联接，A 000216 / C 000217，费率查证（官网+招募书）
    "518880": FeederFee("华安易富黄金ETF联接", "000216", "000217",
                        0.006, 0.1, GOLD_A, GOLD_C, 0.0035,
                        "申购/赎回/服务费均查证；C 满 30 天免赎回，满 7 天 0.1%"),
    # 纳指 QDII 联接：申购 1 折约 0.12%，C 服务费 0.2%-0.8% 区间取 0.4%
    "513100": FeederFee("国泰纳斯达克100ETF联接（QDII）", "160213", "—",
                        0.012, 0.1, COMMON_A, COMMON_C, 0.0040,
                        "QDII 联接 2026 年限购每日 5-100 元，无法承载月度调仓；费率取区间中值"),
    "515100": FeederFee("景顺长城中证红利低波100ETF联接", "—", "—",
                        0.012, 0.1, COMMON_A, COMMON_C, 0.0020, "通用假设"),
    "159985": FeederFee("华夏饲料豆粕期货ETF联接", "007937", "007938",
                        0.012, 0.1, ((7, 0.015), (30, 0.005), (-1, 0.0)), COMMON_C, 0.0035,
                        "代码查证；费率用商品联接通用假设"),
    "561580": FeederFee("华泰柏瑞中证央企红利ETF联接", "—", "—",
                        0.012, 0.1, COMMON_A, COMMON_C, 0.0020, "通用假设"),
    "513500": FeederFee("博时标普500ETF联接（QDII）", "—", "—",
                        0.012, 0.1, COMMON_A, COMMON_C, 0.0040, "通用假设；同样受 QDII 限购"),
    "511260": FeederFee("国泰上证10年期国债ETF（场外份额）", "—", "—",
                        0.008, 0.1, ((7, 0.015), (30, 0.0), (-1, 0.0)), COMMON_C, 0.0020,
                        "有场外份额但招募书规定单笔申购最低500万元、赎回最少5万份，散户进不去"),
}

# 策略清单：key, label, universe, preset, bond override
COMBOS = [
    ("guard4_base", "标准四资产 · guard-4（默认）", U4, "guard-4", None),
    ("guard4_512", "512890 四资产 · guard-4（首选）", U4_512, "guard-4", None),
    ("nasdaq_512", "512890 四资产 · guard-nasdaq-4", U4_512, "guard-nasdaq-4", None),
    ("cash_512", "512890 四资产 · guard-cash-4", U4_512, "guard-cash-4", None),
    ("classic_512", "512890 四资产 · classic-4（低换手）", U4_512, "classic-4", None),
    ("def5_512", "512890 四资产 · 目标波动5%", U4_512, "defensive-5", None),
    ("def5_512meal", "五资产(512890+豆粕) · defensive-5", U5_512, "defensive-5", None),
    ("guard4_512meal", "五资产(512890+豆粕) · guard-4", U5_512, "guard-4", None),
    ("guard4_spx", "纳指→标普 · guard-4", U4_SPX, "guard-4", None),
    ("guard4_10y", "地方债→十年国债 · guard-4", U4_10Y, "guard-4", "511260"),
]


def fee_cost(trades: pd.DataFrame, cfg, mode: str) -> tuple[float, dict[str, list[int]], pd.Series]:
    """Return total fee, per-symbol hold-day samples, fee cashflow by date.

    mode: 'venue' (场内现状), 'A', 'C'.
    """
    if trades.empty:
        return 0.0, {}, pd.Series(dtype=float)

    lots: dict[str, deque] = defaultdict(deque)
    hold_days: dict[str, list[int]] = defaultdict(list)
    cashflow: dict[pd.Timestamp, float] = defaultdict(float)
    total = 0.0

    for row in trades.itertuples(index=False):
        day = pd.Timestamp(row.date)
        symbol = row.symbol
        amount = float(row.amount)
        fee = float(row.fee)
        feed = FEES[symbol]

        if mode == "venue":
            total += fee
            cashflow[day] += fee
            continue

        if row.side == "BUY":
            if mode == "A":
                cost = amount * feed.sub_fee_list * feed.sub_discount
            else:  # C 无申购费
                cost = 0.0
            lots[symbol].append([row.shares, day, amount])
        else:  # SELL: FIFO 配对
            remaining = float(row.shares)
            sell_amount = amount
            cost = 0.0
            while remaining > 1e-9 and lots[symbol]:
                lot = lots[symbol][0]
                lot_shares, buy_day, lot_amount = lot
                used = min(remaining, lot_shares)
                days = (day - buy_day).days
                hold_days[symbol].append(days)
                if mode == "A":
                    cost += sell_amount * (used / row.shares) * tier(feed.redeem_a, days)
                else:
                    cost += sell_amount * (used / row.shares) * tier(feed.redeem_c, days)
                lot[0] -= used
                lot[2] -= lot_amount * (used / lot_shares)
                remaining -= used
                if lot[0] <= 1e-9:
                    lots[symbol].popleft()
        total += cost
        cashflow[day] += cost

    # C 类销售服务费：按日 × 当日持仓市值（用权重×净值近似），年均摊到每日
    if mode == "C":
        pass  # 在下方按净值曲线逐日计提（需要 equity），单独处理

    return total, dict(hold_days), pd.Series(cashflow)


def service_fee_series(weights: pd.DataFrame, equity: pd.Series) -> pd.Series:
    """C 类销售服务费：每日 = Σ 持仓市值 × 年费率 / 252（按交易日计提）。"""
    out = pd.Series(0.0, index=equity.index)
    # weights 的索引是字符串日期，equity 是 DatetimeIndex，先对齐再相乘
    w_df = weights.copy()
    w_df.index = pd.to_datetime(w_df.index)
    w_df = w_df.reindex(equity.index).fillna(0.0)
    for symbol, feed in FEES.items():
        if symbol not in w_df.columns:
            continue
        w = w_df[symbol].astype(float)
        out += w * equity * feed.service_c / 252.0
    return out


def adjusted_equity(equity: pd.Series, venue_cf: pd.Series, target_cf: pd.Series,
                    service: pd.Series | None) -> pd.Series:
    """把场外费用与场内费用的差额从净值中扣除。"""
    diff = (target_cf - venue_cf).reindex(equity.index).fillna(0.0)
    if service is not None:
        diff = diff + service.reindex(equity.index).fillna(0.0)
    return equity - diff.cumsum()


def summarise(result, cfg, adj: pd.Series, mode: str) -> dict:
    metrics = compute_metrics(adj, result.weights, result.trades, cfg)
    return {
        "v2": metrics["scorecard_v4"]["total"],
        "v3": metrics["scorecard_v4"]["total"],
        "cagr": round(100 * metrics["cagr"], 3),
        "mdd": round(100 * metrics["max_drawdown"], 3),
        "final_equity": metrics["final_equity"],
    }


def breakeven_table() -> pd.DataFrame:
    """A/C 临界持有期：A 总成本 = C 总成本（单笔买入，只算一次申赎）。"""
    rows = []
    for symbol, feed in FEES.items():
        sub_a = feed.sub_fee_list * feed.sub_discount
        for days in (7, 15, 30, 60, 90, 120, 180, 270, 365, 540, 730):
            a_cost = (sub_a + tier(feed.redeem_a, days)) * 10000
            c_cost = (tier(feed.redeem_c, days) + feed.service_c * days / 365) * 10000
            rows.append(dict(symbol=symbol, name=feed.name, days=days,
                             a_fee_yuan=round(a_cost, 2), c_fee_yuan=round(c_cost, 2),
                             cheaper="A" if a_cost <= c_cost else "C"))
    return pd.DataFrame(rows)


def main() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    rows, hold_rows, nav = [], [], {}

    for key, label, universe, preset, bond in COMBOS:
        cfg, result, _, status = m.run(preset, universe, bond=bond)
        if result is None:
            print(f"FAILED {key}: {status}")
            continue
        trades = result.trades
        equity = result.equity

        venue_fee, venue_hold, venue_cf = fee_cost(trades, cfg, "venue")
        a_fee, a_hold, a_cf = fee_cost(trades, cfg, "A")
        c_fee, c_hold, c_cf = fee_cost(trades, cfg, "C")
        service = service_fee_series(result.weights, equity) if not trades.empty else pd.Series(0.0, index=equity.index)
        service_total = float(service.sum())

        adj_a = adjusted_equity(equity, venue_cf, a_cf, None)
        adj_c = adjusted_equity(equity, venue_cf, c_cf, service)

        base_sum = summarise(result, cfg, equity, "venue")
        a_sum = summarise(result, cfg, adj_a, "A")
        c_sum = summarise(result, cfg, adj_c, "C")

        # 每标的持有天数汇总（用 A 配对的 hold，A/C 共用同一 FIFO）
        for symbol, days in a_hold.items():
            arr = np.array(days)
            hold_rows.append(dict(
                strategy=key, symbol=symbol, sells=len(arr),
                median_days=int(np.median(arr)), p90_days=int(np.percentile(arr, 90)),
                pct_lt7=round(100 * (arr < 7).mean(), 1),
                pct_lt30=round(100 * (arr < 30).mean(), 1),
                pct_ge365=round(100 * (arr >= 365).mean(), 1),
            ))

        years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1e-9)
        rows.append(dict(
            key=key, label=label, preset=preset, days=len(equity), years=round(years, 2),
            turnover_pct=round(100 * result.metrics["annual_turnover"], 0),
            venue_fee=round(venue_fee, 0), venue_fee_yr=round(venue_fee / years, 0),
            a_fee=round(a_fee, 0), a_fee_yr=round(a_fee / years, 0),
            c_fee=round(c_fee + service_total, 0), c_send_yr=round((c_fee + service_total) / years, 0),
            c_service_total=round(service_total, 0),
            venue_v2=base_sum["v2"], a_v2=a_sum["v2"], c_v2=c_sum["v2"],
            venue_v3=base_sum["v3"], a_v3=a_sum["v3"], c_v3=c_sum["v3"],
            venue_cagr=base_sum["cagr"], a_cagr=a_sum["cagr"], c_cagr=c_sum["cagr"],
            winner_v2="A" if a_sum["v2"] >= c_sum["v2"] else "C",
        ))
        nav[key] = {
            "label": label,
            "dates": [str(d.date()) for d in equity.index],
            "venue": [round(float(v), 4) for v in equity.values],
            "A": [round(float(v), 4) for v in adj_a.values],
            "C": [round(float(v), 4) for v in adj_c.values],
        }
        print(f"{key:16s} 换手{rows[-1]['turnover_pct']:5.0f}%  "
              f"场内{venue_fee/years:7.0f}/年 A{a_fee/years:7.0f}/年 "
              f"C{(c_fee+service_total)/years:7.0f}/年  "
              f"v2 {base_sum['v2']:.2f}/{a_sum['v2']:.2f}/{c_sum['v2']:.2f}  "
              f"胜 {rows[-1]['winner_v2']}")

    pd.DataFrame(rows).to_csv(FOLDER / "offmarket_fee_table.csv", index=False)
    pd.DataFrame(hold_rows).to_csv(FOLDER / "offmarket_holdings.csv", index=False)
    breakeven_table().to_csv(FOLDER / "offmarket_breakeven.csv", index=False)
    (FOLDER / "offmarket_nav.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf8")
    print(f"\nWrote 4 files to {FOLDER}")


if __name__ == "__main__":
    main()
