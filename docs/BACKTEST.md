# 回测口径

## 时间线

默认回测采用：

1. 月末最后一个上交所交易日收盘计算目标；
2. 下一交易日开盘执行；
3. 先卖后买；
4. 整手取整；
5. 保留现金底线和执行缓冲；
6. 扣除费用；
7. 每日收盘按现金 + 持仓市值计算权益。

`execute: close` 仅用于研究对照，报告会标记为不可执行口径。

## 目标权重

对每个标的计算最近 `lookback` 个有效交易日的日收益：

```text
r_t = 总收益指数_t / 总收益指数_{t-1} - 1
σ_i = std(r_i, ddof=1)
raw_i = (1 / σ_i) / Σ_j(1 / σ_j)
```

随后对 `raw` 做上限注水：

- 超过 `max_weight` 的资产固定在上限；
- 剩余权重在未封顶资产中重新归一化；
- 最终风险资产权重再乘以 `1 - target_cash_weight`；
- 现金权重为 `target_cash_weight`。

例如默认 `max_weight=50%`、目标现金 10% 时，单资产最高为总权益的 45%。

年化波动率 `σ × √252` 用于最低波动阈值判断；归一化时年化因子会约掉。

## 失败规则

以下情况默认停止整份计划或回测：

- 任一资产历史不足；
- 波动率非正或低于 0.5%；
- 信号日缺 bar；
- 执行日缺开盘价；
- 持仓估值缺收盘价；
- 资产池外存在无法估值的持仓；
- 现金底线被突破。

回测开始阶段因历史不足产生的 `INSUFFICIENT_HISTORY` 会记录为 `WARMUP_SKIP` 并保持现金；一旦已有交易，后续同类错误不再被忽略。

## 订单执行

回测和实盘整手计划共用 `ivw.execution.build_orders`：

- 目标权重按执行时权益换算成整手份额；
- 卖出先于买入；
- 小于 `min_trade × 权益` 的订单跳过；
- `max_order_pct` 限制单笔金额；
- 买入预算保留 `min_cash_ratio` 和 `execution_buffer`；
- 费用为 `max(最低费用, 金额 × bps / 10000)`；
- 回测滑点通过 `slippage_bps` 对买卖价格双向应用。

实盘计划会把触发单笔上限的订单标记为 `NEEDS_REVIEW`；回测直接应用同一上限并记录警告。

个人 `gap` 和混合持仓计划提供的是[金额指引](HOLDINGS.md#与计划的关系)，不扣实际费用，也不参与回测。

## 公司行动

- 波动率使用原始收盘 + 现金分红 + 拆分重建的总收益序列；
- 回测持仓在除息日收到现金分红；
- 拆分按比例调整份额，不改变总成本；
- 分红在除息日即刻计入现金，不模拟到账日延迟。

## 权益与收益指标

权益曲线以 `initial_cash` 为起点锚定。首个交易日收盘相对期初资金形成第一段收益，因此首日盈亏和建仓费用不会从指标中消失。

| 指标 | 定义 |
|---|---|
| 累计收益 | `期末权益 / 期初资金 - 1` |
| CAGR | `(期末 / 期初)^(252 / 收益期数) - 1` |
| 夏普 | 日超额收益均值 / 标准差 × `√252` |
| 最大回撤 | 权益相对历史峰值的最小跌幅 |
| 年化波动 | 日收益标准差 × `√252` |
| 年换手 | 总成交额 / 平均权益 / 年数 |
| 平均风险暴露 | `1 - CASH` 权重的日均值 |

年换手包含首次建仓。

`backtest.cash_yield` 是现金类资产的粗略年收益假设。默认配置写入 `0.015`，旧配置省略时为零。首日不计息，此后按上个交易日结余现金 × `((1 + cash_yield)^(相隔自然日数 / 365) - 1)` 计入当天开盘前现金。包括周末和预热期；不模拟赎回延迟。`risk_free` 单独用于夏普。期末 `cash_interest` 已包含在现金和权益里，不再重复相加。

`summary.json` 保留 `metrics.scorecard`（[v1](SCORING.md) 历史口径），当前表现分为 `metrics.scorecard_v4`（[v4](VALIDATION.md)）；旧版 `metrics.scorecard_v2` / `metrics.scorecard_v3` 已移除。`report.md` 展示 v4 分项。少于 756 个日收益时仅展示可计算的项。可靠性证据需要多场景运行，不从单次回测推算。

## 基准

配置 `benchmark` 后会输出基准 CAGR、夏普和最大回撤。当前基准使用原始收盘价格收益，报告会返回 `return_basis: raw_close_price`。

这与策略的含分红总收益口径不完全一致，不应把两者差异全部归因于策略。

## 默认回测

`config/backtest.yaml`：

- 预设：`guard-cash-4`（`preset` 会覆盖下面的内联资产池和策略）；
- 资产池：511270 / 515450 / 518880 / 513100（其余预设使用 512890）；
- 区间：2020-07-03 至最新可用交易日（`end: latest`）；
- 初始资金：1,000,000 元；
- 数据：本地生成的 `data/snapshot/latest`，仓库不内置真实行情；
- 基准：无。

运行前需先执行：

```bash
cp examples/actions/seed.example.csv data/actions/seed.csv
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27
ivw data check --account demo --as-of 2026-11-27
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
ivw backtest
```

结果取决于使用者获取的数据，仓库不预设或硬编码任何收益数字。离线验证代码可用 `ivw backtest --config config/backtest.example.yaml`，该配置使用合成 fixture。

## 输出

```text
summary.json   指标、参数、指纹、警告和期末状态
attribution.csv 含手续费和分红的逐资产损益、累计收益和方差贡献
equity.csv     日期、权益、回撤
weights.csv    每日实际权重
trades.csv     信号日、执行日、标的、方向、份额、价格、费用
report.md      可读报告
```

`ivw backtest --preset <id>` 使用预设的资产池、策略、调度，沿用回测配置的行情源、区间、交易约束和费用。现金底线与执行缓冲随预设策略。默认输出在 `out/backtest/<id>/`。详见[归因公式与执行实验](CANDIDATES.md)。

## 限制

- 固定现金收益率不代表实际货币基金历史收益；
- 不加杠杆、不做空；
- 不模拟盘中成交、申赎、税费和冲击成本；
- 订单默认都能按开盘价成交；
- 停牌、上市、退市和缺失数据只提供 fail/drop 两种基础策略；
- 历史结果不代表未来收益。
