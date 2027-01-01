"""第 4 题：q 中段死区能不能少来回微调、保住收益降换手？（只读研究脚本）

在现行默认参数（W1250 / smooth4 / λ0.30 / 仅红利 vs 债）下，把平滑后的月度
信号 q 加一段死区：`q_eff = sign(q) * max(|q| - band, 0) / (1 - band)`，
即「便宜/贵得不够明显时不动 ERP 倾斜，只在极端时加码/退让」。

- 主样本 / 压力 / 小资金：生产口径 1600 日快照，monkeypatch `ivw.strategy.erp_percentile_q`；
- 外部约束：中国早期代理 2015–2020、美股 TLT/IEF 池、A 股 2005–2014 代理，
  用 `macro_core.erp_percentile_targets(..., band=...)` 同式叠加。

注：`docs/MACRO.md` §3 曾用旧参数 W1000 测过 band=0.2（多数面板未全正）；
本脚本按现行默认参数重测，不改生产代码与默认预设。

用法：`.venv/Scripts/python.exe research/comparisons/compare_erp_band.py`
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for _p in ("src", "research/macro", "research/dollar", "research/validation", "examples"):
    if str(ROOT / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / _p))

import dxy_core as C  # noqa: E402
import dxy_external as E  # noqa: E402
import macro_core as M  # noqa: E402
import _erp_external as X  # noqa: E402
from ivw.backtest import _snapshot_frames, load_backtest_config, run_backtest, with_preset  # noqa: E402
from ivw import strategy as ST  # noqa: E402

START, END = pd.Timestamp("2021-01-04"), pd.Timestamp("2026-11-30")
BANDS = (0.0, 0.10, 0.20, 0.30, 0.40, 0.50)


def deadband(q, band: float):
    if q is None:
        return None
    val = float(np.sign(q) * max(abs(float(q)) - band, 0.0) / (1.0 - band))
    return val


def main_production() -> None:
    close, op, actions, fp = _snapshot_frames(ROOT / "data/snapshot/latest")
    base = with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                       ROOT, "guard-4-515450-erp", execute="next_open")
    plain = with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                        ROOT, "guard-4-515450", execute="next_open")
    original = ST.erp_percentile_q

    def scenario_cfg(cfg, scenario: str):
        c = replace(cfg, start=START, end=END)
        if scenario == "stress":
            return replace(c, initial_cash=100_000, slippage_bps=10.0)
        if scenario == "small":
            return replace(c, initial_cash=50_000)
        return c

    print("=== 生产口径：主样本 / 压力 / 小资金（基线为无 ERP 的 guard-4-515450）===")
    for scenario in ("main", "stress", "small"):
        cfg = scenario_cfg(base, scenario)
        ref_m = run_backtest(scenario_cfg(plain, scenario), close, op, actions, fp).metrics
        p = ref_m["scorecard_v4"]["total"]
        print(f"--- {scenario} | 无ERP: v4 {p:.2f} / 年化 {ref_m['cagr']*100:.2f}% / "
              f"回撤 {ref_m['max_drawdown']*100:.2f}% / 换手 {ref_m['annual_turnover']*100:.1f}% ---")
        print(f"{'band':>6} {'v4':>7} {'Δvs无ERP':>9} {'年化':>8} {'Δ年化':>8} "
              f"{'回撤':>8} {'换手':>7} {'Δ换手':>7} {'笔数':>5}")
        for band in BANDS:
            ST.erp_percentile_q = (lambda b: lambda d, w, s: deadband(original(d, w, s), b))(band)
            try:
                m = run_backtest(cfg, close, op, actions, fp).metrics
                print(f"{band:>6.2f} {m['scorecard_v4']['total']:>7.2f} "
                      f"{m['scorecard_v4']['total']-p:>+9.2f} {m['cagr']*100:>7.2f}% "
                      f"{(m['cagr']-ref_m['cagr'])*100:>+7.2f}pp {m['max_drawdown']*100:>7.2f}% "
                      f"{m['annual_turnover']*100:>6.1f}% "
                      f"{(m['annual_turnover']-ref_m['annual_turnover'])*100:>+6.1f} "
                      f"{m['trades']:>5}")
            finally:
                ST.erp_percentile_q = original


def main_external() -> None:
    print("\n=== 外部面板：各死区相对 band=0 的 Δv4 / Δ换手 ===")
    # 早期代理必须在外部面板 monkeypatch 月历前跑
    early = C.make_china_ctx(("511010", "510880", "518880", "513100"), early=True)
    early["targets"] = C.china_targets(early, "guard-4")
    ebase = M.erp_percentile_targets(early, early["targets"], market="cn",
                                     window=1250, lam=0.30, sign=1, smooth=4, band=0.0)
    ref = {k: float(v) for k, v in C.evaluate_china(early, ebase, "guard-4").items()
           if k in X.METRIC_KEYS}
    print(f"--- 中国早期代理 2015–2020 | band=0: v4 {ref['v4']:.2f} / "
          f"年化 {ref['cagr']:.2f}% / 换手 {ref['turnover']:.0f}% ---")
    for band in BANDS[1:]:
        tg = M.erp_percentile_targets(early, early["targets"], market="cn",
                                      window=1250, lam=0.30, sign=1, smooth=4, band=band)
        m = {k: float(v) for k, v in C.evaluate_china(early, tg, "guard-4").items()
             if k in X.METRIC_KEYS}
        print(f"{band:>6.2f} {m['v4']:>7.2f} {m['v4']-ref['v4']:>+9.2f} {m['cagr']:>7.2f}% "
              f"{(m['cagr']-ref['cagr']):>+7.2f}pp {m['mdd']:>7.2f}% "
              f"{m['turnover']:>6.0f}% {m['turnover']-ref['turnover']:>+6.0f} "
              f"{int((tg - ebase).abs().max(axis=1).gt(1e-9).sum()):>5}")

    for label, ctx, market in (
        ("us_tlt", E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
        ("us_ief", E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
        ("cn_2005_2014", E.cn_2005_ctx(), "cn"),
    ):
        from _cross_market import install_us_calendar
        install_us_calendar(ctx["close"].index)
        base = M.erp_percentile_targets(ctx, ctx["targets"], market=market,
                                        window=1250, lam=0.30, sign=1, smooth=4, band=0.0)
        r, _ = X._run(ctx, base)
        print(f"--- {label} | band=0: v4 {r['v4']:.2f} / 年化 {r['cagr']:.2f}% / "
              f"换手 {r['turnover']:.0f}% ---")
        for band in BANDS[1:]:
            tg = M.erp_percentile_targets(ctx, ctx["targets"], market=market,
                                          window=1250, lam=0.30, sign=1, smooth=4, band=band)
            m, _ = X._run(ctx, tg)
            print(f"{band:>6.2f} {m['v4']:>7.2f} {m['v4']-r['v4']:>+9.2f} {m['cagr']:>7.2f}% "
                  f"{(m['cagr']-r['cagr']):>+7.2f}pp {m['mdd']:>7.2f}% "
                  f"{m['turnover']:>6.0f}% {m['turnover']-r['turnover']:>+6.0f} "
                  f"{int((tg - base).abs().max(axis=1).gt(1e-9).sum()):>5}")


if __name__ == "__main__":
    main_production()
    main_external()
