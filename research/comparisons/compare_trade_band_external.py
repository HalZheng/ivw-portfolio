"""「少折腾」整月跳过(skip)机制的跨市场与早期代理外部检验（只读研究脚本）。

复用 `_erp_external.py` 已冻结的外部面板与当前默认口径 ERP 目标（old_erp），
在其上叠加与 `compare_trade_band.py` 同式的 skip 规则，检验主样本 skip07 的
+v4 是不是只在主样本成立的网格尖峰。

面板：美股 TLT/IEF 池 2006–2026、A 股 2005–2014 代理、中国 2015–2020 早期代理。
只读 `out/research/` 缓存，不写盘、不改默认预设。

用法：`.venv/Scripts/python.exe research/comparisons/compare_trade_band_external.py`
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for _p in ("src", "research/macro", "research/dollar", "research/validation", "examples"):
    if str(ROOT / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / _p))

import dxy_external as E  # noqa: E402
import _erp_external as X  # noqa: E402
import macro_core as M  # noqa: E402


def apply_skip(targets: pd.DataFrame, close: pd.DataFrame, universe: list[str],
               cash_floor: float, delta: float, max_weight: float = 0.45) -> pd.DataFrame:
    """相对上期实际目标按收盘价漂移后的权重，最大偏离 < delta 则整月不动。

    被动漂移导致单只超过 max_weight 或现金低于底线时，仍必须调仓回约束内。
    """
    out = targets.copy()
    prev_signal, prev_target = None, None
    for sig in targets.index:
        raw = targets.loc[sig].astype(float)
        if prev_target is None:
            prev_signal, prev_target = sig, raw
            continue
        ratio = close.loc[sig, universe] / close.loc[prev_signal, universe]
        drifted = prev_target[universe] * ratio
        gross = float(drifted.sum())
        prev_risk = 1.0 - float(prev_target["CASH"])
        equity = prev_risk * gross + float(prev_target["CASH"])
        anchor = pd.Series({**{k: float(drifted[k]) * prev_risk / equity for k in universe},
                            "CASH": float(prev_target["CASH"]) / equity})
        drift = float((raw - anchor).abs().max())
        cap_ok = float(anchor[universe].max()) <= max_weight + 1e-6
        allowed = drift < delta and anchor["CASH"] >= cash_floor + 0.005 and cap_ok
        chosen = anchor if allowed else raw
        out.loc[sig, list(out.columns)] = chosen.reindex(out.columns)
        prev_signal, prev_target = sig, chosen
    return out


def report(label: str, ctx: dict, market: str) -> None:
    universe = [str(c) for c in ctx["symbols"]]
    base = X.old_erp_targets(ctx, ctx["targets"], market)
    floor = float(ctx["cfg"].strategy.min_cash_ratio)
    print(f"=== {label} ({base.index[0].date()}..{base.index[-1].date()}, {len(base)} signals) ===")
    from _cross_market import install_us_calendar
    install_us_calendar(ctx["close"].index)
    ref_m, _ = X._run(ctx, base)
    print(f"{'skip':>6} {'v4':>7} {'dV4':>7} {'cagr':>8} {'dCagr':>7} {'turn':>7} {'dTurn':>7} {'dd':>8} {'skips':>6}")
    print(f"{'none':>6} {ref_m['v4']:>7.2f} {0:>+7.2f} {ref_m['cagr']:>7.2f}% {0:>+6.2f}pp "
          f"{ref_m['turnover']:>6.0f}% {0:>+6.0f} {ref_m['mdd']:>7.2f}% {0:>6}")
    for delta in (0.03, 0.05, 0.07, 0.10):
        tg = apply_skip(base, ctx["close"], universe, floor, delta)
        try:
            M.check_targets(tg)
            m, _ = X._run(ctx, tg)
        except Exception as exc:
            print(f"{delta:>6.2f} not executable: {type(exc).__name__} {exc}")
            continue
        skips = int((tg[universe] - base[universe]).abs().max(axis=1).lt(1e-9).sum())
        print(f"{delta:>6.2f} {m['v4']:>7.2f} {m['v4'] - ref_m['v4']:>+7.2f} "
              f"{m['cagr']:>7.2f}% {m['cagr'] - ref_m['cagr']:>+6.2f}pp "
              f"{m['turnover']:>6.0f}% {m['turnover'] - ref_m['turnover']:>+6.0f} "
              f"{m['mdd']:>7.2f}% {skips:>6}")


def report_early() -> None:
    """2015–2020 中国早期代理；必须在外部面板 monkeypatch 月历之前跑。"""
    import dxy_core as C
    early = C.make_china_ctx(("511010", "510880", "518880", "513100"), early=True)
    early["targets"] = C.china_targets(early, "guard-4")
    universe = [str(c) for c in early["symbols"]]
    base = X.old_erp_targets(early, early["targets"], "cn")
    floor = float(early["cfg"].strategy.min_cash_ratio)
    print(f"=== cn_early_2015_2020 ({base.index[0].date()}..{base.index[-1].date()}, {len(base)} signals) ===")
    ref_m = {k: float(v) for k, v in C.evaluate_china(early, base, "guard-4").items()
             if k in X.METRIC_KEYS}
    print(f"{'skip':>6} {'v4':>7} {'dV4':>7} {'cagr':>8} {'dCagr':>7} {'turn':>7} {'dTurn':>7} {'dd':>8}")
    print(f"{'none':>6} {ref_m['v4']:>7.2f} {0:>+7.2f} {ref_m['cagr']:>7.2f}% {0:>+6.2f}pp "
          f"{ref_m['turnover']:>6.0f}% {0:>+6.0f} {ref_m['mdd']:>7.2f}%")
    for delta in (0.03, 0.05, 0.07, 0.10):
        tg = apply_skip(base, early["close"], universe, floor, delta)
        try:
            M.check_targets(tg)
            m = {k: float(v) for k, v in C.evaluate_china(early, tg, "guard-4").items()
                 if k in X.METRIC_KEYS}
        except Exception as exc:
            print(f"{delta:>6.2f} not executable: {type(exc).__name__} {exc}")
            continue
        print(f"{delta:>6.2f} {m['v4']:>7.2f} {m['v4'] - ref_m['v4']:>+7.2f} "
              f"{m['cagr']:>7.2f}% {m['cagr'] - ref_m['cagr']:>+6.2f}pp "
              f"{m['turnover']:>6.0f}% {m['turnover'] - ref_m['turnover']:>+6.0f} "
              f"{m['mdd']:>7.2f}%")


def main() -> None:
    report_early()
    for label, ctx, market in (
        ("us_tlt", E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
        ("us_ief", E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
        ("cn_2005_2014", E.cn_2005_ctx(), "cn"),
    ):
        report(label, ctx, market)


if __name__ == "__main__":
    main()
