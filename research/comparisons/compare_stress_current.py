"""当前默认组合的极端情景压力测试（只读研究脚本）。

沿用 `docs/CANDIDATES.md` §压力测试的五组假设冲击，但把标的换成当前默认
`guard-4-515450-erp`（511270 / 515450 / 518880 / 513100），逐日套用主样本
2021-01-04..2026-11-30 每个收盘后的**实际持仓权重**，记录最差单日损失与日期，
并与平时最大回撤、历史真实最差单日、防守触发阈值对比。

冲击假设（依次为 债 / 红利 / 黄金 / 纳指，单位 %）：
- 股市重挫：+3 / -30 / +5 / -40
- 利率冲击：-12 / -15 / -20 / -25
- 同步抛售：-8 / -25 / -20 / -35
- 商品逆转：0 / -5 / -25 / -5
- 仅纳指跌 15%：0 / 0 / 0 / -15

冲击期间不调仓、现金不变；不模拟跌停、流动性挤兑与恢复路径。
用法：`.venv/Scripts/python.exe research/comparisons/compare_stress_current.py`
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd

from ivw.backtest import _snapshot_frames, load_backtest_config, run_backtest, with_preset
from ivw.data import prepare_market_data

ROOT = Path(__file__).resolve().parents[2]
START, END = pd.Timestamp("2021-01-04"), pd.Timestamp("2026-11-30")

SCENARIOS = {
    "股市重挫": [3.0, -30.0, 5.0, -40.0],
    "利率冲击": [-12.0, -15.0, -20.0, -25.0],
    "同步抛售": [-8.0, -25.0, -20.0, -35.0],
    "商品逆转": [0.0, -5.0, -25.0, -5.0],
    "仅纳指跌 15%": [0.0, 0.0, 0.0, -15.0],
}


def main() -> None:
    close, op, actions, fp = _snapshot_frames(ROOT / "data/snapshot/latest")
    cfg = replace(with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                              ROOT, "guard-4-515450-erp", execute="next_open"), start=START, end=END)
    res = run_backtest(cfg, close, op, actions, fp)
    w = res.weights
    w.index = pd.to_datetime(w.index)
    syms = list(cfg.universe)

    m = res.metrics
    print("=== 当前默认 guard-4-515450-erp 平时成绩（2021-01-04..2026-11-30）===")
    print(f"v4 {m['scorecard_v4']['total']:.2f} / 年化 {m['cagr']*100:.2f}% / "
          f"最大回撤 {m['max_drawdown']*100:.2f}% / 最差 1% 日均 "
          f"{m['scorecard_v4']['values']['es_1']*100:.3f}% / "
          f"实际最差单日 {res.equity.pct_change().min()*100:.2f}%")
    print("期末权重: " + ", ".join(f"{k} {w.iloc[-1][k]*100:.1f}%" for k in syms + ["CASH"]))

    print("\n=== 假设冲击（逐日套用历史实际仓位，冲击期间不调仓）===")
    print(f"{'情景':<14} {'最差单日':>9} {'发生日':>12} {'当时风险仓':>10} "
          f"{'期末仓位损失':>12} {'平均仓位损失':>12} {'纳指换现金后最差':>16}")
    for name, vals in SCENARIOS.items():
        s = pd.Series(dict(zip(syms, [v / 100.0 for v in vals])))
        loss = (w[syms] * s).sum(axis=1)
        worst_day = loss.idxmin()
        w_worst = w.loc[worst_day]
        risky = float(w_worst[syms].sum())
        end_loss = float((w.iloc[-1][syms] * s).sum())
        avg_loss = float((w[syms].mean() * s).sum())
        # 若纳指腿因溢价/限购为空仓（换现金），同一情景下的最差单日损失
        w_no_nasdaq = w[syms].copy()
        w_no_nasdaq["513100"] = 0.0
        worst_no_nasdaq = float((w_no_nasdaq * s).sum(axis=1).min())
        print(f"{name:<14} {loss.min()*100:>8.2f}% {str(worst_day.date()):>12} "
              f"{risky*100:>9.1f}% {end_loss*100:>11.2f}% {avg_loss*100:>11.2f}% "
              f"{worst_no_nasdaq*100:>15.2f}%")

    # 真实历史中的共跌日
    daily = prepare_market_data(close, actions, syms, END).total_return.pct_change().dropna()
    daily = daily.loc[START:END]
    risky3 = ["515450", "518880", "513100"]
    print("\n=== 真实历史共跌日（非债三只同时收跌，按当日实际权重估算）===")
    all_down = daily[(daily[risky3] < 0).all(axis=1)]
    w_aligned = w[syms].reindex(all_down.index)
    est = (w_aligned * daily[syms]).sum(axis=1)
    worst = est.idxmin()
    print(f"非债三只同跌天数 {len(all_down)} / {len(daily)}；按当日权重最差日 {worst.date()} "
          f"估算损失 {est.min()*100:.2f}%（当日各标的：" +
          ", ".join(f"{k} {daily.loc[worst, k]*100:.2f}%" for k in syms) + "）")
    both = daily[(daily[syms] < 0).all(axis=1)]
    if len(both):
        eq_least = float(daily.loc[both.index, syms].sum(axis=1).min() / 4 * 100)
        print(f"四只全部收跌天数 {len(both)} / {len(daily)}；等权最差单日 {eq_least:.2f}%")
    else:
        print(f"四只全部收跌天数 0 / {len(daily)}")

    # 防守触发：用生产 _hot 口径检查主样本所有信号日
    signals = pd.DatetimeIndex(pd.to_datetime(res.trades["signal_date"].unique()))
    total = prepare_market_data(close, actions, syms, END).total_return.drop(columns=["511270"])
    hot_vals = []
    for day in signals:
        d = total.loc[:day].pct_change().dropna()
        hot_vals.append((day, (d.tail(60).std() / d.tail(120).std()).mean()))
    hot_series = pd.Series(dict(hot_vals)).sort_index()
    print("\n=== 高波动防守条件（60/120 波动比均值 > 1.2）===")
    print(f"主样本 {len(hot_series)} 个信号日：触发 {int((hot_series > 1.2).sum())} 次，"
          f"最高值 {hot_series.max():.3f}（{hot_series.idxmax().date()}）")
    # 同步抛售冲击落在最后一日后，波动比升到多少
    d = prepare_market_data(close, actions, syms, END).total_return.drop(columns=["511270"]).pct_change().dropna()
    stressed = d.copy()
    for sym, val in zip(syms, SCENARIOS["同步抛售"]):
        if sym != "511270":
            stressed.loc[stressed.index[-1], sym] += val / 100.0
    print(f"若在最后一日叠加「同步抛售」冲击，波动比升至 "
          f"{(stressed.tail(60).std() / stressed.tail(120).std()).mean():.3f} "
          f"（{'触发防守' if (stressed.tail(60).std() / stressed.tail(120).std()).mean() > 1.2 else '仍未触发'}）")


if __name__ == "__main__":
    main()
