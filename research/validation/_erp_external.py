"""扩大口径 ERP（全部风险资产 vs 债）的跨市场外部检验。

背景：2026-12-28 曾把默认 ``guard-4-515450-erp`` 的 ERP 分位倾斜作用范围从「仅红利 vs 债」
扩到「全部风险资产 vs 债」。此前外部检验（美股 TLT/IEF 池、A 股 2005–2014 代理）只算到
``guard-4`` / ``guard-cash-4`` 与 2026-12-27 旧版（仅红利 vs 债）ERP，新口径未重算。
2026-12-29 测完后，默认已退回仅红利 vs 债口径；扩大版保留为研究候选 ``guard-4-515450-erp-all``。

本脚本在同一批外部面板上对照：

- ``guard-4``：外部基线；
- 旧 ERP：仅红利乘 ``exp(+λq)``、债乘 ``exp(-λq)``（2026-12-27 版，现默认口径）；
- 新 ERP：全部风险资产乘 ``exp(+λq)``、债乘 ``exp(-λq)``（2026-12-28 曾用默认，现研究候选）；
- 2015–2020 早期代理作为自检（应复现已提交的 v4 66.77 / 年化 10.58% / 回撤 −7.35%）。

口径与 ``research/macro/macro_core.py`` 一致：q = 2×滚动分位−1（W=1250 交易日）、
最近 smooth=4 个月末信号均值、λ=0.30，月末信号次日开盘执行（引擎既有口径）。
ERP 信号按市场取当地股债利差：美国池用 SPY 股息率 − 美国 10Y（前一日），
中国代理用中证红利股息率 − 中国 10Y（前一日）；冷启动期间（q 不可得）不调整。

只读本地缓存（out/research，gitignored）；写 ``results/erp_external.log`` 与
``results/erp_external.json``。运行：``PYTHONPATH=src python research/validation/_erp_external.py``
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for _p in ("src", "research/macro", "research/dollar", "research/validation", "examples",
           "research/comparisons"):
    if str(ROOT / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / _p))

import macro_core as M  # noqa: E402
import dxy_core as C  # noqa: E402
import dxy_external as E  # noqa: E402
from _gc_robust import full_metrics  # noqa: E402
from ivw.backtest import run_backtest  # noqa: E402
from ivw.strategy import cap_row  # noqa: E402

W, SMOOTH, LAM = 1250, 4, 0.30
RESULTS = Path(__file__).resolve().parent / "results"
METRIC_KEYS = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater",
               "worst_year", "worst3", "es1")


@dataclass
class PanelResult:
    label: str
    market: str
    start: str
    end: str
    months: int
    q_first: str | None
    changed: dict[str, int]
    metrics: dict[str, dict[str, float]]
    yearly_diff_pp: dict[str, dict[str, float]]


def erp_v2_targets(
    ctx: dict,
    targets: pd.DataFrame,
    market: str,
    *,
    window: int = W,
    smooth: int = SMOOTH,
    lam: float = LAM,
) -> tuple[pd.DataFrame, pd.Series]:
    """新口径：全部非债资产乘 exp(+λq)、债乘 exp(-λq)，归一回原投入并保持单只 ≤45%。

    与生产 ``ivw.strategy._erp_overlay`` 同式但独立实现（复用研究面板的 q 信号，
    不经过生产 ``erp_percentile_q`` 的中国月历锚点）。
    """
    cols = [str(c) for c in ctx["symbols"]]
    bond = cols[0]
    q = M.erp_percentile_signal(targets.index, market, window) * 2.0 - 1.0
    q = M._process_q(q, smooth=smooth, band=0.0)
    out = targets.copy()
    for day in targets.index:
        qv = q.loc[day]
        if not np.isfinite(qv):
            continue
        row = targets.loc[day].astype(float)
        invested = float(row[cols].sum())
        if invested <= 0:
            continue
        multipliers = pd.Series(
            {c: (np.exp(-lam * float(qv)) if c == bond else np.exp(lam * float(qv)))
             for c in cols},
            dtype=float,
        )
        raw = row[cols] * multipliers
        total = float(raw.sum())
        if total <= 0:
            continue
        out.loc[day, cols] = cap_row(raw / total, 0.45 / invested) * invested
    return out, q


def old_erp_targets(ctx: dict, base: pd.DataFrame, market: str) -> pd.DataFrame:
    """旧口径（仅红利 vs 债）：复用 macro_core 的现有实现作对照。"""
    return M.erp_percentile_targets(
        ctx, base, market=market, window=W, lam=LAM, sign=1, smooth=SMOOTH
    )


def _run(ctx: dict, targets: pd.DataFrame) -> tuple[dict[str, float], pd.Series]:
    res = run_backtest(
        ctx["cfg"], ctx["close"], ctx["op"], ctx["actions"], ctx["fp"],
        research_targets=targets.to_dict("index").__getitem__,
    )
    metrics = full_metrics(res, ctx["cfg"])
    return {k: float(metrics[k]) for k in METRIC_KEYS}, res.equity


def annual_returns(equity: pd.Series) -> dict[int, float]:
    out: dict[int, float] = {}
    for year in sorted(set(equity.index.year)):
        seg = equity[equity.index.year == year]
        prev = equity[equity.index < seg.index[0]]
        start = prev.iloc[-1] if len(prev) else seg.iloc[0]
        out[int(year)] = float(seg.iloc[-1] / start - 1)
    return out


def evaluate_panel(label: str, ctx: dict, market: str) -> PanelResult:
    cols = [str(c) for c in ctx["symbols"]]
    base = ctx["targets"]
    old = old_erp_targets(ctx, base, market)
    new, q = erp_v2_targets(ctx, base, market)
    for name, tg in (("old", old), ("new", new)):
        try:
            M.check_targets(tg)
        except ValueError as exc:
            raise RuntimeError(f"{label} {name} targets invalid: {exc}") from exc
    base_m, base_eq = _run(ctx, base)
    old_m, _ = _run(ctx, old)
    new_m, new_eq = _run(ctx, new)
    base_annual = annual_returns(base_eq)
    new_annual = annual_returns(new_eq)
    yearly = {
        "new_vs_base": {str(y): round(100 * (new_annual[y] - base_annual[y]), 2)
                        for y in base_annual}
    }
    changed = {
        "old": int((old[cols] - base[cols]).abs().max(axis=1).gt(1e-9).sum()),
        "new": int((new[cols] - base[cols]).abs().max(axis=1).gt(1e-9).sum()),
    }
    q_first = str(q.dropna().index.min().date()) if q.notna().any() else None
    return PanelResult(
        label=label,
        market=market,
        start=str(base_eq.index[0].date()),
        end=str(base_eq.index[-1].date()),
        months=int(len(base)),
        q_first=q_first,
        changed=changed,
        metrics={"guard-4": base_m, "old_erp": old_m, "new_erp": new_m},
        yearly_diff_pp=yearly,
    )


def _row_text(name: str, m: dict[str, float]) -> str:
    return (
        f"{name:16s} v4 {m['v4']:6.2f} cagr {m['cagr']:6.2f} mdd {m['mdd']:7.2f} "
        f"sharpe {m['sharpe']:.3f} to {m['turnover']:5.0f} uw {m['underwater']:4.0f} "
        f"wy {m['worst_year']:6.2f} w3 {m['worst3']:6.2f} es1 {m['es1']:7.3f}"
    )


def main() -> int:
    RESULTS.mkdir(parents=True, exist_ok=True)
    # 自检必须最先跑：它依赖默认的 A股 月历锚点；外部面板会 monkeypatch 月历。
    early_ctx = C.make_china_ctx(("511010", "510880", "518880", "513100"), early=True)
    early_base = C.china_targets(early_ctx, "guard-4")
    early_new, _ = erp_v2_targets(early_ctx, early_base, "cn")
    early_old = old_erp_targets(early_ctx, early_base, "cn")
    M.check_targets(early_new)
    early = {
        name: {k: float(v) for k, v in C.summarize_row(
            C.evaluate_china(early_ctx, tg, "guard-4")).items() if k in METRIC_KEYS}
        for name, tg in (("guard-4", early_base), ("old_erp", early_old), ("new_erp", early_new))
    }
    early_ok = (
        abs(early["new_erp"]["v4"] - 66.77) < 0.05
        and abs(early["new_erp"]["cagr"] - 10.575) < 0.05
        and abs(early["new_erp"]["mdd"] - (-7.346)) < 0.05
    )
    panels = [
        evaluate_panel("us_tlt", E.us_ctx(("TLT", "SPY", "GLD", "QQQ")), "us"),
        evaluate_panel("us_ief", E.us_ctx(("IEF", "SPY", "GLD", "QQQ")), "us"),
        evaluate_panel("cn_2005_2014", E.cn_2005_ctx(), "cn"),
    ]

    lines: list[str] = [
        f"ERP 新口径（全部风险资产 vs 债）外部检验 — {date.today().isoformat()}",
        f"参数：W={W} trading days, smooth={SMOOTH}, lambda={LAM}, sign=+1；"
        "q=2×滚动分位−1；冷启动无 q 不调整。",
        "基线 = guard-4。old_erp = 2026-12-27 版（仅红利 vs 债，现默认口径）；"
        "new_erp = 2026-12-28 曾用默认口径（全部风险资产 vs 债，现研究候选）。",
        "",
    ]
    payload: dict = {
        "recorded_at": date.today().isoformat(),
        "params": {"window": W, "smooth": SMOOTH, "lam": LAM, "sign": 1},
        "panels": {},
        "sanity_early_proxy": {"metrics": early, "matches_committed": bool(early_ok)},
    }
    for p in panels:
        lines.append(f"=== {p.label}（{p.start}..{p.end}，{p.months} 个月末信号，"
                     f"市场={p.market}，首个可用 q 日期={p.q_first}） ===")
        for key, label in (("guard-4", "guard-4"), ("old_erp", "old ERP(div)"),
                           ("new_erp", "new ERP(all)")):
            lines.append(_row_text(label, p.metrics[key]))
        b, n, o = p.metrics["guard-4"], p.metrics["new_erp"], p.metrics["old_erp"]
        lines.append(
            f"   delta new−guard-4: v4 {n['v4']-b['v4']:+.2f}  cagr {n['cagr']-b['cagr']:+.2f}pp  "
            f"mdd {n['mdd']-b['mdd']:+.2f}pp  sharpe {n['sharpe']-b['sharpe']:+.3f}  "
            f"turnover {n['turnover']-b['turnover']:+.0f}pp"
        )
        lines.append(
            f"   delta new−old:    v4 {n['v4']-o['v4']:+.2f}  cagr {n['cagr']-o['cagr']:+.2f}pp  "
            f"mdd {n['mdd']-o['mdd']:+.2f}pp  sharpe {n['sharpe']-o['sharpe']:+.3f}"
        )
        lines.append(
            f"   生效月份：old {p.changed['old']}/{p.months}，new {p.changed['new']}/{p.months}；"
            f"分年差（new−base，pp）：{p.yearly_diff_pp['new_vs_base']}"
        )
        lines.append("")
        payload["panels"][p.label] = {
            "market": p.market,
            "start": p.start,
            "end": p.end,
            "months": p.months,
            "q_first": p.q_first,
            "changed_months": p.changed,
            "metrics": p.metrics,
            "yearly_diff_pp": p.yearly_diff_pp,
        }
    lines.append(
        "自检 2015–2020 早期代理：" + _row_text("new_erp", early["new_erp"])
        + f"；与已提交数字一致={early_ok}"
    )
    log_path = RESULTS / "erp_external.log"
    json_path = RESULTS / "erp_external.json"
    lines.append("\n复现：PYTHONPATH=src .venv/Scripts/python.exe research/validation/_erp_external.py")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n".join(lines))
    if not early_ok:
        print("ERROR: early proxy sanity mismatch", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
