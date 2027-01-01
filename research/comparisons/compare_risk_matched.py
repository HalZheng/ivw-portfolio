"""固定 v4 口径的等权 / 同风险对照。

问题：策略相对"什么都不算"的等权，以及把风险水平调到与策略接近的等权
组合，收益和回撤差多少？包含三个样本设置：

- ``current_ivw``：近期 2021-01-04..2026-11-30，512890 池
  （511270 / 512890 / 518880 / 513100），参照 ``ivw``（classic-4）。
- ``current_default``：近期 2021-01-04..2026-11-30，515450 池
  （511270 / 515450 / 518880 / 513100），参照 ``default``（当前默认预设
  ``guard-4-515450``：多窗口相关性调整 + 高波动防守，红利腿 515450）。
- ``early_proxy``：早期 2015-01-05..2020-12-31，代理池
  （511010 / 510880 / 518880 / 513100），参照 ``ivw``（classic-4 代理）
  与 ``guard4_proxy``（guard-4 规则早期代理）。515450 只有 2020 年以来
  历史，因此默认预设只在近期样本出现，早期只能检验 guard-4 规则本身。

口径与 docs/CANDIDATES.md 一致：v4 评分、100 万元、10% 目标现金、月末信号
次日开盘、单边万五最低 5 元、100 份整手、现金年化 1.5%。

对照定义（每个参照策略各自对齐各自的等权网格）：

- ``equal``：风险预算 90% 在池内四只资产间平分（每只 22.5%），现金 10%。
- ``equal_volmatch`` / ``equal_mddmatch``：等权风险预算乘以 k（少掉的仓位
  留现金），在 k 网格（0.20..1.00，步长 0.025）中事后挑出年化波动 /
  最大回撤最接近参照策略的一档。k 用全样本对齐，只回答"同风险下收益差
  多少"，不是可交易策略。

所有对照的 min_cash_ratio 统一设为 5%：目标现金仍是 10%，但近似恒定权重的
等权组合在权重漂移后常常只差一点现金，小额卖单会被 min_trade 拦截并触发
10% 现金硬下限（CASH_FLOOR_BREACH）。留出硬下限空间对参照策略影响很小：
classic-4 近期 v4 仍是 73.85，早期 61.11 -> 60.97；default 82.52 -> 82.56；
guard-4 早期代理 66.25 不变。

运行（任意目录均可）：``python research/comparisons/compare_risk_matched.py``

输出：``out/research/risk_matched_results.csv`` 与 ``risk_matched_grid.csv``。
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "research" / "comparisons"))

from compare_asset_swaps import universe_panel  # noqa: E402
from compare_defense import market_sample  # noqa: E402
from ivw.backtest import (  # noqa: E402
    load_backtest_config,
    run_backtest,
    with_preset,
)
from ivw.data import build_total_return  # noqa: E402
from ivw.strategy import weights_from_vol  # noqa: E402

FOLDER = ROOT / "out" / "research"
CURRENT_IVW_UNIVERSE = ("511270", "512890", "518880", "513100")
CURRENT_DEFAULT_UNIVERSE = ("511270", "515450", "518880", "513100")
EARLY_SYMBOLS = ("511010", "510880", "518880", "513100")
TARGET_CASH = 0.10
RISKY_BUDGET = 1.0 - TARGET_CASH
MIN_CASH_FLOOR = 0.05
GRID = tuple(round(0.20 + 0.025 * i, 3) for i in range(33))


def relax_floor(cfg):
    return replace(cfg, strategy=replace(cfg.strategy, min_cash_ratio=MIN_CASH_FLOOR))


def base_config():
    return load_backtest_config(ROOT / "config" / "backtest.yaml", apply_preset=False)


def make_config(symbols: tuple[str, ...], start: str, end: str):
    cfg = replace(base_config(), universe=tuple(symbols), start=pd.Timestamp(start),
                  end=pd.Timestamp(end), end_latest=False,
                  initial_cash=1_000_000, slippage_bps=0)
    return relax_floor(cfg)


def ivw_targets(total: pd.DataFrame, symbols: tuple[str, ...]):
    vol = total[list(symbols)].pct_change(fill_method=None).rolling(60).std()

    def targets(day):
        window = vol.loc[day, list(symbols)].astype(float)
        if window.isna().any():
            raise ValueError(f"60 日波动窗口不足: {day.date()}")
        return weights_from_vol(window, 0.50, TARGET_CASH)

    return targets


def equal_targets(symbols: tuple[str, ...], k: float):
    weights = {symbol: RISKY_BUDGET * k / len(symbols) for symbol in symbols}
    weights["CASH"] = 1.0 - RISKY_BUDGET * k
    return lambda day: dict(weights)


def setup_current_ivw() -> dict:
    close, opening, actions, digest = universe_panel(CURRENT_IVW_UNIVERSE)
    total = build_total_return(close, actions)
    cfg = make_config(CURRENT_IVW_UNIVERSE, "2021-01-04", "2026-11-30")
    return dict(
        sample="current_ivw", period="近期", universe=CURRENT_IVW_UNIVERSE,
        cfg=cfg, close=close, opening=opening, actions=actions, digest=digest,
        refs=[("ivw", cfg, ivw_targets(total, CURRENT_IVW_UNIVERSE))],
    )


def setup_current_default() -> dict:
    close, opening, actions, digest = universe_panel(CURRENT_DEFAULT_UNIVERSE)
    preset = with_preset(base_config(), ROOT, "guard-4-515450", execute="next_open")
    cfg_default = relax_floor(replace(
        preset, universe=CURRENT_DEFAULT_UNIVERSE,
        start=pd.Timestamp("2021-01-04"), end=pd.Timestamp("2026-11-30"),
        end_latest=False, initial_cash=1_000_000, slippage_bps=0,
    ))
    cfg_equal = make_config(CURRENT_DEFAULT_UNIVERSE, "2021-01-04", "2026-11-30")
    return dict(
        sample="current_default", period="近期", universe=CURRENT_DEFAULT_UNIVERSE,
        cfg=cfg_equal, close=close, opening=opening, actions=actions, digest=digest,
        refs=[("default", cfg_default, None)],
    )


def setup_early() -> dict:
    symbols = list(EARLY_SYMBOLS)
    cfg_ivw, close, opening, actions, _, _, _, _, digest = market_sample(symbols, True)
    events = actions[actions.symbol.isin(symbols)]
    total = build_total_return(close, events)
    cfg_ivw = relax_floor(cfg_ivw)
    guard = with_preset(base_config(), ROOT, "guard-4", execute="next_open")
    cfg_guard = relax_floor(replace(
        guard, universe=EARLY_SYMBOLS,
        strategy=replace(guard.strategy, bond=EARLY_SYMBOLS[0]),
        start=pd.Timestamp("2015-01-05"), end=pd.Timestamp("2020-12-31"),
        end_latest=False, initial_cash=1_000_000, slippage_bps=0,
    ))
    return dict(
        sample="early_proxy", period="早期", universe=EARLY_SYMBOLS,
        cfg=cfg_ivw, close=close, opening=opening, actions=events, digest=digest,
        refs=[("ivw", cfg_ivw, ivw_targets(total, EARLY_SYMBOLS)),
              ("guard4_proxy", cfg_guard, None)],
    )


def evaluate(ctx: dict, cfg, name: str, targets, *, k=None, reference="",
             matched_on="") -> dict:
    result = run_backtest(cfg, ctx["close"], ctx["opening"], ctx["actions"], ctx["digest"],
                          research_targets=targets)
    metrics = result.metrics
    card = metrics["scorecard_v4"]
    values = card["values"]
    weights = result.weights
    mdd = metrics["max_drawdown"]
    row = dict(
        sample=ctx["sample"], period=ctx["period"], universe="+".join(cfg.universe),
        strategy=name, reference=reference, matched_on=matched_on, k=k,
        start=cfg.start.date().isoformat(), end=cfg.end.date().isoformat(),
        days=len(result.equity), v4=card["total"],
        cagr_pct=round(100 * metrics["cagr"], 2),
        vol_pct=round(100 * metrics["annual_volatility"], 2),
        mdd_pct=round(100 * mdd, 2),
        sharpe=round(metrics["sharpe"], 2),
        calmar=round(metrics["cagr"] / abs(mdd), 2) if mdd else None,
        turnover_pct=round(100 * metrics["annual_turnover"], 1),
        worst_year_pct=round(100 * values["worst_year"], 2),
        worst3_pct=round(100 * values["worst_three_year_cagr"], 2),
        underwater=int(values["longest_underwater"]),
        es1_pct=round(100 * values["es_1"], 3),
        avg_cash_pct=round(100 * float(weights["CASH"].mean()), 1),
        fingerprint=ctx["digest"],
    )
    for symbol in cfg.universe:
        row[f"avg_{symbol}_pct"] = round(100 * float(weights[symbol].mean()), 1)
    return row


def run_setup(ctx: dict) -> tuple[list[dict], list[dict]]:
    universe = ctx["universe"]
    grid = [evaluate(ctx, ctx["cfg"], "equal", equal_targets(universe, k), k=k)
            for k in GRID]
    frame = pd.DataFrame(grid)
    rows = [next(row for row in grid if row["k"] == 1.0)]
    for name, cfg_ref, targets in ctx["refs"]:
        ref = evaluate(ctx, cfg_ref, name, targets)
        rows.append(ref)
        for metric, label, matched_on in (("vol_pct", "equal_volmatch", "vol"),
                                          ("mdd_pct", "equal_mddmatch", "mdd")):
            pick = frame.loc[(frame[metric] - ref[metric]).abs().idxmin()].to_dict()
            if pick["k"] in (GRID[0], GRID[-1]):
                print(f"  [提示] {ctx['sample']} / {name} 的 {matched_on} 匹配落在 "
                      f"k 网格边界 {pick['k']}，请谨慎解读")
            pick.update(strategy=label, reference=name, matched_on=matched_on)
            rows.append(pick)
    first = rows[0]
    print(f"\n=== {ctx['sample']}  {first['start']}..{first['end']}  "
          f"{first['universe']}  数据指纹 {ctx['digest']} ===")
    return rows, grid


def show(rows: list[dict]) -> None:
    display = []
    for row in rows:
        label = row["strategy"]
        if row["reference"]:
            label = f"{row['strategy']}({row['reference']})"
        display.append({
            "策略": label,
            "k": "" if pd.isna(row["k"]) else f"{row['k']:.3f}",
            "v4": row["v4"], "年化%": row["cagr_pct"], "年化波动%": row["vol_pct"],
            "最大回撤%": row["mdd_pct"], "夏普": row["sharpe"], "Calmar": row["calmar"],
            "年换手%": row["turnover_pct"], "平均现金%": row["avg_cash_pct"],
        })
    print(pd.DataFrame(display).to_string(index=False))
    by_key = {(row["strategy"], row["reference"]): row for row in rows}
    for row in rows:
        if row["matched_on"] not in ("vol", "mdd"):
            continue
        ref = by_key[(row["reference"], "")]
        label = "同波动等权" if row["matched_on"] == "vol" else "同回撤等权"
        print(f"  {row['reference']} 减{label} (k={row['k']}): "
              f"年化 {ref['cagr_pct'] - row['cagr_pct']:+.2f}pp, "
              f"v4 {ref['v4'] - row['v4']:+.2f}, "
              f"回撤 {ref['mdd_pct'] - row['mdd_pct']:+.2f}pp, "
              f"夏普 {ref['sharpe'] - row['sharpe']:+.2f}")


def main() -> None:
    os.chdir(ROOT)
    FOLDER.mkdir(parents=True, exist_ok=True)
    results, grid_rows = [], []
    for builder in (setup_current_ivw, setup_current_default, setup_early):
        ctx = builder()
        rows, grid = run_setup(ctx)
        show(rows)
        results.extend(rows)
        grid_rows.extend(grid)

    pd.DataFrame(results).to_csv(FOLDER / "risk_matched_results.csv", index=False)
    pd.DataFrame(grid_rows).to_csv(FOLDER / "risk_matched_grid.csv", index=False)
    print(f"\n已写出 {FOLDER / 'risk_matched_results.csv'}")
    print(f"已写出 {FOLDER / 'risk_matched_grid.csv'}")


if __name__ == "__main__":
    main()
