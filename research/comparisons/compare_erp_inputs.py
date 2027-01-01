"""第 3 题：ERP 的 +0.47pp 是真信号，还是股息率代理估出来的巧合？（只读研究脚本）

做法：保持生产策略与参数完全不变（W1250 / smooth4 / λ0.30 / 仅红利 vs 债），
只替换 `IVW_ERP_INPUTS` 指向的每日股债利差序列，比较各口径相对「无 ERP 叠加」
（`guard-4-515450`）与主样本默认（`guard-4-515450-erp`）的成绩差。

替代输入：
- base：现行 000922/H00922 252 日全收益−价格代理（应精确复现 v4 83.09）
- shift：现行代理 + 官方 D/P1 的 20 日平均水平偏差（检验常数偏移是否影响分位）
- sse252：上证红利 000015/H00015 252 日代理（独立指数）
- sse504 / sse126：上证红利 504 / 126 日窗口
- csi504 / csi126：中证红利 504 / 126 日窗口
- ep_csi：中证官网 000922 估值字段 `peg` 的倒数 E/P（官方估值，非全收益反推）

另输出代理 vs 官方 D/P1/D/P2（000922 与 000015 各 20 日）的对照统计。

用法：`.venv/Scripts/python.exe research/comparisons/compare_erp_inputs.py`
产物写 `out/research/erp_inputs/`（gitignored），不改生产代码与默认输入文件。
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

from ivw.backtest import _snapshot_frames, load_backtest_config, run_backtest, with_preset
from ivw.macro import _load_spread, load_spread

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "out/research"
DIR = OUT / "erp_inputs"
START, END = pd.Timestamp("2021-01-04"), pd.Timestamp("2026-11-30")


def _csi(path: Path, col: str = "close") -> pd.Series:
    df = pd.read_csv(path)
    date_col = "tradeDate" if "tradeDate" in df.columns else df.columns[0]
    s = pd.to_numeric(df.set_index(pd.to_datetime(df[date_col]).dt.normalize())[col], errors="coerce")
    return s[~s.index.duplicated(keep="last")].dropna().sort_index()


def _trailing(price: pd.Series, total: pd.Series, window: int = 252,
              min_periods: int = 200) -> pd.Series:
    idx = price.index.intersection(total.index)
    rp = price.loc[idx].pct_change(fill_method=None)
    rt = total.loc[idx].pct_change(fill_method=None)
    return ((1 + rt) / (1 + rp) - 1).rolling(window, min_periods=min(min_periods, window)).sum() * 100


def _ensure_sse_total() -> Path:
    """完整 H00015 全收益序列；本地 _csi_H00015.csv 只到 2014 年（早期面板用）。"""
    path = OUT / "_csi_H00015_full.csv"
    if path.is_file():
        return path
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    from update_macro_erp import _csi_close
    s = _csi_close("H00015", "20041201", pd.Timestamp.today().strftime("%Y%m%d"))
    pd.DataFrame({"tradeDate": s.index.strftime("%Y-%m-%d"), "close": s.to_numpy()}).to_csv(path, index=False)
    return path


def official_check(base_dy: pd.Series, sse_dy: pd.Series) -> None:
    print("=== 官方股息率短窗口对照（各 20 日）===")
    for code, proxy in (("000922 中证红利", base_dy), ("000015 上证红利", sse_dy)):
        off = pd.read_excel(OUT / f"_csi_{code[:6]}_indicator.xls")
        off["date"] = pd.to_datetime(off["日期Date"].astype(str)).dt.normalize()
        off = off.set_index("date").sort_index()
        for field in ("股息率1（总股本）D/P1", "股息率2（计算用股本）D/P2"):
            ref = pd.to_numeric(off[field], errors="coerce").dropna()
            p = proxy.reindex(ref.index)
            ok = p.notna()
            diff = (p[ok] - ref[ok])
            print(f"{code} {field[-4:]}: n={int(ok.sum())} 均差(代理−官方)={diff.mean():+.3f}pp "
                  f"相关={p[ok].corr(ref[ok]):.3f} 最大绝对差={diff.abs().max():.3f}pp")
    ok = base_dy.index.intersection(sse_dy.index)
    print(f"两代理全历史相关（000922 vs 000015）: {base_dy.loc[ok].corr(sse_dy.loc[ok]):.3f} "
          f"({len(ok)} 日)")
    a = pd.read_excel(OUT / "_csi_000922_indicator.xls").set_index("日期Date")["股息率1（总股本）D/P1"]
    b = pd.read_excel(OUT / "_csi_000015_indicator.xls").set_index("日期Date")["股息率1（总股本）D/P1"]
    print(f"两官方 D/P1 20 日相关: {a.corr(b):.3f}")


def main() -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    os.environ.pop("IVW_ERP_INPUTS", None)
    base_spread = load_spread()
    cn10 = pd.read_csv(ROOT / "data/macro/cn_erp_inputs.csv", parse_dates=["date"])
    cn10 = pd.to_numeric(cn10.set_index("date")["cn10_yield"], errors="coerce").dropna().sort_index()
    prior10 = cn10.reindex(base_spread.index, method="ffill").shift(1)

    p922, t922 = _csi(OUT / "_csi_000922.csv"), _csi(OUT / "_csi_H00922.csv")
    p015, t015 = _csi(OUT / "_csi_000015.csv"), _csi(_ensure_sse_total())
    dy922 = _trailing(p922, t922, 252)
    dy015 = _trailing(p015, t015, 252)
    official_check(dy922, dy015)

    # 官方 20 日 D/P1 与现行代理的平均水平偏差（仅作常数平移检验）
    off = pd.read_excel(OUT / "_csi_000922_indicator.xls")
    off["date"] = pd.to_datetime(off["日期Date"].astype(str)).dt.normalize()
    ref = pd.to_numeric(off.set_index("date")["股息率1（总股本）D/P1"], errors="coerce").dropna()
    shift = float((dy922.reindex(ref.index) - ref).mean())

    candidates: dict[str, pd.Series] = {
        "base": base_spread,
        "shift": base_spread - shift,
        "csi504": _trailing(p922, t922, 504) - prior10,
        "csi126": _trailing(p922, t922, 126) - prior10,
        "sse252": dy015 - prior10,
        "sse504": _trailing(p015, t015, 504) - prior10,
        "sse126": _trailing(p015, t015, 126) - prior10,
    }
    peg = _csi(OUT / "_csi_000922_full.csv", "peg")
    ep = (100.0 / peg).dropna()
    candidates["ep_csi"] = ep - cn10.reindex(ep.index, method="ffill").shift(1)

    close, op, actions, fp = _snapshot_frames(ROOT / "data/snapshot/latest")
    from dataclasses import replace
    base_cfg = replace(with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                                   ROOT, "guard-4-515450-erp", execute="next_open"), start=START, end=END)
    plain_cfg = replace(with_preset(load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False),
                                    ROOT, "guard-4-515450", execute="next_open"), start=START, end=END)

    def run(cfg) -> dict:
        res = run_backtest(cfg, close, op, actions, fp)
        m = res.metrics
        return {"v4": m["scorecard_v4"]["total"], "cagr": m["cagr"] * 100,
                "mdd": m["max_drawdown"] * 100, "sharpe": m["sharpe"],
                "turn": m["annual_turnover"] * 100, "equity": m["final_equity"]}

    plain = run(plain_cfg)
    print(f"\n=== 无 ERP 叠加基线 guard-4-515450：v4 {plain['v4']:.2f} / "
          f"年化 {plain['cagr']:.2f}% / 回撤 {plain['mdd']:.2f}% / 换手 {plain['turn']:.1f}% ===")
    print(f"{'输入口径':<12} {'有效起点':>11} {'v4':>7} {'Δvs无ERP':>9} {'年化':>8} {'Δ年化':>8} "
          f"{'回撤':>8} {'换手':>7} {'期末权益':>12}")
    print(f"{'无ERP':<12} {'-':>11} {plain['v4']:>7.2f} {0:>+9.2f} {plain['cagr']:>7.2f}% "
          f"{0:>+7.2f}pp {plain['mdd']:>7.2f}% {plain['turn']:>6.1f}% {plain['equity']:>12,.0f}")

    for name, spread in candidates.items():
        spread = spread.dropna().sort_index()
        spread = spread[~spread.index.duplicated(keep="last")]
        path = DIR / f"{name}.csv"
        pd.DataFrame({"date": spread.index.strftime("%Y-%m-%d"),
                      "spread": spread.to_numpy()}).to_csv(path, index=False)
        os.environ["IVW_ERP_INPUTS"] = str(path)
        _load_spread.cache_clear()
        try:
            m = run(base_cfg)
            q_start = spread.index[spread.index >= START - pd.offsets.DateOffset(years=6)]
            first = str(q_start[0].date()) if len(q_start) else str(spread.index[0].date())
            print(f"{name:<12} {first:>11} {m['v4']:>7.2f} {m['v4']-plain['v4']:>+9.2f} "
                  f"{m['cagr']:>7.2f}% {m['cagr']-plain['cagr']:>+7.2f}pp "
                  f"{m['mdd']:>7.2f}% {m['turn']:>6.1f}% {m['equity']:>12,.0f}")
        except Exception as exc:
            print(f"{name:<12} FAILED: {type(exc).__name__} {exc}")
        finally:
            os.environ.pop("IVW_ERP_INPUTS", None)
            _load_spread.cache_clear()
    print("\n注：Δvs无ERP 是与同口径无叠加版 guard-4-515450 的 v4 差；"
          "官方 20 日水平差经分位排序后基本不影响 q（见 shift 行）。")


if __name__ == "__main__":
    main()
