# 回测口径

## 时间线

默认回测采用：

1. 月末最后一个上交所交易日收盘计算目标；
2. 下一交易日收盘执行（`schedule.execute: next_close`，内置预设默认）；
3. 先卖后买；
4. 整手取整；
5. 保留现金底线和执行缓冲；
6. 扣除费用；
7. 每日收盘按现金 + 持仓市值计算权益。

`next_open`（下一交易日开盘成交）只保留给自定义配置和旧研究复现；`execute: close` 假设按信号日同一收盘价成交，仅用于研究对照，报告会标记为不可执行口径。内置预设统一使用 `next_close`：信号在月末收盘后生成，下一交易日收盘成交，不使用未来数据；换手、份额和费用仍按执行日收盘价计算。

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
- 现金权重为 `target_cash_weight`（为 0 时信号只输出资产权重，不输出 `CASH` 键；防守触发时仍可主动切出现金）。

例如默认 `max_weight=50%`、目标现金 10% 时，单资产最高为总权益的 45%。

年化波动率 `σ × √252` 用于最低波动阈值判断；归一化时年化因子会约掉。

## 失败规则

以下情况默认停止整份计划或回测：

- 任一资产历史不足；
- 波动率非正或低于 0.5%；
- 信号日缺 bar；
- 执行日缺执行价（`next_close`/`close` 缺收盘价，`next_open` 缺开盘价）；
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
- 买入预算保留 `min_cash_ratio` 和 `execution_buffer`（`min_cash_ratio` 是独立于目标现金的执行底线）；
- 费用为 `max(最低费用, 金额 × bps / 10000)`；
- 回测滑点通过 `slippage_bps` 对买卖价格双向应用。

现金不足时买入按目标权重从高到低逐只填满，不按缺口比例缩放；低权重标的可能完全不买，`shortfalls` 会记为 `CASH_FLOOR`。这是"优先接近权重大的目标"的取舍，不是按比例缩单。

实盘计划会把触发单笔上限的订单标记为 `NEEDS_REVIEW`；回测直接应用同一上限并记录警告。

个人 `gap` 和混合持仓计划与回测共用同一套整手、费用和现金底线口径，但实盘会把场内动作输出为[整手订单、场外输出金额指引](HOLDINGS.md#与计划的关系)，且不参与回测。

## 公司行动

- 波动率使用原始收盘 + 现金分红 + 拆分重建的总收益序列；
- 回测持仓在除息日收到现金分红；
- 拆分按比例调整份额，不改变总成本；
- 分红在除息日即刻计入现金，不模拟到账日延迟。

回测区间内任一标的没有可应用的公司行动，`summary.json` / `report.md` 的警告会按标的写入 `NO_CORPORATE_ACTIONS[代码]`，说明该标的本次忽略分红与拆分。全部标的都无事件时即每个标的各有一条。这与 `data sync` 的 `ACTIONS_SEED_MISSING` 是两个阶段的提示，不能相互替代。

目标波动与限速策略的债仓回放起点由预设的 `cap_seed_date` / `cap_seed_value`（融合类还包括 `cap_legacy_seed_date`）决定；历史不足时错误信息包含回放到的月末、回溯月数和种子日期。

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

配置 `benchmark` 后会输出基准 CAGR、夏普和最大回撤。基准与策略一样使用**总收益**口径（`return_basis: total_return`），区间内存在该基准的公司行动时会计入分红与拆分；区间内没有基准公司行动记录时，实际按原始收盘价计算，`return_basis` 标为 `raw_close_price`。`summary.json` 里另存 `price_return`（`return_basis: raw_close_price`）作为原始价格收益对照，报告会同时给出价格收益年化，便于区分口径差异。

## 默认回测

`config/backtest.yaml`：

- 预设：`guard-4-515450-erp`（`preset` 会覆盖下面的内联资产池和策略；无预设自定义运行时才使用内联字段）；
- 资产池：511270 / 515450 / 518880 / 513100（`guard-4` 及其他多数预设使用 512890）；
- 区间：2020-07-03 至最新可用交易日（`end: latest`）；
- 初始资金：1,000,000 元；
- 数据：本地生成的 `data/snapshot/latest`，仓库不内置真实行情；
- 基准：无；
- 执行时点：`next_close`（预设继承，下一交易日收盘成交）。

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
- 订单默认都能按下一交易日收盘价成交（`next_close`）；自定义 `next_open` 时按开盘价成交；
- 停牌、上市、退市和缺失数据只提供 fail/drop 两种基础策略；
- 历史结果不代表未来收益。
