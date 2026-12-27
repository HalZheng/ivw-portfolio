# research/dollar：美元指数（DXY）叠加研究

入口文档：[docs/DOLLAR.md](../../docs/DOLLAR.md)。本目录只做研究，不修改默认预设或生产策略。

## 数据

- 美元指数：Yahoo `DX-Y.NYB` 日线 JSON，保存为 `out/research/_y_DXY.json`（`out/` 被 `.gitignore` 忽略）。可用以下地址获取：
  `https://query1.finance.yahoo.com/v8/finance/chart/DX-Y.NYB?period1=0&period2=1800000000&interval=1d`
  Yahoo 的 DXY 时间戳是 05:00 UTC（00:00 美东），按 UTC 日期即为交易日；`dxy_core.load_dxy()` 已按此处理并去重、去空。
- 其余 ETF/美股/汇率缓存沿用 `out/research/` 下已有文件（由仓库既有研究脚本生成）。
- 决策时点口径：对日期 `d` 只使用**严格早于 d** 的最后一个 DXY 收盘（`dxy_core._asof_strictly_before`）；A 股月末 15:00 收盘时美股当日尚未开始，美股池也统一用前一日做保守处理。

## 脚本

| 脚本 | 作用 | 产物（`out/research/`，除 summary 外） |
|---|---|---|
| `dxy_core.py` | DXY 读取、严格前值对齐、动量/波动/滚动相关/β、三种叠加（tilt / derisk / corrpen / defense）、合法性检查 | — |
| `dxy_external.py` | 三个外部检验面板（美股 TLT/IEF 池、A 股 2005–2014 代理）的 ctx 与执行 | — |
| `describe.py` | 四个标的与 DXY 的日/21 日/月度相关、β、R²、滚动区间、汇率分解、长期预测回归 | `dollar_describe.json` |
| `check_causality.py` | 截断历史重算，验证叠加不使用未来数据（最大差 0） | 终端输出 |
| `sweep_china.py` | 算法一（tilt）144 组 + 算法二（derisk）96 组 + defense 12 组，主样本与早期代理 | `dollar_sweep_china.csv` |
| `sweep_external.py` | 代表候选在三个外部面板 | `dollar_sweep_external.csv` |
| `sweep_external_neighbors.py` | β 倾斜邻域（scope 2 × w 2 × m 3 × λ 3）在三个外部面板 | `dollar_sweep_external_neighbors.csv` |
| `sweep_corrpen_china.py` | 算法三（静态 DXY 相关性罚项）中国两面板 48 组网格 | `dollar_sweep_corrpen_china.csv` |
| `sweep_corrpen_external.py` | 算法三外部三面板同网格 | `dollar_sweep_corrpen_external.csv` |
| `summarize_results.py` | 汇总五个面板基线、网格统计、候选细节与自举区间 | `research/dollar/results/summary.json`（随仓库提交） |

运行顺序即上表顺序；主结论与表格见 `docs/DOLLAR.md`。

## 结果摘要

- 五面板基线 v4：主样本 515450 = 82.52，早期代理 = 66.25，美股 TLT = 43.09，美股 IEF = 44.32，A 股 2005–2014 = 45.19。
- 算法一（tilt）：两段平均 Δv4 为 −0.04 / −0.06，参数差异大，外部多数在 ±0.2 分内；不成立。
- 算法二（derisk / defense）：整体为负，外部 TLT/CN 显著变差（−2 分级别）；不成立。
- 算法三（corrpen）：48 组中 7 组五面板全非负，集中在 w=20–60、γ<0，实质是轻微减配黄金；年化差 +0.04–0.13pp，`t` 0.4–1.1，CI 含 0，邻域符号不稳定；不采纳。
- 详见 `docs/DOLLAR.md` 与 `results/summary.json`。
