"""滚动三年胜场的「有效独立窗口数」与月度差异误差条（只读研究脚本）。

背景：`docs/REGIMES.md` 用滚动 3 年评分（窗口 756 个交易日）每 63 个交易日比较
一次，相邻窗口重叠约 92%。12 个胜场并不是 12 次独立验证；按总跨度折算，有效独立
窗口只有约 2 个。本脚本对「上轮基准 tail（active3-extra-120）」与「最高分方案
calmNav60/0.05」在早/近两段重算并打印：

1. 滚动胜场（口径与 compare_regimes.study 一致）；
2. 按窗口/步长折算的有效独立窗口数；
3. 月度收益差的均值与 95%CI——比「12 战全胜」更诚实的误差条。

不写盘（除非 --out 指定）、不改默认预设、不做新的筛选。

用法：`.venv/Scripts/python.exe research/comparisons/regime_win_evidence.py [--out path.md]`
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from compare_fusion_overlays import sample
from compare_regimes import simulate
from compare_tail import variants
from validate_research import window

from ivw.evidence import effective_windows, mean_ci, paired_monthly_difference
from ivw.regimes import market_states

STEP = 63
WINDOW = 756
CANDIDATE = "calmNav60/0.05"


def _scores(result, cfg: pd.Series):
    days = result.equity.index[WINDOW - 1:][::-STEP]
    values = np.array([window(result, cfg, day) for day in days], dtype=float)
    return values


def evaluate(early: bool) -> dict:
    cfg, close, op, actions, fp, base, ret = sample(early)
    data = close, op, actions, fp
    pools = {name: w for name, w in variants(base, ret)
             if name in ("multi-cap", "active3-extra-120")}
    anchor = pools["active3-extra-120"]
    normal = pd.Series("normal", index=base.index)
    market60 = market_states(ret[base.columns[1:4]], base.index, 60)
    tail, _ = simulate(cfg, data, anchor, normal, 0, 0)
    cand, _ = simulate(cfg, data, anchor, market60, 0.04, 0, 0.05)

    tail_scores = _scores(tail, cfg)
    cand_scores = _scores(cand, cfg)
    wins = int((cand_scores > tail_scores).sum())
    n_windows = int(min(len(tail_scores), len(cand_scores)))
    eff = effective_windows(n_windows, STEP, WINDOW)
    overlap = 1.0 - STEP / WINDOW

    monthly_diff = paired_monthly_difference(cand.equity, tail.equity)
    stats = mean_ci((monthly_diff * 100.0).tolist(), lag=0)
    equity_curve = tail.equity.index
    return {
        "panel": "early" if early else "current",
        "period": f"{equity_curve[0].date()}..{equity_curve[-1].date()}",
        "windows": n_windows,
        "wins": wins,
        "window_days": WINDOW,
        "step_days": STEP,
        "overlap_pct": round(overlap * 100, 1),
        "effective_windows": round(eff, 2),
        "monthly_diff_mean_pp": stats["mean"],
        "monthly_diff_ci95_pp": stats["ci"],
        "months": stats["n"],
    }


def _fmt(row: dict) -> str:
    ci = row["monthly_diff_ci95_pp"]
    ci_text = "NA" if ci is None else f"[{ci[0]:+.2f}, {ci[1]:+.2f}]"
    wins_text = f"{row['wins']}/{row['windows']}"
    return (
        f"- {row['panel']}（{row['period']}）：滚动胜场 {wins_text}；"
        f"相邻窗口重叠约 {row['overlap_pct']:.0f}% → 有效独立窗口约 "
        f"{row['effective_windows']:.2f} 个；月度收益差（候选−基准）"
        f"{row['monthly_diff_mean_pp']:+.2f}pp/月，95%CI {ci_text}（{row['months']} 个月）。"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="", help="把报告写入该路径（可选，Markdown）")
    args = parser.parse_args(argv)

    rows = [evaluate(True), evaluate(False)]
    lines = [
        "# 滚动三年胜场的证据强度",
        "",
        f"- 对比：最高分方案 `{CANDIDATE}` vs 上轮基准 `tail`；窗口 {WINDOW} 交易日、"
        f"步长 {STEP} 交易日。",
        "- 读法：滚动胜场彼此高度重叠，不是独立验证；有效独立窗口 ≈ "
        "1 + (N−1)×步长/窗口。月度收益差给出更诚实的误差条（单位 pp/月）。",
        "",
    ]
    lines.extend(_fmt(row) for row in rows)
    text = "\n".join(lines)
    print(text)
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        print(f"\n已写入 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
