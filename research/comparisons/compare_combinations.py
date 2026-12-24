"""Final comparison of candidate universes and strategies on the 2021-2026 sample.

Run from the repository root:

    python research/comparisons/compare_combinations.py

Writes ``out/research/final_compare.csv`` and ``out/research/final_nav.json``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare_asset_swaps as m  # noqa: E402

FOLDER = Path("out/research")
U4 = m.BASE
U4_512 = ("511270", "512890", "518880", "513100")
U4_SPX = ("511270", "515100", "518880", "513500")
U4_10Y = ("511260", "515100", "518880", "513100")
U5 = (*U4, "159985")
U5_512 = ("511270", "512890", "518880", "513100", "159985")
U4_561 = ("511270", "561580", "518880", "513100")

# key, label, universe, preset, bond override, note
COMBOS = [
    ("guard4_base", "标准四资产 · guard-4（默认）", U4, "guard-4", None, "默认基准"),
    ("nasdaq_base", "标准四资产 · guard-nasdaq-4", U4, "guard-nasdaq-4", None, "外部检验较好"),
    ("cash_base", "标准四资产 · guard-cash-4", U4, "guard-cash-4", None, "分数最高，外部检验未通过"),
    ("tail_base", "标准四资产 · tail-4", U4, "tail-4", None, "与 guard-4 同簇"),
    ("classic_base", "标准四资产 · classic-4", U4, "classic-4", None, "低换手、外部检验最好"),
    ("guard4_512", "512890 四资产 · guard-4", U4_512, "guard-4", None, "红利换 512890"),
    ("nasdaq_512", "512890 四资产 · guard-nasdaq-4", U4_512, "guard-nasdaq-4", None, "红利换 512890 + 纳指门"),
    ("cash_512", "512890 四资产 · guard-cash-4", U4_512, "guard-cash-4", None, "红利换 512890 + 波动转现金"),
    ("tail_512", "512890 四资产 · tail-4", U4_512, "tail-4", None, "红利换 512890 + 共跌调整"),
    ("classic_512", "512890 四资产 · classic-4", U4_512, "classic-4", None, "低换手"),
    ("def5_meal", "五资产（豆粕） · defensive-5", U5, "defensive-5", None, "目标波动 5%"),
    ("bal5_meal", "五资产（豆粕） · balanced-5", U5, "balanced-5", None, "目标波动 6% 限速"),
    ("guard4_meal", "五资产（豆粕） · guard-4", U5, "guard-4", None, "guard-4 加豆粕"),
    ("def5_512meal", "五资产（512890+豆粕） · defensive-5", U5_512, "defensive-5", None, "红利换 512890 + 豆粕"),
    ("bal5_512meal", "五资产（512890+豆粕） · balanced-5", U5_512, "balanced-5", None, "红利换 512890 + 豆粕"),
    ("guard4_512meal", "五资产（512890+豆粕） · guard-4", U5_512, "guard-4", None, "guard-4 + 512890 + 豆粕"),
    ("nasdaq_512meal", "五资产（512890+豆粕） · guard-nasdaq-4", U5_512, "guard-nasdaq-4", None, "纳指门 + 512890 + 豆粕"),
    ("def5_base", "标准四资产 · 目标波动 5%", U4, "defensive-5", None, "四资产目标波动 5%"),
    ("def5_512", "512890 四资产 · 目标波动 5%", U4_512, "defensive-5", None, "512890 目标波动 5%"),
    ("guard4_spx", "纳指→标普 513500 · guard-4", U4_SPX, "guard-4", None, "已知对照"),
    ("guard4_10y", "地方债→十年国债 511260 · guard-4", U4_10Y, "guard-4", "511260", "已知对照"),
]

SHORT_COMBOS = [
    ("561580 四资产 · guard-4", U4_561, "guard-4", None),
    ("561580 四资产 · classic-4", U4_561, "classic-4", None),
]


def annual_returns(result, cfg):
    equity = result.equity
    returns = equity.pct_change()
    returns.iloc[0] = equity.iloc[0] / cfg.initial_cash - 1
    annual = (1 + returns).groupby(returns.index.year).prod() - 1
    return {str(year): round(100 * value, 2) for year, value in annual.items()}


def main():
    baseline_cfg, baseline_res, _, _ = m.run("guard-4", U4)
    rows, nav = [], {}
    for key, label, universe, preset, bond, note in COMBOS:
        cfg, result, (close, actions), status = m.run(preset, universe, bond=bond)
        if result is None:
            print(f"FAILED {key}: {status}")
            continue
        row = dict(key=key, label=label, preset=preset, universe=" ".join(universe), note=note,
                   status=status, **m.stats(result, cfg))
        watch = [s for s in ("512890", "515100", "159985") if s in result.weights.columns]
        for symbol in watch:
            row[f"avg_{symbol}"] = 100 * result.weights[symbol].mean()
        if result.equity.index.equals(baseline_res.equity.index):
            wins, total = m.rolling_wins(result, baseline_res, cfg)
            row["wins"], row["rolling"] = wins, total
        if row["v2"] is not None:
            _, stress, _, _ = m.run(preset, universe, bond=bond, start=cfg.start,
                                    initial_cash=100_000, slippage_bps=10)
            if stress is not None:
                row["stress_v2"] = stress.metrics["scorecard_v4"]["total"]
        row.update({f"ret_{y}": v for y, v in annual_returns(result, cfg).items()})
        rows.append(row)
        equity = result.equity / cfg.initial_cash
        nav[key] = {
            "label": label,
            "dates": [str(d.date()) for d in equity.index],
            "values": [round(float(v), 5) for v in equity],
        }
        print(f"{key:16s} {label:36s} v2 {row['v2']} v3 {row['v3']} cagr {row['cagr']:.2f} "
              f"mdd {row['mdd']:.2f} sharpe {row['sharpe']:.2f} to {row['turnover']:.0f} "
              f"stress {row.get('stress_v2')} wins {row.get('wins')}/{row.get('rolling')}")

    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "final_compare.csv", index=False)
    (FOLDER / "final_nav.json").write_text(json.dumps(nav, ensure_ascii=False), encoding="utf8")

    short = []
    for label, universe, preset, bond in SHORT_COMBOS:
        cfg, result, _, status = m.run(preset, universe, bond=bond)
        if result is None:
            print("FAILED short", label, status)
            continue
        row = dict(label=label, preset=preset, universe=" ".join(universe), status=status,
                   **m.stats(result, cfg))
        short.append(row)
        print(f"short {label:32s} start {row['start']} days {row['days']} cagr {row['cagr']:.2f} "
              f"mdd {row['mdd']:.2f} v2 {row['v2']}")
    pd.DataFrame(short).to_csv(FOLDER / "final_compare_short.csv", index=False)


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    main()
