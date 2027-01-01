"""极端下跌趋势时延迟买入：只读研究脚本（不读个人持仓、不改生产规则）。

问题：默认 `guard-4-515450-erp` 每月末算目标权重，次日开盘调仓。若某资产当前
目标高于持仓（要买入），而最新量价数据显示它处在明显下跌趋势，先不买，等
k 个交易日再按原定目标权重的比例买入，能否避开「没跌到位」的一段？

趋势指标参考 `ashare-quant-lab` 的日线/周线 KDJ、MACD、MA、RSI、60 日新低、
60 日回撤 DD60 等定义，全部只用信号日及以前的数据；价格用快照里的总收益价
（`close_tr`，高开低按同一比例复权），避免除息把下跌信号算歪。所有规则统一
加一道 `DD60 <= -3%` 的幅度门槛，避免债券 0.5% 的小波动被技术指标误判为
「极端下跌」。

机制：`run_backtest(..., research_delayed_buys={signal: {symbol: k}})` 在原执行
日拦住该标的的买入、把资金留在现金，k 个交易日后按信号日定下的原目标权重
再买；卖出不受影响。延迟期间若价格反弹导致原目标低于持仓，则不追买。

用法：
  .venv/Scripts/python.exe research/comparisons/compare_downtrend_delay.py --scenario all
结果写到 `out/research/downtrend_delay/`（被 .gitignore 忽略，不提交）。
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
    _signal_dates,
    _snapshot_frames,
    _target_weights,
    load_backtest_config,
    run_backtest,
    with_preset,
)
from ivw.calendar import next_session
from ivw.evidence import mean_ci, paired_monthly_difference

ROOT = Path(__file__).resolve().parents[2]
PRESET = "guard-4-515450-erp"
START = pd.Timestamp("2021-01-04")
END = pd.Timestamp("2026-11-30")
BOND = "511270"
DELAY_DAYS = (1, 2, 3, 5, 7, 10)
OUT_DIR = ROOT / "out/research/downtrend_delay"


# ---------------------------------------------------------------------------
# 指标（全部 PIT：只用信号日及以前的 bar）
# ---------------------------------------------------------------------------

def kdj_arrays(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 9):
    """参考 ashare-quant-lab em_indicators.kdj_arrays：中文 SMA(X,3,1)，K=D=50 起步。"""
    h = pd.Series(np.asarray(high, dtype=float))
    lo = pd.Series(np.asarray(low, dtype=float))
    c = pd.Series(np.asarray(close, dtype=float))
    hh = h.rolling(n, min_periods=n).max()
    ll = lo.rolling(n, min_periods=n).min()
    denom = hh - ll
    rsv = np.where((denom > 0) & np.isfinite(denom), (c - ll) / denom.where(denom > 0, 1.0) * 100.0, np.nan)
    rsv_ff = pd.Series(rsv).ffill().fillna(50.0)
    k = rsv_ff.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    d = k.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    j = 3.0 * k - 2.0 * d
    return k.to_numpy(float), d.to_numpy(float), j.to_numpy(float)


def macd_arrays(close: np.ndarray):
    c = pd.Series(np.asarray(close, dtype=float))
    e12 = c.ewm(span=12, adjust=False).mean()
    e26 = c.ewm(span=26, adjust=False).mean()
    dif = e12 - e26
    dea = dif.ewm(span=9, adjust=False).mean()
    return dif.to_numpy(float), dea.to_numpy(float), 2.0 * (dif - dea).to_numpy(float)


def rsi_wilder(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def weekly_kdj_dyn(wkey: np.ndarray, adj_h: np.ndarray, adj_l: np.ndarray, adj_c: np.ndarray):
    """参考 em_indicators.weekly_feature_arrays_for_stock 的 W-DYN 周线 KDJ（含当周已走出的部分）。"""
    n = len(wkey)
    is_new = np.empty(n, dtype=bool)
    is_new[0] = True
    is_new[1:] = wkey[1:] != wkey[:-1]
    starts = np.flatnonzero(is_new)
    ends = np.append(starts[1:], n)
    n_w = len(starts)
    day_wi = np.repeat(np.arange(n_w, dtype=np.int64), ends - starts)
    w_h = np.maximum.reduceat(adj_h, starts)
    w_l = np.minimum.reduceat(adj_l, starts)
    w_c = adj_c[ends - 1]
    k_w, d_w, _ = kdj_arrays(w_h, w_l, w_c)
    h_dyn = pd.Series(adj_h).groupby(wkey, sort=False).cummax().to_numpy(float)
    l_dyn = pd.Series(adj_l).groupby(wkey, sort=False).cummin().to_numpy(float)
    prev8_hmax = pd.Series(w_h).rolling(8, min_periods=8).max().shift(1).to_numpy(float)
    prev8_lmin = pd.Series(w_l).rolling(8, min_periods=8).min().shift(1).to_numpy(float)
    idx_prev = np.maximum(day_wi - 1, 0)
    valid = day_wi >= 30
    hhv9 = np.maximum(h_dyn, prev8_hmax[day_wi])
    llv9 = np.minimum(l_dyn, prev8_lmin[day_wi])
    denom = hhv9 - llv9
    rsv_fb = np.nan_to_num(k_w, nan=50.0)[idx_prev]
    safe = np.where(denom > 0, denom, 1.0)
    rsv_dyn = np.where(np.isfinite(denom) & (denom > 0), (adj_c - llv9) / safe * 100.0, rsv_fb)
    k_dyn = (rsv_dyn + 2.0 * k_w[idx_prev]) / 3.0
    d_dyn = (k_dyn + 2.0 * d_w[idx_prev]) / 3.0
    j_dyn = 3.0 * k_dyn - 2.0 * d_dyn
    return np.where(valid, k_dyn, np.nan), np.where(valid, j_dyn, np.nan)


def build_features(bars: pd.DataFrame) -> dict[str, pd.DataFrame]:
    features: dict[str, pd.DataFrame] = {}
    for symbol, group in bars.groupby("symbol"):
        d = group.sort_values("date").set_index("date")
        factor = d["close_tr"] / d["close"]
        c = d["close_tr"].astype(float)
        h = (d["high"] * factor).astype(float)
        lo = (d["low"] * factor).astype(float)
        v = d["volume"].astype(float)
        f = pd.DataFrame(index=d.index)
        f["open_tr"] = (d["open"] * factor).astype(float)
        f["ret1"] = c.pct_change()
        for n in (5, 10, 20, 60):
            f[f"ret{n}"] = c.pct_change(n)
        for n in (5, 10, 20, 60, 120, 200):
            ma = c.rolling(n, min_periods=n).mean()
            f[f"ma{n}"] = ma
            f[f"c_ma{n}"] = c / ma - 1.0
        f["ma20_slope5"] = f["ma20"] / f["ma20"].shift(5) - 1.0
        f["ma60_slope10"] = f["ma60"] / f["ma60"].shift(10) - 1.0
        for n in (20, 60, 120):
            f[f"dd{n}"] = c / c.rolling(n, min_periods=n).max() - 1.0
            f[f"low{n}"] = (c <= c.rolling(n, min_periods=n).min()).astype(float)
        k, dd, j = kdj_arrays(h.to_numpy(), lo.to_numpy(), c.to_numpy())
        f["K"], f["D"], f["J"] = k, dd, j
        dif, dea, bar = macd_arrays(c.to_numpy())
        f["dif"], f["dea"], f["bar"] = dif, dea, bar
        f["bar_n"] = f["bar"] / c
        f["rsi6"] = rsi_wilder(c, 6)
        f["rsi14"] = rsi_wilder(c, 14)
        f["vr20"] = v / v.rolling(20, min_periods=20).mean()
        f["vr5"] = v / v.rolling(5, min_periods=5).mean()
        f["dn_vol"] = ((f["ret1"] < 0) & (f["vr20"] > 1.5)).astype(float)
        f["atr14"] = (h - lo).rolling(14, min_periods=14).mean() / c
        m20 = c.rolling(20, min_periods=20).mean()
        sd20 = c.rolling(20, min_periods=20).std()
        f["boll_pct"] = (c - (m20 - 2 * sd20)) / (4 * sd20)
        f["vol20"] = c.pct_change().rolling(20, min_periods=20).std() * np.sqrt(20)
        iso = f.index.isocalendar()
        wkey = (iso.year.to_numpy(np.int64) * 100 + iso.week.to_numpy(np.int64))
        wk, wj = weekly_kdj_dyn(wkey, h.to_numpy(), lo.to_numpy(), c.to_numpy())
        f["wK"], f["wJ"] = wk, wj
        features[str(symbol)] = f
    return features


# ---------------------------------------------------------------------------
# 规则：返回 bool；统一先过 DD60 <= -3% 的幅度门槛
# ---------------------------------------------------------------------------

def _composite_score(row: pd.Series) -> int:
    checks = [
        row["c_ma20"] < 0,
        row["c_ma60"] < 0,
        row["dd60"] <= -0.05,
        (row["dif"] < row["dea"]) and (row["dif"] < 0),
        (row["K"] < 25) or (row["J"] < 15),
        row["rsi6"] < 25,
        row["low60"] == 1,
        row["ma20_slope5"] < 0,
        row["dn_vol"] == 1,
    ]
    return int(sum(bool(x) for x in checks))


RULES: dict[str, tuple[str, object]] = {
    "dd60_5": ("DD60 <= -5%", lambda r: r["dd60"] <= -0.05),
    "dd60_8": ("DD60 <= -8%", lambda r: r["dd60"] <= -0.08),
    "dd60_10": ("DD60 <= -10%", lambda r: r["dd60"] <= -0.10),
    "dd60_12": ("DD60 <= -12%", lambda r: r["dd60"] <= -0.12),
    "low60": ("收盘创 60 日新低", lambda r: r["low60"] == 1),
    "below_ma200": ("收盘 < MA200", lambda r: r["c_ma200"] < 0),
    "below_ma200_3": ("收盘低于 MA200 3%", lambda r: r["c_ma200"] <= -0.03),
    "below_ma20_60": ("收盘 < MA20 且 < MA60", lambda r: (r["c_ma20"] < 0) and (r["c_ma60"] < 0)),
    "c_ma60_5": ("收盘低于 MA60 5%", lambda r: r["c_ma60"] <= -0.05),
    "ret20_5": ("20 日跌幅 >= 5%", lambda r: r["ret20"] <= -0.05),
    "ret20_8": ("20 日跌幅 >= 8%", lambda r: r["ret20"] <= -0.08),
    "ret20_10": ("20 日跌幅 >= 10%", lambda r: r["ret20"] <= -0.10),
    "kdj_low": ("日线 K<25 或 J<15", lambda r: (r["K"] < 25) or (r["J"] < 15)),
    "wkdj_oversold": ("周线 K<25 且 J<15", lambda r: (r["wK"] < 25) and (r["wJ"] < 15)),
    "rsi6_20": ("RSI6 < 20", lambda r: r["rsi6"] < 20),
    "rsi14_30": ("RSI14 < 30", lambda r: r["rsi14"] < 30),
    "macd_dead": ("MACD 死叉且 DIF<0", lambda r: (r["dif"] < r["dea"]) and (r["dif"] < 0)),
    "vol_down": ("放量下跌（量比>1.5）", lambda r: r["dn_vol"] == 1),
    "ma_down": ("收盘<MA20<MA60 且 MA20 下行", lambda r: (r["c_ma20"] < 0) and (r["c_ma60"] < 0) and (r["ma20_slope5"] < 0)),
    "composite3": ("综合分 >= 3", lambda r: _composite_score(r) >= 3),
    "composite4": ("综合分 >= 4", lambda r: _composite_score(r) >= 4),
    "composite5": ("综合分 >= 5", lambda r: _composite_score(r) >= 5),
    "extreme_low": ("20日跌>=6% 且 (60日新低或DD60<=-10%) 且 MACD 死叉",
                    lambda r: (r["ret20"] <= -0.06) and ((r["low60"] == 1) or (r["dd60"] <= -0.10))
                    and (r["dif"] < r["dea"]) and (r["dif"] < 0)),
    "extreme_dd_vol": ("DD60<=-10% 且 收盘<MA20 且 (放量下跌或量比>1.2)",
                       lambda r: (r["dd60"] <= -0.10) and (r["c_ma20"] < 0) and ((r["dn_vol"] == 1) or (r["vr20"] > 1.2))),
}


def rule_fires(row: pd.Series, name: str, gate: float = -0.03) -> bool:
    if not (row["dd60"] <= gate):
        return False
    return bool(RULES[name][1](row))


def delay_map_for_asset_rule(features, signals, rule: str, k: int,
                             symbols: tuple[str, ...], gate: float = -0.03) -> dict[pd.Timestamp, dict[str, int]]:
    out: dict[pd.Timestamp, dict[str, int]] = {}
    for signal in signals:
        if signal < START:
            continue
        hits = {}
        for symbol in symbols:
            row = features[symbol].loc[signal]
            if rule_fires(row, rule, gate):
                hits[symbol] = k
        if hits:
            out[signal] = hits
    return out


def delay_map_for_market_rule(features, signals, rule: str, k: int,
                              symbols: tuple[str, ...], gate: float = -0.03,
                              market_symbol: str = "515450") -> dict[pd.Timestamp, dict[str, int]]:
    """市场层面：用红利 515450 的趋势状态，延迟全部风险资产的买入（债券不延迟）。"""
    out: dict[pd.Timestamp, dict[str, int]] = {}
    risk = [s for s in symbols if s != BOND]
    for signal in signals:
        if signal < START:
            continue
        if rule_fires(features[market_symbol].loc[signal], rule, gate):
            out[signal] = {s: k for s in risk}
    return out


def delay_map_for_wait(features, close: pd.DataFrame, signals, rule: str, max_k: int,
                       symbols: tuple[str, ...], mode: str = "up_day",
                       gate: float = -0.03) -> dict[pd.Timestamp, dict[str, int]]:
    """右侧确认：触发后等第一次「止跌」再买，最多等 max_k 个交易日。

    在信号日 S 收盘判定触发；正常执行日 E = next_session(S)。从 E 当天收盘开始看：
    若当天满足确认条件（mode=up_day: 收盘高于前一日；mode=ma5: 收盘站上 MA5），
    则次日开盘买入，相当于相对 E 延迟 1 个交易日；最多等 max_k，到期后次日开盘买。
    """
    index = close.index
    out: dict[pd.Timestamp, dict[str, int]] = {}
    for signal in signals:
        if signal < START:
            continue
        e = next_session(signal)
        if e not in index:
            continue
        pos = index.get_loc(e)
        hits = {}
        for symbol in symbols:
            row = features[symbol].loc[signal]
            if not rule_fires(row, rule, gate):
                continue
            extra = max_k
            f = features[symbol]
            for j in range(1, max_k + 1):
                day_pos = pos + j - 1
                if day_pos >= len(index):
                    break
                day = index[day_pos]
                if mode == "up_day":
                    confirmed = bool(f["ret1"].loc[day] > 0)
                elif mode == "ma5":
                    confirmed = bool(f["close"].loc[day] > f["ma5"].loc[day])
                else:
                    confirmed = False
                if confirmed:
                    extra = j
                    break
            hits[symbol] = extra
        if hits:
            out[signal] = hits
    return out


# ---------------------------------------------------------------------------
# 回测评估
# ---------------------------------------------------------------------------

def scenario_config(base, scenario: str):
    cfg = replace(base, start=START, end=END)
    if scenario == "stress":
        return replace(cfg, initial_cash=100_000, slippage_bps=10.0)
    if scenario == "small":
        return replace(cfg, initial_cash=50_000)
    return cfg


def _delayed_stats(trades: pd.DataFrame) -> tuple[int, float]:
    if trades.empty:
        return 0, 0.0
    sig = pd.to_datetime(trades["signal_date"])
    day = pd.to_datetime(trades["date"])
    normal = pd.Series([next_session(s) for s in sig], index=trades.index)
    mask = (trades["side"] == "BUY") & (day > normal)
    return int(mask.sum()), float(trades.loc[mask, "amount"].sum())


def evaluate(cfg, close, op, actions, fingerprint, targets, delay_map, base_equity, scenario, rule, k, scope="asset"):
    result = run_backtest(cfg, close, op, actions, fingerprint,
                          research_targets=targets.__getitem__,
                          research_delayed_buys=delay_map or None)
    m = result.metrics
    n_delayed, amt_delayed = _delayed_stats(result.trades)
    row = {
        "scenario": scenario, "scope": scope, "rule": rule, "k": k,
        "v4": m["scorecard_v4"]["total"], "cagr": m["cagr"],
        "max_drawdown": m["max_drawdown"], "sharpe": m["sharpe"],
        "turnover": m["annual_turnover"], "trades": int(len(result.trades)),
        "fees": round(float(result.trades["fee"].sum()), 2) if not result.trades.empty else 0.0,
        "final_equity": m["final_equity"], "delayed_trades": n_delayed,
        "delayed_amount": round(amt_delayed, 2),
        "annual_returns": {str(x["year"]): x["return"] for x in m["annual_returns"]},
        "equity": result.equity,
    }
    diff = paired_monthly_difference(result.equity, base_equity)
    ci = mean_ci(diff.to_numpy(), lag=2)
    lo, hi = ci["ci"] if ci["ci"] else (float("nan"), float("nan"))
    row["monthly_mean_pp"] = None if ci["mean"] is None else round(ci["mean"] * 100, 4)
    row["monthly_ci_lo_pp"] = round(lo * 100, 4)
    row["monthly_ci_hi_pp"] = round(hi * 100, 4)
    return row


def event_study(features, close, result, targets, signals) -> pd.DataFrame:
    """基准买入事件的事后开盘到开盘收益，用来解释延迟为什么赚/亏。"""
    index = close.index
    trades = result.trades.copy()
    trades["signal_date"] = pd.to_datetime(trades["signal_date"])
    trades["date"] = pd.to_datetime(trades["date"])
    buys = trades[(trades["side"] == "BUY") & (trades["signal_date"] >= START)]
    prev: dict[str, float] = {}
    delta = {}
    for signal in signals:
        for symbol in features:
            delta[(signal, symbol)] = float(targets[signal].get(symbol, 0.0)) - prev.get(symbol, 0.0)
        prev = {symbol: float(targets[signal].get(symbol, 0.0)) for symbol in features}
    rows = []
    for r in buys.itertuples():
        pos = index.get_loc(r.date)
        f = features[r.symbol]
        row = {
            "signal": r.signal_date, "exec": r.date, "symbol": r.symbol, "amount": float(r.amount),
            "target_weight": float(r.target_weight),
            "delta_target": delta.get((r.signal_date, r.symbol), 0.0),
        }
        for col in ("ret20", "c_ma20", "c_ma60", "c_ma200", "dd60", "K", "J", "wK", "wJ",
                    "rsi6", "rsi14", "dif", "dea", "low60", "dn_vol", "vr20", "ma20_slope5"):
            row[col] = float(f[col].loc[r.signal_date])
        for k in range(1, 11):
            if pos + k < len(index):
                row[f"f{k}"] = float(f["open_tr"].iloc[pos + k] / f["open_tr"].iloc[pos] - 1.0)
        rows.append(row)
    return pd.DataFrame(rows)


def print_event_study(ev: pd.DataFrame) -> None:
    print(f"  event study: {len(ev)} buy events, amount {ev['amount'].sum() / 1e4:.1f}万")
    groups = {
        "all buys": np.ones(len(ev), dtype=bool),
        "delta_target>2%": ev["delta_target"] > 0.02,
    }
    for name in RULES:
        mask = np.array([rule_fires(ev.iloc[i], name) for i in range(len(ev))])
        groups[name] = mask
    for name, mask in groups.items():
        g = ev[mask]
        if g.empty:
            continue
        print(f"    {name:<18} n={len(g):3d} amt={g['amount'].sum() / 1e4:6.1f}万 "
              f"f1={g['f1'].mean() * 100:+.2f}% f3={g['f3'].mean() * 100:+.2f}% "
              f"f5={g['f5'].mean() * 100:+.2f}% f10={g['f10'].mean() * 100:+.2f}%", flush=True)
    big = ev[ev["delta_target"] > 0.02]
    for name in ("dd60_5", "dd60_8", "kdj_low", "low60", "macd_dead", "composite4"):
        mask = np.array([rule_fires(big.iloc[i], name) for i in range(len(big))])
        g = big[mask]
        if g.empty:
            continue
        print(f"    [delta>2%] {name:<14} n={len(g):3d} amt={g['amount'].sum() / 1e4:6.1f}万 "
              f"f1={g['f1'].mean() * 100:+.2f}% f3={g['f3'].mean() * 100:+.2f}% "
              f"f5={g['f5'].mean() * 100:+.2f}% f10={g['f10'].mean() * 100:+.2f}%", flush=True)


def write_rows(path: Path, rows: list[dict], ref: dict) -> None:
    fields = ["scenario", "scope", "rule", "k", "v4", "cagr", "max_drawdown", "sharpe",
              "turnover", "trades", "fees", "final_equity", "delayed_trades", "delayed_amount",
              "dv4", "dcagr_pp", "ddd_pp", "dturnover_pp", "d_final_equity",
              "monthly_mean_pp", "monthly_ci_lo_pp", "monthly_ci_hi_pp"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({
                **{key: r[key] for key in fields[:14]},
                "dv4": None if (r["v4"] is None or ref["v4"] is None) else round(r["v4"] - ref["v4"], 2),
                "dcagr_pp": round((r["cagr"] - ref["cagr"]) * 100, 3),
                "ddd_pp": round((r["max_drawdown"] - ref["max_drawdown"]) * 100, 3),
                "dturnover_pp": round((r["turnover"] - ref["turnover"]) * 100, 2),
                "d_final_equity": round(r["final_equity"] - ref["final_equity"], 2),
                "monthly_mean_pp": r["monthly_mean_pp"],
                "monthly_ci_lo_pp": r["monthly_ci_lo_pp"],
                "monthly_ci_hi_pp": r["monthly_ci_hi_pp"],
            })


def early_setup():
    """早期代理样本 2015-2020：国债 511010、上证红利 510880、黄金 518880、纳指 513100。"""
    from compare_defense import market_sample

    g4 = with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False), ROOT, "guard-4", execute="next_open")
    cfg = replace(g4, universe=("511010", "510880", "518880", "513100"),
                  start=pd.Timestamp("2015-01-05"), end=pd.Timestamp("2020-12-31"),
                  initial_cash=1_000_000, slippage_bps=0,
                  strategy=replace(g4.strategy, bond="511010"))
    _, close, op, actions, _, _, _, _, fingerprint = market_sample(cfg.universe, True)
    bars = []
    for symbol in cfg.universe:
        d = pd.read_csv(ROOT / f"out/research/early{symbol}.csv", parse_dates=["date"]).sort_values("date")
        bars.append(pd.DataFrame({
            "date": d["date"], "symbol": symbol, "open": d["open"], "high": d["high_q"],
            "low": d["low_q"], "close": d["close_q"], "close_tr": d["close_q"], "volume": d["volume"],
        }))
    return cfg, close, op, actions, pd.concat(bars, ignore_index=True), fingerprint


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=["main", "stress", "small", "early", "all"], default="all")
    parser.add_argument("--part", choices=["asset", "market", "wait", "event", "all"], default="all")
    args = parser.parse_args()
    scenarios = ["main", "stress", "small"] if args.scenario == "all" else [args.scenario]

    base = with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                       ROOT, PRESET, execute="next_open")
    close, op, actions, fingerprint = _snapshot_frames(ROOT / "data/snapshot/latest")
    bars = pd.read_csv(ROOT / "data/snapshot/latest/bars.csv", parse_dates=["date"], dtype={"symbol": str})
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    if args.scenario == "early":
        cfg, close, op, actions, bars, fingerprint = early_setup()
        features = build_features(bars)
        for symbol, f in features.items():
            f["close"] = bars.loc[bars["symbol"] == symbol].sort_values("date")["close_tr"].to_numpy()
            f["ma5"] = f["close"].rolling(5, min_periods=5).mean()
        signals = _signal_dates(cfg, close.index)
        targets = {s: _target_weights(cfg, close, actions, s) for s in signals}
        symbols = tuple(cfg.universe)
        base_result = run_backtest(cfg, close, op, actions, fingerprint, research_targets=targets.__getitem__)
        base_m = base_result.metrics
        ref = {"v4": base_m["scorecard_v4"]["total"], "cagr": base_m["cagr"],
               "max_drawdown": base_m["max_drawdown"], "turnover": base_m["annual_turnover"],
               "final_equity": base_m["final_equity"]}
        print(f"=== early base: v4={ref['v4']:.2f} cagr={ref['cagr']*100:.2f}% "
              f"dd={ref['max_drawdown']*100:.2f}% final={ref['final_equity']:.0f} ===", flush=True)
        rows = []
        for rule in RULES:
            for k in DELAY_DAYS:
                dmap = {}
                for signal in signals:
                    if signal < cfg.start:
                        continue
                    hits = {s: k for s in symbols if rule_fires(features[s].loc[signal], rule)}
                    if hits:
                        dmap[signal] = hits
                row = evaluate(cfg, close, op, actions, fingerprint, targets, dmap,
                               base_result.equity, "early", rule, k, "asset")
                rows.append(row)
            best = max((r for r in rows if r["rule"] == rule), key=lambda r: (r["v4"] or -1e9))
            print(f"  early asset {rule:<16} best k={best['k']:>2} v4={best['v4']:.2f} "
                  f"dv4={best['v4'] - ref['v4']:+.2f} cagr={best['cagr']*100:.2f}% "
                  f"delayed={best['delayed_trades']}", flush=True)
        write_rows(OUT_DIR / "asset_early.csv", rows, ref)
        (OUT_DIR / "asset_early_annual.json").write_text(
            json.dumps({f"{r['rule']}|{r['k']}": r["annual_returns"] for r in rows},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        return

    features = build_features(bars)
    for symbol, f in features.items():
        f["close"] = bars.loc[bars["symbol"] == symbol].sort_values("date")["close_tr"].to_numpy()
        f["ma5"] = f["close"].rolling(5, min_periods=5).mean()
    signals = _signal_dates(replace(base, start=START, end=END), close.index)
    targets = {s: _target_weights(base, close, actions, s) for s in signals}
    symbols = tuple(base.universe)

    for scenario in scenarios:
        cfg = scenario_config(base, scenario)
        base_result = run_backtest(cfg, close, op, actions, fingerprint, research_targets=targets.__getitem__)
        base_m = base_result.metrics
        ref = {"v4": base_m["scorecard_v4"]["total"], "cagr": base_m["cagr"],
               "max_drawdown": base_m["max_drawdown"], "turnover": base_m["annual_turnover"],
               "final_equity": base_m["final_equity"]}
        print(f"=== {scenario} base: v4={ref['v4']:.2f} cagr={ref['cagr']*100:.2f}% "
              f"dd={ref['max_drawdown']*100:.2f}% turn={ref['turnover']*100:.1f}% "
              f"final={ref['final_equity']:.0f} ===", flush=True)

        if args.part in ("event", "all") and scenario == "main":
            ev = event_study(features, close, base_result, targets, signals)
            ev.to_csv(OUT_DIR / "event_study.csv", index=False)
            print_event_study(ev)

        if args.part in ("asset", "all"):
            rows = []
            for rule in RULES:
                for k in DELAY_DAYS:
                    dmap = delay_map_for_asset_rule(features, signals, rule, k, symbols)
                    row = evaluate(cfg, close, op, actions, fingerprint, targets, dmap,
                                   base_result.equity, scenario, rule, k, "asset")
                    rows.append(row)
                best = max((r for r in rows if r["rule"] == rule),
                           key=lambda r: (r["v4"] or -1e9))
                print(f"  asset {rule:<16} best k={best['k']:>2} v4={best['v4']:.2f} "
                      f"dv4={best['v4'] - ref['v4']:+.2f} cagr={best['cagr']*100:.2f}% "
                      f"delayed={best['delayed_trades']} amt={best['delayed_amount']/1e4:.1f}万",
                      flush=True)
            write_rows(OUT_DIR / f"asset_{scenario}.csv", rows, ref)
            (OUT_DIR / f"asset_{scenario}_annual.json").write_text(
                json.dumps({f"{r['rule']}|{r['k']}": r["annual_returns"] for r in rows},
                           ensure_ascii=False, indent=2), encoding="utf-8")
            for r in rows:
                r.pop("annual_returns", None)
                r.pop("equity", None)

        if args.part in ("market", "all"):
            market_rules = ["dd60_5", "dd60_8", "dd60_10", "low60", "below_ma200", "kdj_low",
                            "wkdj_oversold", "macd_dead", "composite3", "composite4", "composite5"]
            rows = []
            for rule in market_rules:
                for k in (1, 3, 5, 10):
                    dmap = delay_map_for_market_rule(features, signals, rule, k, symbols)
                    row = evaluate(cfg, close, op, actions, fingerprint, targets, dmap,
                                   base_result.equity, scenario, rule, k, "market")
                    rows.append(row)
                best = max((r for r in rows if r["rule"] == rule), key=lambda r: (r["v4"] or -1e9))
                print(f"  market {rule:<16} best k={best['k']:>2} v4={best['v4']:.2f} "
                      f"dv4={best['v4'] - ref['v4']:+.2f} cagr={best['cagr']*100:.2f}% "
                      f"delayed={best['delayed_trades']} amt={best['delayed_amount']/1e4:.1f}万",
                      flush=True)
            write_rows(OUT_DIR / f"market_{scenario}.csv", rows, ref)
            (OUT_DIR / f"market_{scenario}_annual.json").write_text(
                json.dumps({f"{r['rule']}|{r['k']}": r["annual_returns"] for r in rows},
                           ensure_ascii=False, indent=2), encoding="utf-8")

        if args.part in ("wait", "all") and scenario == "main":
            wait_rules = ["dd60_5", "dd60_8", "dd60_10", "low60", "kdj_low", "wkdj_oversold",
                          "macd_dead", "composite4", "composite5"]
            rows = []
            for rule in wait_rules:
                for max_k in (3, 5, 10):
                    for mode in ("up_day", "ma5"):
                        dmap = delay_map_for_wait(features, close, signals, rule, max_k, symbols, mode=mode)
                        row = evaluate(cfg, close, op, actions, fingerprint, targets, dmap,
                                       base_result.equity, scenario, rule, max_k, f"wait_{mode}")
                        rows.append(row)
                best = max((r for r in rows if r["rule"] == rule), key=lambda r: (r["v4"] or -1e9))
                print(f"  wait {rule:<16} best {best['scope']} k={best['k']} v4={best['v4']:.2f} "
                      f"dv4={best['v4'] - ref['v4']:+.2f} cagr={best['cagr']*100:.2f}% "
                      f"delayed={best['delayed_trades']} amt={best['delayed_amount']/1e4:.1f}万",
                      flush=True)
            write_rows(OUT_DIR / "wait_main.csv", rows, ref)
            (OUT_DIR / "wait_main_annual.json").write_text(
                json.dumps({f"{r['rule']}|{r['scope']}|{r['k']}": r["annual_returns"] for r in rows},
                           ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
