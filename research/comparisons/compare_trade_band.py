"""「少折腾」值不值：月度调仓缓冲带的成本与收益账（只读研究脚本）。

问题：默认 `guard-4-515450-erp` 每月把权重调到新目标，小额偏离也要付整手和
最低 5 元手续费。若允许「偏离不到一点点就先不动」，能省下多少交易与费用，
又要付出多少收益或风险代价？

两种机制，中心都是**当前实际持仓漂移后的权重**（用上期目标按收盘价推算，而非
上期目标本身），不改生产代码、不读个人持仓：
- band: 风险资产每只最多向新目标移动 ±δ，现金自动补齐且不低于执行底线；
- skip: 若新目标与漂移权重的最大偏离小于 δ、且现金未破底线，整月不调仓。

实现用 `run_backtest(research_targets=...)` 注入目标权重，与 `observe.py` 同口径。
主样本对齐 README：1600 日快照、2021-01-04..2026-11-30、100 万、月末信号次日
开盘、5bps 最低 5 元、100 份整手、现金年化 1.5%。另支持压力(10万+10bp)与
小资金(5万)复核。

用法：`.venv/Scripts/python.exe research/comparisons/compare_trade_band.py [--scenario main|stress|small|all]`
结果写到 `out/research/trade_band/`（被 .gitignore 忽略），不提交。
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from ivw.backtest import (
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

VARIANTS: list[tuple[str, str, float | None, float | None]] = [
    ("base", "none", None, None),
    ("band01", "band", 0.01, None),
    ("band02", "band", 0.02, None),
    ("band03", "band", 0.03, None),
    ("band04", "band", 0.04, None),
    ("band05", "band", 0.05, None),
    ("band08", "band", 0.08, None),
    ("skip02", "skip", None, 0.02),
    ("skip03", "skip", None, 0.03),
    ("skip05", "skip", None, 0.05),
    ("skip07", "skip", None, 0.07),
    ("skip10", "skip", None, 0.10),
    ("band02+skip03", "band_skip", 0.02, 0.03),
    ("band03+skip05", "band_skip", 0.03, 0.05),
]


def _clip_weights(target: dict[str, float], anchor: dict[str, float],
                  band: float, cash_floor: float) -> dict[str, float]:
    """风险资产每只相对当前漂移权重最多移动 band；现金补齐且不低于执行底线。"""
    keys = [k for k in target if k != "CASH"]
    arr = np.array([target[k] for k in keys], dtype=float)
    p = np.array([anchor[k] for k in keys], dtype=float)
    w = np.clip(arr, p - band, p + band)
    cap = 1.0 - cash_floor
    total = float(w.sum())
    if total > cap:
        w *= cap / total
    return {**{k: float(v) for k, v in zip(keys, w)}, "CASH": 1.0 - float(w.sum())}


def make_targets(
    config,
    close: pd.DataFrame,
    actions: pd.DataFrame,
    mode: str,
    band: float | None,
    skip: float | None,
) -> tuple:
    """返回按信号日调用的目标回调与计数状态。"""
    keys = list(config.universe) + ["CASH"]
    state = {"prev_signal": None, "prev_target": None,
             "calls": 0, "moved": 0, "forced": 0}
    cash_floor = float(config.strategy.min_cash_ratio)

    def callback(signal: pd.Timestamp) -> dict[str, float]:
        raw = _target_weights(config, close, actions, signal)
        state["calls"] += 1
        prev_signal, prev_target = state["prev_signal"], state["prev_target"]
        if prev_target is None:
            state["prev_signal"], state["prev_target"] = signal, raw
            state["moved"] += 1
            return raw
        # 用上期目标按信号日收盘价推算到本期的被动漂移权重
        s0, s1 = prev_signal, signal
        syms = list(config.universe)
        ratio = close.loc[s1, syms] / close.loc[s0, syms]
        drifted = {k: float(prev_target[k]) * float(ratio[k]) for k in config.universe}
        gross = sum(drifted.values())
        # 权益 = 上期风险市值按涨幅放大 + 上期现金（忽略期间分红与整手误差）
        prev_risk_value = 1.0 - prev_target["CASH"]
        equity_now = prev_risk_value * gross + prev_target["CASH"]
        anchor = {**{k: drifted[k] * prev_risk_value / equity_now for k in config.universe},
                  "CASH": prev_target["CASH"] / equity_now}

        drift = max(abs(raw[k] - anchor[k]) for k in keys)
        cash_safe = anchor["CASH"] >= cash_floor + 0.005
        cap_safe = max(anchor[k] for k in config.universe) <= 0.45 + 1e-6
        safe = cash_safe and cap_safe
        if mode == "skip":
            if drift < (skip or 0.0) and safe:
                out = anchor
            else:
                out = raw
                if not safe:
                    state["forced"] += 1
        elif mode == "band":
            out = _clip_weights(raw, anchor, band or 0.0, cash_floor)
        elif mode == "band_skip":
            if drift < (skip or 0.0) and safe:
                out = anchor
            else:
                out = _clip_weights(raw, anchor, band or 0.0, cash_floor)
                if not safe:
                    state["forced"] += 1
        else:
            out = raw
        if any(abs(out[k] - anchor[k]) > 0.002 for k in keys):
            state["moved"] += 1
        state["prev_signal"], state["prev_target"] = signal, out
        return out

    return callback, state


def scenario_config(base, scenario: str):
    cfg = replace(base, start=START, end=END)
    if scenario == "stress":
        return replace(cfg, initial_cash=100_000, slippage_bps=10.0)
    if scenario == "small":
        return replace(cfg, initial_cash=50_000)
    return cfg


def evaluate(close, op, actions, fingerprint, base, scenario: str,
             name: str, mode: str, band: float | None, skip: float | None) -> dict:
    cfg = scenario_config(base, scenario)
    targets, state = make_targets(cfg, close, actions, mode, band, skip)
    result = run_backtest(cfg, close, op, actions, fingerprint, research_targets=targets)
    m = result.metrics
    trades = result.trades
    return {
        "scenario": scenario,
        "variant": name,
        "mode": mode,
        "band": band,
        "skip": skip,
        "v4": m["scorecard_v4"]["total"],
        "cagr": m["cagr"],
        "max_drawdown": m["max_drawdown"],
        "sharpe": m["sharpe"],
        "turnover": m["annual_turnover"],
        "risky": m["average_risky_exposure"],
        "trades": int(len(trades)),
        "fees": round(float(trades["fee"].sum()), 2) if not trades.empty else 0.0,
        "traded_amount": round(float(trades["amount"].sum()), 2) if not trades.empty else 0.0,
        "final_equity": m["final_equity"],
        "active_signals": state["moved"],
        "forced": state["forced"],
        "signals": state["calls"],
        "annual_returns": {str(item["year"]): item["return"] for item in m["annual_returns"]},
        "equity": result.equity,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=["main", "stress", "small", "all"], default="all")
    args = parser.parse_args()
    scenarios = ["main", "stress", "small"] if args.scenario == "all" else [args.scenario]

    base = with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                       ROOT, PRESET, execute="next_open")
    close, op, actions, fingerprint = _snapshot_frames(ROOT / "data/snapshot/latest")

    out_dir = ROOT / "out/research/trade_band"
    out_dir.mkdir(parents=True, exist_ok=True)

    for scenario in scenarios:
        rows = [evaluate(close, op, actions, fingerprint, base, scenario, *v) for v in VARIANTS]
        ref = next(r for r in rows if r["variant"] == "base")
        fields = ["scenario", "variant", "mode", "band", "skip", "v4", "cagr", "max_drawdown",
                  "sharpe", "turnover", "risky", "trades", "fees", "traded_amount", "final_equity",
                  "active_signals", "forced", "signals", "dv4", "dcagr_pp", "dturnover_pp",
                  "trades_saved_pct", "fees_saved", "monthly_mean_pp", "monthly_ci_lo_pp",
                  "monthly_ci_hi_pp"]
        path = out_dir / f"{scenario}.csv"
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                diff = paired_monthly_difference(r["equity"], ref["equity"])
                ci = mean_ci(diff.to_numpy(), lag=2)
                lo, hi = ci["ci"] if ci["ci"] else (float("nan"), float("nan"))
                writer.writerow({
                    **{k: r[k] for k in fields[:18]},
                    "dv4": None if (r["v4"] is None or ref["v4"] is None) else round(r["v4"] - ref["v4"], 2),
                    "dcagr_pp": round((r["cagr"] - ref["cagr"]) * 100, 3),
                    "dturnover_pp": round((r["turnover"] - ref["turnover"]) * 100, 2),
                    "trades_saved_pct": round(1 - r["trades"] / ref["trades"], 4) if ref["trades"] else None,
                    "fees_saved": round(ref["fees"] - r["fees"], 2),
                    "monthly_mean_pp": None if ci["mean"] is None else round(ci["mean"] * 100, 4),
                    "monthly_ci_lo_pp": round(lo * 100, 4),
                    "monthly_ci_hi_pp": round(hi * 100, 4),
                })
        by_year = {r["variant"]: r["annual_returns"] for r in rows}
        (out_dir / f"{scenario}_annual.json").write_text(
            json.dumps(by_year, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"=== {scenario} (base: v4={ref['v4']}, cagr={ref['cagr']*100:.2f}%, "
              f"dd={ref['max_drawdown']*100:.2f}%, turn={ref['turnover']*100:.1f}%, "
              f"trades={ref['trades']}, fees={ref['fees']:.0f}) ===")
        print(f"{'variant':<15} {'v4':>6} {'cagr':>7} {'dd':>7} {'turn%':>7} {'trades':>6} "
              f"{'fees':>8} {'dV4':>6} {'dTurn':>7} {'saved%':>7} {'mDiff':>8} {'CI95':>18}")
        for r in rows:
            diff = paired_monthly_difference(r["equity"], ref["equity"])
            ci = mean_ci(diff.to_numpy(), lag=2)
            lo, hi = ci["ci"] if ci["ci"] else (float("nan"), float("nan"))
            dv4 = "-" if (r["v4"] is None or ref["v4"] is None) else f"{r['v4'] - ref['v4']:+.2f}"
            saved = 1 - r["trades"] / ref["trades"] if ref["trades"] else 0.0
            mm = f"{ci['mean'] * 100:+.3f}" if ci["mean"] is not None else "-"
            print(f"{r['variant']:<15} {r['v4']:>6.2f} {r['cagr'] * 100:>6.2f}% "
                  f"{r['max_drawdown'] * 100:>6.2f}% {r['turnover'] * 100:>6.1f} "
                  f"{r['trades']:>6} {r['fees']:>8.0f} {dv4:>6} "
                  f"{(r['turnover'] - ref['turnover']) * 100:>+6.1f} {saved * 100:>6.1f}% "
                  f"{mm:>8} [{lo * 100:+.3f},{hi * 100:+.3f}]")


if __name__ == "__main__":
    main()
