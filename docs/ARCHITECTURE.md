# 架构说明

## 设计目标

项目保持扁平、简单和可验证，不引入插件系统、ORM、Web 服务或复杂领域层。

核心原则：

1. 策略计算是纯函数；
2. 回测与实盘计划共享同一套执行规则；
3. 持仓只保存最新快照；
4. 数据缺失默认失败；
5. 文件格式优先使用 CSV、JSON、YAML 和 SQLite；
6. 网络抓取与自动测试分离。

## 模块地图

```text
src/ivw/
  calendar.py    XSHG 交易日与信号/执行日
  config.py      配置加载、合并和校验
  data.py        行情读取、总收益和波动率窗口
  market.py      在线数据、SQLite、快照和公司行动
  strategy.py    IVW 目标权重
  execution.py   目标权重 → 整手订单（回测与实盘共用）
  backtest.py    历史回测与指标
  holdings.py    最新持仓快照
  planner.py     实盘调仓计划
  service.py     数据源和计划生成编排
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

## 实盘计划流程

```text
信号日行情 + 公司行动 ─→ IVW 目标权重
最新持仓快照 ─────────────┐
                          ↓
                   共享执行规则
                          ↓
             plan.json / planned.csv / plan.md
```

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

## 状态文件

| 文件 | 内容 |
|---|---|
| `accounts/<id>/holdings.json` | 最新现金和份额 |
| `accounts/<id>/plans/<date>/` | 某信号日的计划 |
| `accounts/<id>/reports/` | 持仓和提醒报告 |
| `accounts/<id>/state/run_due.json` | 提醒去重状态 |
| `data/market.db` | 在线行情与公司行动数据库 |
| `data/snapshot/latest/` | 本地冻结快照 |

真实持仓、计划、报告和状态默认不进公共仓库。

## 错误模型

`InvVolError` 包含稳定错误码和可读消息，例如：

- `HOLDINGS_MISSING`
- `HOLDINGS_INVALID`
- `HOLDINGS_AFTER_SIGNAL`
- `PLAN_STALE`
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
