"""5 日条件单（保守限价）研究：动量未结束时用限价单替代次日开盘市价单。

用户想法：
- 调仓要买入、且指标显示下跌动能未结束：不直接市价买，挂一个比参考价稍低的
  限价买单，有效期 5 个交易日；
- 调仓要卖出、且指标显示上涨动能未结束：挂一个比参考价稍高的限价卖单，有效期 5 天。
- 未成交时两种处理：到期作废（expire）或第 6 个交易日开盘转市价（market）。

实现用 `run_backtest(..., research_conditional_orders=..., high=..., low=...)`：
信号日收盘定目标，原执行日开盘拦住该标的的市价单，按参考价（信号日收盘或
执行日开盘）× (1∓offset) 生成限价单；之后逐日按开盘/最高/最低判断是否触价成交。
只读研究脚本，不改生产默认预设。

用法：
  .venv/Scripts/python.exe research/comparisons/compare_conditional_orders.py --scenario main
结果写到 `out/research/conditional_orders/`（被 .gitignore 忽略）。
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import replace
from pathlib import Path

import pandas as pd

from compare_downtrend_delay import build_features
from ivw.backtest import (
    _signal_dates,
    _snapshot_frames,
    _target_weights,
    load_backtest_config,
    run_backtest,
    with_preset,
)
from ivw.evidence import mean_ci, paired_monthly_difference

ROOT = Path(__file__).resolve().parents[2]
PRESET = "guard-4-515450-erp"
START = pd.Timestamp("2021-01-04")
END = pd.Timestamp("2026-11-30")
VALID = 5
OUT_DIR = ROOT / "out/research/conditional_orders"


def momentum_rules() -> tuple[dict[str, object], dict[str, object]]:
    buy = {
        "all": lambda r: True,
        "ret1<0": lambda r: r["ret1"] < 0,
        "ret5<0": lambda r: r["ret5"] < 0,
        "ret5<0 & ret20<0": lambda r: (r["ret5"] < 0) and (r["ret20"] < 0),
        "ret20<0": lambda r: r["ret20"] < 0,
        "macd_bar<0": lambda r: r["bar"] < 0,
        "macd_bar<0 & falling": lambda r: (r["bar"] < 0) and (r["bar"] < r["bar_prev"]),
        "macd_dead_below0": lambda r: (r["dif"] < r["dea"]) and (r["dif"] < 0),
        "rsi6<50 & falling": lambda r: (r["rsi6"] < 50) and (r["rsi6"] < r["rsi6_prev3"]),
        "rsi14<50 & falling": lambda r: (r["rsi14"] < 50) and (r["rsi14"] < r["rsi14_prev3"]),
        "K<50 & falling": lambda r: (r["K"] < 50) and (r["K"] < r["K_prev"]),
        "close<ma20 & ma20 falling": lambda r: (r["c_ma20"] < 0) and (r["ma20_slope5"] < 0),
        "close<ma20<ma60": lambda r: (r["c_ma20"] < 0) and (r["c_ma60"] < 0),
    }
    sell = {
        "all": lambda r: True,
        "ret1>0": lambda r: r["ret1"] > 0,
        "ret5>0": lambda r: r["ret5"] > 0,
        "ret5>0 & ret20>0": lambda r: (r["ret5"] > 0) and (r["ret20"] > 0),
        "ret20>0": lambda r: r["ret20"] > 0,
        "macd_bar>0": lambda r: r["bar"] > 0,
        "macd_bar>0 & rising": lambda r: (r["bar"] > 0) and (r["bar"] > r["bar_prev"]),
        "macd_bull_above0": lambda r: (r["dif"] > r["dea"]) and (r["dif"] > 0),
        "rsi6>50 & rising": lambda r: (r["rsi6"] > 50) and (r["rsi6"] > r["rsi6_prev3"]),
        "rsi14>50 & rising": lambda r: (r["rsi14"] > 50) and (r["rsi14"] > r["rsi14_prev3"]),
        "K>50 & rising": lambda r: (r["K"] > 50) and (r["K"] > r["K_prev"]),
        "close>ma20 & ma20 rising": lambda r: (r["c_ma20"] > 0) and (r["ma20_slope5"] > 0),
        "close>ma20>ma60": lambda r: (r["c_ma20"] > 0) and (r["c_ma60"] > 0),
    }
    return buy, sell


def add_momentum_features(features: dict[str, pd.DataFrame], bars: pd.DataFrame) -> None:
    for symbol, f in features.items():
        raw = bars.loc[bars["symbol"] == symbol].sort_values("date").set_index("date")
        f["close"] = raw["close_tr"].to_numpy(float)
        f["bar_prev"] = f["bar"].shift(1)
        f["rsi6_prev3"] = f["rsi6"].shift(3)
        f["rsi14_prev3"] = f["rsi14"].shift(3)
        f["K_prev"] = f["K"].shift(1)


def make_specs(features, signals, rule_fn, side: str, offset: float, reference: str,
               fallback: str, symbols, valid: int = VALID) -> dict[pd.Timestamp, dict[str, dict]]:
    out: dict[pd.Timestamp, dict[str, dict]] = {}
    for signal in signals:
        if signal < START:
            continue
        specs = {}
        for symbol in symbols:
            if rule_fn(features[symbol].loc[signal]):
                specs[symbol] = {
                    "side": side, "offset": offset, "valid": valid,
                    "reference": reference, "fallback": fallback,
                }
        if specs:
            out[signal] = specs
    return out


def evaluate(cfg, close, high, low, op, actions, fingerprint, targets, specs, base_equity, row):
    result = run_backtest(cfg, close, op, actions, fingerprint,
                          research_targets=targets.__getitem__,
                          research_conditional_orders=specs or None,
                          high=high, low=low)
    m = result.metrics
    row = {**row, "v4": m["scorecard_v4"]["total"], "cagr": m["cagr"],
           "max_drawdown": m["max_drawdown"], "sharpe": m["sharpe"],
           "turnover": m["annual_turnover"], "trades": int(len(result.trades)),
           "fees": round(float(result.trades["fee"].sum()), 2) if not result.trades.empty else 0.0,
           "final_equity": m["final_equity"],
           "annual_returns": {str(x["year"]): x["return"] for x in m["annual_returns"]},
           "equity": result.equity}
    diff = paired_monthly_difference(result.equity, base_equity)
    ci = mean_ci(diff.to_numpy(), lag=2)
    lo, hi = ci["ci"] if ci["ci"] else (float("nan"), float("nan"))
    row["monthly_mean_pp"] = None if ci["mean"] is None else round(ci["mean"] * 100, 4)
    row["monthly_ci_lo_pp"] = round(lo * 100, 4)
    row["monthly_ci_hi_pp"] = round(hi * 100, 4)
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=["main", "stress", "small", "all"], default="main")
    parser.add_argument("--scope", choices=["buy", "sell", "both", "all"], default="all")
    args = parser.parse_args()
    scenarios = ["main", "stress", "small"] if args.scenario == "all" else [args.scenario]

    base = with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False), ROOT, PRESET, execute="next_open")
    close, op, actions, fingerprint = _snapshot_frames(ROOT / "data/snapshot/latest")
    bars = pd.read_csv(ROOT / "data/snapshot/latest/bars.csv", parse_dates=["date"], dtype={"symbol": str})
    high = bars.pivot(index="date", columns="symbol", values="high").sort_index()
    low = bars.pivot(index="date", columns="symbol", values="low").sort_index()
    features = build_features(bars)
    add_momentum_features(features, bars)
    signals = _signal_dates(replace(base, start=START, end=END), close.index)
    targets = {s: _target_weights(base, close, actions, s) for s in signals}
    symbols = tuple(base.universe)
    buy_rules, sell_rules = momentum_rules()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    offsets = (0.002, 0.005, 0.010)
    references = ("signal_close", "open")
    fallbacks = ("expire", "market")

    for scenario in scenarios:
        cfg = replace(base, start=START, end=END)
        if scenario == "stress":
            cfg = replace(cfg, initial_cash=100_000, slippage_bps=10.0)
        elif scenario == "small":
            cfg = replace(cfg, initial_cash=50_000)
        base_result = run_backtest(cfg, close, op, actions, fingerprint, research_targets=targets.__getitem__)
        bm = base_result.metrics
        ref = {"v4": bm["scorecard_v4"]["total"], "cagr": bm["cagr"],
               "max_drawdown": bm["max_drawdown"], "turnover": bm["annual_turnover"],
               "final_equity": bm["final_equity"]}
        print(f"=== {scenario} base: v4={ref['v4']:.2f} cagr={ref['cagr']*100:.2f}% "
              f"dd={ref['max_drawdown']*100:.2f}% final={ref['final_equity']:.0f} ===", flush=True)
        rows = []
        scopes = []
        if args.scope in ("buy", "all"):
            scopes.append(("buy", buy_rules, "BUY"))
        if args.scope in ("sell", "all"):
            scopes.append(("sell", sell_rules, "SELL"))
        for scope, rules, side in scopes:
            for rule_name, rule_fn in rules.items():
                for offset in offsets:
                    for reference in references:
                        for fallback in fallbacks:
                            specs = make_specs(features, signals, rule_fn, side, offset, reference,
                                               fallback, symbols)
                            row = evaluate(cfg, close, high, low, op, actions, fingerprint, targets,
                                           specs, base_result.equity,
                                           {"scenario": scenario, "scope": scope, "rule": rule_name,
                                            "offset": offset, "reference": reference,
                                            "fallback": fallback, "valid": VALID,
                                            "signals": len(specs)})
                            rows.append(row)
                best = max((r for r in rows if r["rule"] == rule_name),
                           key=lambda r: (r["v4"] or -1e9))
                print(f"  {scope} {rule_name:<24} best off={best['offset']*100:.1f}% "
                      f"{best['reference']}/{best['fallback']} v4={best['v4']:.2f} "
                      f"dv4={best['v4'] - ref['v4']:+.2f} cagr={best['cagr']*100:.2f}% "
                      f"signals={best['signals']}", flush=True)
        fields = ["scenario", "scope", "rule", "offset", "reference", "fallback", "valid",
                  "signals", "v4", "cagr", "max_drawdown", "sharpe", "turnover", "trades",
                  "fees", "final_equity", "dv4", "dcagr_pp", "ddd_pp", "dturnover_pp",
                  "d_final_equity", "monthly_mean_pp", "monthly_ci_lo_pp", "monthly_ci_hi_pp"]
        path = OUT_DIR / f"grid_{scenario}_{args.scope}.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({
                    **{k: r[k] for k in fields[:16]},
                    "dv4": None if (r["v4"] is None or ref["v4"] is None) else round(r["v4"] - ref["v4"], 2),
                    "dcagr_pp": round((r["cagr"] - ref["cagr"]) * 100, 3),
                    "ddd_pp": round((r["max_drawdown"] - ref["max_drawdown"]) * 100, 3),
                    "dturnover_pp": round((r["turnover"] - ref["turnover"]) * 100, 2),
                    "d_final_equity": round(r["final_equity"] - ref["final_equity"], 2),
                    "monthly_mean_pp": r["monthly_mean_pp"],
                    "monthly_ci_lo_pp": r["monthly_ci_lo_pp"],
                    "monthly_ci_hi_pp": r["monthly_ci_hi_pp"],
                })
        (OUT_DIR / f"grid_{scenario}_{args.scope}_annual.json").write_text(
            json.dumps({f"{r['scope']}|{r['rule']}|{r['offset']}|{r['reference']}|{r['fallback']}": r["annual_returns"]
                        for r in rows}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
