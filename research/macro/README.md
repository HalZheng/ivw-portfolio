# research/macro：实际利率与股债性价比（首轮）

报告：[docs/MACRO.md](../../docs/MACRO.md)。本目录只做研究，不改默认预设。

## 数据缓存（`out/research/`，被 git 忽略）

| 文件 | 来源 | 获取方式 |
|---|---|---|
| `_ust_real_yield.csv`（及 `_ust_real_YYYY.csv`） | 美国财政部每日实际收益率曲线（10 YR） | `https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all?type=daily_treasury_real_yield_curve&field_tdr_date_value={year}&page&_format=csv`，2003–2026 逐年 |
| `_em_treasury_yield.csv` | 东方财富 `RPTA_WEB_TREASURYYIELD`（中/美 2/5/10/30 年国债收益率及 10Y-2Y 利差） | `https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_TREASURYYIELD&columns=ALL&pageSize=500&pageNumber={p}&sortColumns=SOLAR_DATE&sortTypes=-1`，共 19 页 |
| `_csi_000922.csv` / `_csi_H00922.csv` | 中证红利指数价格 / 全收益（股息率代理） | `https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={code}&startDate=20041201&endDate=20261231` |
| `_csi_000015.csv` | 上证红利价格指数（备用，未用于主结果） | 同上；对应全收益 `_csi_H00015.csv` 为仓库原有缓存（仅到 2014） |
| `_csi_000922_full.csv` | 中证红利日线（含 `peg` 市盈率，E/P 备用；PE 从 2011-06 起） | 同上 index-perf 接口全字段 |
| `_csi_000922_indicator.xls` | 中证官方近 20 日估值（D/P1、D/P2、PE），用于校验股息率代理 | `https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/indicator/000922indicator.xls` |
| `_y_SPY.json` | 仓库原有 Yahoo SPY 日线缓存（复权/收盘价，SPY 股息率代理） | 既有研究脚本生成 |

- 美国实际收益率列 `10 YR`；东方财富字段映射：中国 2/5/10/30 年 = `EMM00588704` / `EMM00166462` / `EMM00166466` / `EMM00166469`，美国 2/5/10/30 年 = `EMG00001306` / `EMG00001308` / `EMG00001310` / `EMG00001312`。完整映射见 `macro_core.load_treasury`。
- 股息率代理：`(1 + 全收益日收益) / (1 + 价格日收益) − 1` 的 252 个交易日滚动和（百分比）。中证红利用 000922 / H00922，SPY 用 Yahoo `adjclose` / `close`。
- 股债利差 = 股息率 − 前一交易日 10 年期国债收益率。

## 脚本

| 脚本 | 作用 | 产物 |
|---|---|---|
| `macro_core.py` | 数据读取、实际利率 z / 股债利差 z 信号、三种叠加与目标校验 | — |
| `run_china.py` | 主样本 515450 与 2015–2020 早期代理的 66 组网格 | `out/research/macro_china.csv` |
| `run_external.py` | 美股 TLT/IEF 池与 A 股 2005–2014 代理同网格 | `out/research/macro_external.csv` |
| `check_causality.py` | 截断历史重算三种叠加（最大差 0） | 终端输出 |
| `summarize.py` | 首轮汇总五面板、信号相关性与代表配置自举 | `research/macro/results/summary.json` |
| `run_second_china.py` | 第二轮（防守/风险预算、实际利率水平、分位/极端 ERP、中国实际利率）中国两面板 91 组 | `out/research/macro2_china.csv` |
| `run_second_external.py` | 第二轮外部三面板（美股 61 组、A股 2005–2014 共 91 组） | `out/research/macro2_external.csv` |
| `run_neighbors.py china|external` | 分位数版 ERP 邻域（W 800–1200、λ、delta/阈值） | `out/research/macro2_neighbors_*.csv` |
| `summarize_second.py` | 第二轮汇总与代表候选自举 | `research/macro/results/summary_second.json` |
| `check_causality_second.py` | 第二/三轮叠加的截断因果检验（最大差 0） | 终端输出 |
| `run_third_china.py` / `run_third_external.py` | 第三轮 ERP 精修：部分窗口 min250、平滑 smooth=2/3/4、死区 band、E/P 版本 | `out/research/macro3_{china,external}.csv` |
| `run_trend_filter.py china\|external` | 分红资产价格 >200 日均线过滤的 ERP 变体 | `out/research/macro4_{china,external}.csv` |
| `run_smooth_neighbors.py china\|external` | 平滑版 ERP 邻域 W 800/1000/1200 × smooth 2/3/4 × λ 0.15/0.2/0.3 | `out/research/macro4_smooth_{china,external}.csv` |
| `summarize_third.py` | 第三轮汇总与代表候选自举/压力 | `research/macro/results/summary_third.json` |
| `run_final_erp.py` | 96 组细网格 + 逐年收益差（W 750–1500 × smooth 2/3/4/6 × λ 0.2–0.5） | `out/research/macro_final_erp.csv` |
| `summarize_final.py` | 最终参数 W1250/smooth4/λ0.30 逐年对比与外部/压力场景 | `research/macro/results/summary_final.json` |

## 首轮结果要点

- 五面板基线 v4：主样本 82.52、早期代理 66.25、美股 TLT 43.09、美股 IEF 44.32、A 股 2005–2014 45.19。
- 三个家族（`ry_gold_growth` 24 组、`ry_risk_vs_bond` 24 组、`erp_tilt` 18 组）中，**0 组**在五面板全部非负；各面板平均 Δv4 基本为负。
- 信号关系仍以同期为主：实际利率 z60 与黄金/纳指/债券同月相关约 −0.15 至 −0.38，次月相关 |r| ≤ 0.16；股债利差 z500 对红利−债券次月相对收益的相关在早期代理 +0.27、主样本 −0.07、美股 −0.01。
- 第二轮（按建议换用法）：风险预算/防守与“中国实际利率（10Y−CPI）”全部为负；唯一值得记录的是**分位数版股债性价比**（`erp_pct`），中国三面板稳定为正（年化 +0.25–0.52pp，t 1.2–2.2，3 组参数五面板全非负），但外部面板 2006–2009 冷启动覆盖不到、美股 2022 年后逐年为负、λ=0.2 时 A 股 2005–2014 翻负，仅列为研究线索，不改默认。
- 中国 CPI 数据：`_em_cpi.csv`（东方财富 `RPT_ECONOMY_CPI`，2008-01 起，按发布滞后 9 天生效）；PPI 另存 `_em_ppi.csv`（2006-01 起，未使用）。
- 第三轮（股债性价比专项）：补 2007–2009 覆盖后美股池转负（外部检验失败）；平滑版 `erp_smooth`（W1000、smooth=3、λ=0.30、完整窗口）五个面板全正（A股 2005–2014 +2.31 / 主 +0.49 / 早期 +0.62 / IEF +0.93 / TLT +0.49），λ=0.30 的 9 个邻域格全部五面板为正，但仅从 2009 年后开始（冷启动）、美股 2022 后逐年负、A股 2005–2014 主要靠 2014 单年、λ=0.2 在该面板翻负、5 万账户主样本 −0.09、回撤略加深；仍不进入默认，仅作为研究观察候选规格。
- 官方股息率校验：2026-12-25 中证红利 D/P1 4.47% vs 代理 4.42%，近 20 日均差 −0.12pp。
- 最终按“逐年总提升”口径选出的参数：**W=1250 交易日、smooth=4、λ=0.30**；11/12 年正贡献（唯一负年是 2022 −0.29pp），11 个完整年均 +0.42pp/年，主样本年化 13.55→13.94%、v4 82.52→83.04，早期 9.89→10.31%、66.25→66.63；代价是最大回撤 −4.25→−4.75%、夏普 2.13→2.03、5 万整手主样本 v4 −0.05。外部 TLT/IEF/A股 2005–2014 分别 +0.43/+0.65/+1.93。仍是样本内选参，未改默认，建议作为独立观察候选。
- 详见 `docs/MACRO.md` 与 `results/summary.json`、`summary_second.json`、`summary_third.json`、`summary_final.json`。
