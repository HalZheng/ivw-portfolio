# 架构说明

## 设计目标

项目保持扁平、简单和可验证，不引入插件系统、ORM、Web 服务或复杂领域层。

核心原则：

1. 策略计算是纯函数；
2. 信号层不读持仓，个人层不重算策略；
3. 回测与实盘计划共享同一套执行规则；
4. 持仓只保存最新快照；
5. 数据缺失默认失败；
6. 文件格式优先使用 CSV、JSON、YAML 和 SQLite；
7. 网络抓取与自动测试分离。

## 模块地图

```text
src/ivw/
  calendar.py    XSHG 交易日与信号/执行日
  config.py      配置加载、边界校验和两类指纹；StrategySpec 只来自策略配置
  data.py        行情读取、总收益和波动率窗口
  market.py      在线数据、SQLite、快照和公司行动
  strategy.py    IVW 目标权重（策略层）
  signal.py      信号构建、指纹与落盘（策略层）
  execution.py   目标权重 → 整手订单与未达标原因（回测与实盘共用）
  backtest.py    历史回测与指标
  holdings.py    最新持仓快照
  planner.py     个人调仓计划
  service.py     信号解析与计划生成编排
  report.py      持仓估值报告
  run_due.py     到期检查与提醒
  cli.py         命令行入口
```

## 回测流程

```text
冻结行情 + 公司行动
        ↓
总收益序列 → 波动率 → IVW 目标权重
        ↓
共享执行规则（整手、卖先买后、现金底线、费用）
        ↓
逐日权益、成交、权重 → 指标与报告
```

## 两层流程

```text
策略层：策略配置（标的 + 参数 + 调度 + 信号数据源）+ 信号日行情 ─→ 目标权重 + 信号日收盘价
                                    ↓
                          signal.json / targets.csv / signal.md
                                    ↓
个人层：最新持仓快照 + 个人执行参数 ─→ 共享执行规则
                                    ↓
                      plan.json / planned.csv / plan.md
```

- 策略层只依赖一个策略配置文件 `config/presets/<id>.yaml`（标的、策略参数、调度、信号数据源）和行情；`strategy_hash` 覆盖这些配置输入，行情内容由信号里的 `data_hash` 指纹。
- 账户通过 `preset` 字段绑定策略配置，不能声明标的、策略参数或调度；写了会在加载时被拒绝，所以同一个 preset 永远只有一份公共信号。
- 个人层只依赖信号、持仓快照和 `execution_hash`（整手、最小成交、单笔上限、费率、现金底线、执行缓冲、提醒阈值）。
- 信号里的参考价随信号一起冻结，保证同一信号对每个人使用同一价格。
- 行情或策略变化时信号自动重建；计划用 `signal_hash` 判断自己是否过期。
- 行情源分两层：策略层的 `data_source` 决定公共信号用哪套行情；账户的 `data_source` 只用于个人层估值（`report`、偏离提醒），不会改变任何人的目标比例。

回测和计划只在输入来源上不同：

- 回测从历史持仓状态逐日推进；
- 实盘计划从用户提供的最新快照开始。

## 为什么不用严格账本

工具的目标是给出下一次调仓，而不是做完整会计审计。严格账本需要处理：

- 每笔成交和费用；
- 平均成本与已实现盈亏；
- 存取现、分红、拆分和冲正；
- 幂等、原子性和历史重放。

这些信息对下一次目标权重并非必需。最新现金、份额和行情已经足够，因此项目选择持仓快照，降低使用和维护成本。

## 共享执行规则

`execution.build_orders` 是唯一的目标权重到订单实现。回测和实盘计划都调用它，避免：

- 整手规则不同；
- 现金底线不同；
- 费用不同；
- 单笔上限不同；
- 买卖顺序不同。

实盘计划只额外添加订单编号、参考限价和人工复核状态。

同一份目标权重在不同人手里会得到不同订单：现金、份额、整手、最小成交比例、单笔上限和费率都来自个人层。订单无法完全达成目标时，`shortfalls` 会给出原因：

| 原因 | 含义 |
|---|---|
| `LOT_ROUNDING` | 目标与持仓的差额不足一手 |
| `MIN_TRADE` | 订单金额低于最小成交比例 |
| `ORDER_CAP` | 被单笔金额上限截断 |
| `CASH_FLOOR` | 现金底线或执行缓冲用尽 |

计划同时记录 `achieved_weights`、`residual_drift` 和 `max_abs_drift`，用于解释"为什么没有完全调到位"。

## 状态文件

| 文件 | 内容 |
|---|---|
| `accounts/<id>/holdings.json` | 最新现金和份额 |
| `accounts/<id>/plans/<date>/` | 某信号日的计划 |
| `accounts/<id>/reports/` | 持仓和提醒报告 |
| `accounts/<id>/state/run_due.json` | 账户提醒去重状态 |
| `out/signals/<策略键>/<date>/` | 信号产物 |
| `out/signals/<策略键>/state.json` | 策略提醒去重状态 |
| `data/market.db` | 在线行情与公司行动数据库 |
| `data/snapshot/latest/` | 本地冻结快照 |

真实持仓、计划、报告和状态默认不进公共仓库。

## 错误模型

`InvVolError` 包含稳定错误码和可读消息，例如：

- `HOLDINGS_MISSING`
- `HOLDINGS_INVALID`
- `HOLDINGS_AFTER_SIGNAL`
- `PLAN_STALE`
- `SIGNAL_MISSING`
- `SIGNAL_INVALID`
- `UNIVERSE_HOLDING`
- `DATA_GAPS`
- `DATA_FINGERPRINT_MISMATCH`
- `ACTION_REVIEW_REQUIRED`
- `CASH_FLOOR_BREACH`

CLI 将错误码输出到 stderr 并返回非零退出码，便于脚本和调度器判断。

## 不做的事

- 不接券商交易 API；
- 不自动下单；
- 不保存账号密码；
- 不引入 Web UI；
- 不做参数网格或策略平台；
- 不把 qfq 当作唯一真值；
- 不用前向填充制造收益；
- 不承诺未来收益。
