"""Alpha-beta study of the built-in presets against an A-share market proxy.

Run from the repository root:

    python research/comparisons/compare_alpha_beta.py

Reads every file in ``config/presets/*.yaml`` (the actual built-in strategies,
not hand-picked combinations) and runs each on its own universe over the
longest common history available. Writes:

- ``out/research/alpha_beta.json``: daily strategy returns, benchmark returns
  and metadata, consumed by the interactive quadrant chart.
- ``out/research/alpha_beta.csv``: full-sample alpha/beta statistics.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare_asset_swaps as m  # noqa: E402

FOLDER = Path("out/research")
PRESET_DIR = Path("config/presets")
START = "2020-07-06"
END = "2026-11-30"
BENCHMARKS = {"510300": "沪深300ETF", "510880": "中证红利ETF"}
ASSETS = {
    "511270": "地方债ETF", "512890": "红利低波ETF", "518880": "黄金ETF",
    "513100": "纳指ETF", "159985": "豆粕ETF", "561580": "央企红利ETF",
}
RF_ANNUAL = 0.015  # cash yield credited by the backtester

FAMILY = {
    "classic-4": "均衡", "adaptive-4": "目标波动", "fusion-4": "融合",
    "guard-4": "防守", "guard-cash-4": "防守", "guard-nasdaq-4": "防守",
    "guard-soe-4": "防守", "shrink-4": "相关性", "tail-4": "尾部",
    "defensive-5": "五资产", "balanced-5": "五资产", "regime-4": "状态",
}


def preset_specs():
    specs = []
    for path in sorted(PRESET_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf8"))
        specs.append((data["preset_id"], tuple(str(s) for s in data["universe"]),
                      data["strategy"]["type"]))
    return specs


def stats(returns: pd.Series, bench: pd.Series) -> dict:
    pair = pd.concat([returns.rename("r"), bench.rename("m")], axis=1).dropna()
    if len(pair) < 60:
        return {}
    r, market = pair["r"], pair["m"]
    rf = RF_ANNUAL / 252
    excess, market_excess = r - rf, market - rf
    var = market_excess.var(ddof=1)
    beta = float(excess.cov(market_excess) / var) if var > 0 else float("nan")
    alpha_daily = float(excess.mean() - beta * market_excess.mean())
    corr = float(r.corr(market))
    ann_return = float((1 + r).prod() ** (252 / len(r)) - 1)
    ann_vol = float(r.std(ddof=1) * np.sqrt(252))
    bench_return = float((1 + market).prod() ** (252 / len(market)) - 1)
    return {
        "days": len(pair), "beta": beta, "alpha": 100 * alpha_daily * 252,
        "corr": corr, "r2": corr ** 2,
        "ann_return": 100 * ann_return, "ann_vol": 100 * ann_vol,
        "bench_return": 100 * bench_return,
        "sharpe": (ann_return - RF_ANNUAL) / ann_vol if ann_vol > 0 else float("nan"),
        "te": 100 * float((r - market).std(ddof=1) * np.sqrt(252)),
        "ir": (float((r - market).mean() * 252) /
               float((r - market).std(ddof=1) * np.sqrt(252))) if float((r - market).std(ddof=1)) > 0 else float("nan"),
    }


def main():
    def return_series(code):
        frame = m.load_bars(code)
        series = frame["close_q"].astype(float).pct_change()
        series.index = series.index.strftime("%Y-%m-%d")
        return series

    bench_ret = {code: return_series(code) for code in BENCHMARKS}
    asset_ret = {code: return_series(code) for code in ASSETS}

    presets, rows = {}, []
    for preset, universe, strategy in preset_specs():
        if preset == "guard-soe-4":
            cfg, result, _, status = m.run(preset, universe)  # 561580 starts 2023-05
        else:
            cfg, result, _, status = m.run(preset, universe, start=START)
        if result is None:
            print(f"FAILED {preset}: {status}")
            continue
        equity = result.equity / cfg.initial_cash
        ret = equity / equity.shift(fill_value=1.0) - 1
        ret.index = pd.Index([str(d.date()) for d in ret.index], name="date")
        presets[preset] = {
            "label": preset, "family": FAMILY.get(preset, "其他"),
            "strategy": strategy, "universe": list(universe),
            "start": str(cfg.start.date()),
            "dates": list(ret.index),
            "returns": [round(float(v), 8) for v in ret],
        }
        row = dict(preset=preset, family=FAMILY.get(preset, "其他"), strategy=strategy,
                   universe=" ".join(universe), start=str(cfg.start.date()))
        for code, bench in bench_ret.items():
            row.update({f"{k}_{code}": v for k, v in stats(ret, bench).items()})
        rows.append(row)
        print(f"{preset:16s} start {cfg.start.date()} days {len(ret):4d} "
              f"alpha(300) {row['alpha_510300']:6.2f} beta(300) {row['beta_510300']:5.2f}")

    table = pd.DataFrame(rows).sort_values("alpha_510300", ascending=False)
    table.to_csv(FOLDER / "alpha_beta.csv", index=False)
    payload = {
        "meta": {
            "start": START, "end": END, "rf_annual": RF_ANNUAL,
            "benchmarks": {code: {
                "label": name,
                "dates": list(bench_ret[code].dropna().index),
                "returns": [round(float(x), 8) for x in bench_ret[code].dropna()],
            } for code, name in BENCHMARKS.items()},
            "assets": {code: {
                "label": name,
                "dates": list(asset_ret[code].dropna().index),
                "returns": [round(float(x), 8) for x in asset_ret[code].dropna()],
            } for code, name in ASSETS.items()},
            "note": "Built-in presets from config/presets; buy-and-hold benchmark is the ETF total-return (close_q).",
        },
        "presets": presets,
    }
    (FOLDER / "alpha_beta.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    print("wrote alpha_beta.json / alpha_beta.csv")


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    main()
