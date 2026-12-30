"""把「少折腾」研究产物渲染成自包含 HTML 对比报告（只读 CSV，不联网）。

用法：`.venv/Scripts/python.exe research/comparisons/render_trade_band_report.py`
输出：`out/research/trade_band/comparison.html`
"""

from __future__ import annotations

import html
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / "out/research/trade_band"
OUT = DIR / "comparison.html"

LABELS = {
    "base": "默认（不折腾）",
    "band01": "逐只限幅 ±1%",
    "band02": "逐只限幅 ±2%",
    "band03": "逐只限幅 ±3%",
    "band04": "逐只限幅 ±4%",
    "band05": "逐只限幅 ±5%",
    "band08": "逐只限幅 ±8%",
    "skip02": "整月跳过 <2%",
    "skip03": "整月跳过 <3%",
    "skip05": "整月跳过 <5%",
    "skip07": "整月跳过 <7%",
    "skip10": "整月跳过 <10%",
    "band02+skip03": "限幅 ±2% + 跳过 <3%",
    "band03+skip05": "限幅 ±3% + 跳过 <5%",
}

EXTERNAL = {
    "中国早期代理 2015–2020": {
        "none": (66.63, 10.31, 167, -6.90),
        "0.03": (66.98, 10.34, 159, -6.89),
        "0.05": (66.68, 10.19, 147, -6.89),
        "0.07": (65.93, 9.93, 131, -6.90),
        "0.10": None,
    },
    "美股 TLT 池 2006–2026": {
        "none": (43.52, 10.27, 131, -18.32),
        "0.03": (43.40, 10.18, 121, -18.55),
        "0.05": (44.01, 10.22, 114, -18.52),
        "0.07": (44.78, 10.23, 107, -18.08),
        "0.10": (44.25, 10.05, 100, -18.02),
    },
    "美股 IEF 池 2006–2026": {
        "none": (44.97, 9.13, 127, -15.47),
        "0.03": (44.92, 9.02, 118, -15.61),
        "0.05": (44.92, 9.14, 108, -15.74),
        "0.07": (44.52, 9.15, 102, -16.65),
        "0.10": (44.59, 9.03, 91, -16.50),
    },
    "A 股代理 2005–2014": {
        "none": (47.12, 7.26, 116, -12.39),
        "0.03": (47.94, 7.33, 110, -12.22),
        "0.05": (50.88, 7.53, 97, -11.92),
        "0.07": (43.04, 6.00, 90, -12.60),
        "0.10": (44.07, 6.20, 91, -12.65),
    },
}


def diff(v: float, digits: int = 2, suffix: str = "", plus: bool = True) -> str:
    cls = "up" if v > 1e-9 else ("down" if v < -1e-9 else "flat")
    text = f"{v:+.{digits}f}{suffix}" if plus else f"{v:.{digits}f}{suffix}"
    return f'<span class="{cls}">{text}</span>'


def table(headers: list[str], rows: list[list[str]], *, first_col: str = "name") -> str:
    head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(
            f'<td class="{first_col if i == 0 else "num"}">{cell}</td>'
            for i, cell in enumerate(row)
        ) + "</tr>"
        for row in rows
    )
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def main() -> None:
    frames = {s: pd.read_csv(DIR / f"{s}.csv") for s in ("main", "stress", "small")}
    annual = json.loads((DIR / "main_annual.json").read_text(encoding="utf-8"))
    base = frames["main"].iloc[0]
    b_stress = frames["stress"].iloc[0]
    b_small = frames["small"].iloc[0]

    parts: list[str] = []
    parts.append("""
<style>
:root{--bg:#13161b;--panel:#1b2027;--line:#2c333d;--fg:#e6e9ee;--muted:#9aa4b2;
--up:#ef6b6b;--down:#4fbf8b;--flat:#9aa4b2;--accent:#6ea8fe}
@media (prefers-color-scheme:light){:root{--bg:#f7f8fa;--panel:#fff;--line:#e1e5ea;
--fg:#1b2027;--muted:#5d6775;--up:#c62828;--down:#1b7f4b;--accent:#2b6cb0}}
*{box-sizing:border-box}body{margin:0;padding:28px 32px 48px;background:var(--bg);
color:var(--fg);font:13px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
h1{font-size:20px;font-weight:600;margin:0 0 6px}h2{font-size:15px;font-weight:600;margin:28px 0 10px}
p{margin:6px 0;color:var(--muted)}.lead{color:var(--fg);font-size:14px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0 8px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 16px;min-width:190px}
.card b{display:block;font-size:12px;color:var(--muted);font-weight:400;margin-bottom:4px}
.card span{font-size:15px;font-weight:600}.note{background:var(--panel);border:1px solid var(--line);
border-left:3px solid var(--accent);border-radius:8px;padding:12px 16px;margin:14px 0}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:10px;background:var(--panel)}
table{border-collapse:collapse;width:100%;min-width:880px;font-variant-numeric:tabular-nums}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
th{text-align:right;font-weight:600;color:var(--muted);background:var(--panel);position:sticky;top:0}
th:first-child,td.name{text-align:left;font-weight:500}
tr:last-child td{border-bottom:none}tbody tr:hover{background:rgba(127,127,127,.06)}
td.num{text-align:right}.up{color:var(--up);font-weight:600}.down{color:var(--down);font-weight:600}
.flat{color:var(--muted)}.tag{display:inline-block;padding:1px 6px;border-radius:4px;
border:1px solid var(--line);color:var(--muted);font-size:11px;margin-left:6px}
</style>
""")
    parts.append("<h1>「少折腾」相对默认策略的成绩差异</h1>")
    parts.append("<p class='lead'>默认 <b>guard-4-515450-erp</b> · 1600 日快照 · 2021-01-04..2026-11-30 · "
                 "100 万起步 · 月末信号次日开盘 · 单边万五最低 5 元 · 100 份整手 · 现金年化 1.5%</p>")
    parts.append("<div class='cards'>")
    for title, r in (("主样本（100 万）", base), ("压力（10 万 + 10bp）", b_stress), ("小资金（5 万）", b_small)):
        parts.append(f"<div class='card'><b>{title}</b><span>v4 {r['v4']:.2f}</span> · "
                     f"年化 {r['cagr']*100:.2f}% · 回撤 {r['max_drawdown']*100:.2f}%<br>"
                     f"<span style='font-size:12px;font-weight:400;color:var(--muted)'>"
                     f"换手 {r['turnover']*100:.1f}% · {int(r['trades'])} 笔 · 费用 {r['fees']:.0f} 元 · "
                     f"期末 {r['final_equity']:,.0f} 元</span></div>")
    parts.append("</div>")
    parts.append("<div class='note'>结论先说：<b>整月跳过</b>能少约 1/3 交易、省约 1000 元手续费，"
                 "但主样本 +0.98 分在跨市场外部检验里两正两负（A 股早期 −4.08），统计上和基线分不出高下；"
                 "<b>逐只限幅</b>会把风险仓位锁死（89.5%→24.7%），年化从 13.97% 崩到 2.63%，不可用。"
                 "红色=相对默认更好，绿色=更差（按国内涨红跌绿）。</div>")

    # 主样本完整表
    parts.append("<h2>一、主样本：14 种做法完整对比</h2>")
    headers = ["做法", "v4", "Δv4", "年化", "Δ年化", "最大回撤", "夏普", "年换手", "Δ换手",
               "笔数", "少交易", "费用(元)", "省费用", "平均风险仓", "期末权益", "月度差 [95%CI]"]
    rows = []
    for _, r in frames["main"].iterrows():
        rows.append([
            html.escape(LABELS[r["variant"]]),
            f"{r['v4']:.2f}", diff(r["dv4"]),
            f"{r['cagr']*100:.2f}%", diff(r["dcagr_pp"], 2, "pp"),
            f"{r['max_drawdown']*100:.2f}%", f"{r['sharpe']:.3f}",
            f"{r['turnover']*100:.1f}%", diff(r["dturnover_pp"], 1, "pp"),
            f"{int(r['trades'])}", diff(r["trades_saved_pct"]*100, 1, "%"),
            f"{r['fees']:.0f}", f"{r['fees_saved']:+.0f}",
            f"{r['risky']*100:.1f}%", f"{r['final_equity']:,.0f}",
            diff(r["monthly_mean_pp"], 3, "pp") + f" [{r['monthly_ci_lo_pp']:+.3f},{r['monthly_ci_hi_pp']:+.3f}]"
            if abs(r["monthly_mean_pp"]) > 1e-6 else "—",
        ])
    parts.append(table(headers, rows))
    parts.append("<p>月度差 = 该做法 − 默认的月收益差均值与 95% 置信区间（百分点）；区间跨 0 表示统计上分不出高低。"
                 "「平均风险仓」= 平均非现金权重，能看出逐只限幅为什么把组合锁死。</p>")

    # 三场景对照
    parts.append("<h2>二、三个资金/成本场景的代表差异</h2>")
    headers = ["场景 / 做法", "v4", "Δv4", "年化", "Δ年化", "最大回撤", "Δ回撤", "Δ换手",
               "笔数", "少交易", "省费用(元)", "期末权益"]
    rows = []
    for s, label in (("main", "主样本 100 万"), ("stress", "压力 10 万+10bp"), ("small", "小资金 5 万")):
        df = frames[s]
        ref = df.iloc[0]
        for v in ("base", "skip07", "skip05", "skip03", "skip10", "band05", "band01"):
            r = df[df.variant == v].iloc[0]
            rows.append([
                (label + " · " + LABELS[v]) if v == "base" else "　" + LABELS[v],
                f"{r['v4']:.2f}", diff(r["dv4"]),
                f"{r['cagr']*100:.2f}%", diff(r["dcagr_pp"], 2, "pp"),
                f"{r['max_drawdown']*100:.2f}%", diff((r["max_drawdown"]-ref["max_drawdown"])*100, 2, "pp"),
                diff(r["dturnover_pp"], 1, "pp"),
                f"{int(r['trades'])}", diff(r["trades_saved_pct"]*100, 1, "%"),
                f"{r['fees_saved']:+.0f}", f"{r['final_equity']:,.0f}",
            ])
    parts.append(table(headers, rows))

    # 分年收益差
    parts.append("<h2>三、主样本分年收益差（相对默认，百分点）</h2>")
    years = sorted(annual["base"])
    headers = ["做法"] + years + ["正/负年"]
    rows = []
    for v in ("skip07", "skip05", "skip03", "skip10", "band05", "band08", "band01"):
        diffs = [(annual[v][y] - annual["base"][y]) * 100 for y in years]
        rows.append([html.escape(LABELS[v])] + [diff(x, 2) for x in diffs] +
                    [f"{sum(x > 0 for x in diffs)}/{sum(x < 0 for x in diffs)}"])
    parts.append(table(headers, rows))
    parts.append("<p>skip07 六年 4 胜 2 负，2024 年大牛市落后 2.22pp——少交易在上涨行情里会少赚。</p>")

    # 外部面板
    parts.append("<h2>四、跨市场与早期历史：整月跳过的 Δv4</h2>")
    headers = ["外部面板", "默认 v4 / 年化 / 换手", "<3%", "<5%", "<7%", "<10%"]
    rows = []
    for name, data in EXTERNAL.items():
        ref = data["none"]
        cells = [f"{ref[0]:.2f} / {ref[1]:.2f}% / {ref[2]:.0f}%"]
        for delta in ("0.03", "0.05", "0.07", "0.10"):
            val = data[delta]
            cells.append("不可执行 (现金底线)" if val is None else
                         diff(val[0] - ref[0], 2) + f"<br><span style='font-size:11px;color:var(--muted)'>"
                         f"换手 {val[2]-ref[2]:+.0f}pp</span>")
        rows.append([html.escape(name)] + cells)
    parts.append(table(headers, rows))
    parts.append("<p>skip07（主样本最优）外部四面板两正两负，A 股 2005–2014 代理 −4.08；"
                 "skip10 在中国早期代理触发现金底线、无法执行。说明主样本的 +0.98 更像挑阈值挑出来的尖峰。</p>")

    parts.append("<h2>口径与复现</h2>")
    parts.append("<p>缓冲带以「上期实际执行目标按收盘价被动漂移后的权重」为中心；"
                 "现金需 ≥ 执行底线 +0.5pp、单只 ≤45% 才允许跳过，否则必须调仓。"
                 "月度差 95%CI 用 HAC(lag=2)。数据产物在 <code>out/research/trade_band/</code>。")
    parts.append("<p><code>PYTHONPATH=src .venv/Scripts/python.exe research/comparisons/compare_trade_band.py --scenario all</code><br>"
                 "<code>PYTHONPATH=src .venv/Scripts/python.exe research/comparisons/compare_trade_band_external.py</code><br>"
                 "<code>PYTHONPATH=src .venv/Scripts/python.exe research/comparisons/render_trade_band_report.py</code></p>")

    doc = ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
           "<meta name='viewport' content='width=device-width,initial-scale=1'>"
           "<title>少折腾相对默认策略的成绩差异</title></head><body>"
           + "\n".join(parts) + "</body></html>")
    OUT.write_text(doc, encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
