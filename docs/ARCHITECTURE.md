# 架构说明

## 设计目标

项目保持扁平、简单和可验证，不引入插件系统、ORM、Web 服务或复杂领域层。

核心原则：

1. 策略计算是纯函数；
2. 信号层不读持仓，个人层不重算策略；
3. 回测与实盘整手计划共享同一套执行规则；
4. 以最新快照为准，写入前备份，不重放交易；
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
  dividends.py   东财 F10 分红送配待核对草稿（不直接导入）
  strategy.py    IVW 目标权重（策略层）
  signal.py      信号构建、指纹与落盘（策略层）
  execution.py   目标权重 → 整手订单与未达标原因（回测）
  rebalance.py   实盘 plan/gap 共用的产品映射、整手/金额取整、费用与现金底线管线
  backtest.py    历史回测与指标
  holdings.py    持仓校验、备份和恢复
  fsutil.py      临时文件 + 原子替换写入
  locks.py       带租约和内容校验的本地文件锁
  snapshots.py   完整替换、局部更新、执行确认与按计划成交入账
  valuation.py   产品行情、在途、公司行动与共享估值内核
  theoretical.py 本地月度信号权重回放理论净值，供实盘收益叠加对比
  gap.py         人民币差额预览与文本渲染
  planner.py     个人调仓计划
  service.py     信号/计划/差额编排、行情同步/快照/检查、ops 与通知批量编排
  report.py      持仓估值报告
  run_due.py     到期检查与提醒
  notify.py      信号日个人计划推送、渠道回执与重试
  observe.py     前瞻观察记录与回放
  scoring.py     表现评分 v1 / v4
  regimes.py     回测专用的市场与账户状态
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
个人层：最新持仓快照 + 产品报价 + 公司行动 + 个人执行参数 ─→ 场内整手订单 + 场外金额指引
                                    ↓
                      plan.json / planned.csv / plan.md
```

- 策略层只依赖一个策略配置文件 `config/presets/<id>.yaml`（标的、策略参数、调度、信号数据源）和行情；`strategy_hash` 覆盖这些配置输入，行情内容由信号里的 `data_hash` 指纹。`data_hash` 只指纹截至信号日实际消费的行情和公司行动（`panel.loc[:signal]` 加 ex_date 不晚于信号日的 events），在快照里追加后续行情或滚动快照不会改变同一信号日的 `data_hash`、`signal_hash` 和 `plan_hash`。
- 账户通过 `preset` 字段绑定策略配置，不能声明标的、策略参数或调度；唯一例外是显式覆盖 `strategy.target_cash_weight`，它会派生新的 `strategy_hash` 和独立信号变体，不共享预设的公共信号。其余公共字段写了会在加载时被拒绝。
- `execution_hash` 覆盖整手、最小成交、单笔上限、费率、现金底线、执行缓冲、提醒阈值和产品买卖偏好。
- 正式计划的策略 ETF 参考价随信号冻结；场外基金和映射场内产品使用截至信号日的本地报价。
- 信号文件缓存复用前会重新校验 `signal_hash`、策略/行情指纹、信号日与执行日、算法版本；文件被手改、半写入或日期不符时按缺失重建，不会把篡改内容带入计划。计划/信号/报告/提醒状态通过临时文件加原子替换写入，`run-due` 另持有进程锁。
- `plan` 解析信号时会检查行情指纹；判断计划是否过期还会比较持仓、个人执行参数和重新计算的计划指纹。
- `run-due` 在信号日复用输入一致的信号和计划，不会强制覆盖已发布计划；若持仓、信号日数据或个人设置变化导致已有计划不一致，返回 `PLAN_STALE`，需显式按提示运行 `ivw plan --account <id> --as-of <信号日> --force` 重建（会同时强制重算信号）。这样才能保证 `holdings confirm --plan-hash` 和推送去重仍指向同一份计划。`--force` 只重新发出提醒事件，不改写产物。信号 payload 带策略算法版本常量；算法改动时提升版本会让旧信号、旧计划在执行日复核时报 `PLAN_STALE` 并自动重建信号。
- `run-due` 在执行日只读复核信号日的行情和个人报价，重新计算计划指纹；信号日之后追加的行情不会触发 `PLAN_STALE`。行情过期时，计划和提醒不输出指引，估值报告保留日期和警告。
- `gap` 按个人行情估值，使用截至该行情日最近一期的策略目标。若信号还未保存，则按策略行情源补算并落盘。
- 持仓中不在当前资产池内的标的（例如换绑预设后留下的旧 ETF）只在个人层按目标 0 处理并先卖出；策略层结论和 `strategy_hash` 不变。
- `notify` 读取最新个人计划，只推信号日确有交易差额的 `PLAN_DUE`；合成行情、计划失效、数据缺失/过期、已确认或无交易都会被安全门拦住。渠道业务确认后才写入独立的投递账本，失败可重试。

回测从历史持仓状态逐日推进；实盘计划从用户提供的最新快照开始。

## 为什么不用严格账本

工具的目标是给出下一次调仓，而不是做完整会计审计。严格账本需要处理：

- 每笔成交和费用；
- 平均成本与已实现盈亏；
- 存取现、分红、拆分和冲正；
- 幂等、原子性和历史重放。

这些信息对下一次目标权重并非必需。最新现金、份额和行情已经足够，因此项目选择持仓快照，降低使用和维护成本。

## 共享执行规则

`execution.build_orders` 是回测的目标权重到整手订单实现；实盘的 `plan` 和 `gap` 共用 `rebalance.rebalance` 一条管线：先算资产缺口，再按 `preferences` 或唯一持仓映射到产品，场内整手取整为订单、场外或金额估算产品输出金额指引，最后统一校验费用、最小交易额、单笔上限和现金底线。纯场内账户的行动结果与 `build_orders` 保持一致，并有逐单等价测试防止两套规则漂移。共享执行规则可以避免：

- 整手规则不同；
- 现金底线不同；
- 费用不同；
- 单笔上限不同；
- 买卖顺序不同。

实盘整手计划会添加订单编号、参考限价和人工复核状态；混合账户的场内订单与场外金额指引共用同一份现金预算，在途方向冻结。

现金不足时，买入按目标权重从高到低逐只填满，而不是按各标的缺口比例缩放。因此权重较低的标的可能完全不买，并用 `CASH_FLOOR` 写入 `shortfalls`。这个取舍保证优先接近权重大的目标，不会为了平均分配而把现金底线压到临界。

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
| `accounts/<id>/holdings.json` | 当前余额、产品、在途和最近执行确认 |
| `accounts/<id>/history/` | 更新前的持仓备份 |
| `accounts/<id>/quotes.json` | 个人产品价格及场外净值 |
| `accounts/<id>/plans/<date>/` | 某信号日的计划 |
| `accounts/<id>/reports/` | 持仓和提醒报告 |
| `accounts/<id>/state/run_due.json` | 账户提醒去重状态（本地事件已生成，不等于渠道回执） |
| `accounts/<id>/state/notify.json` | 推送投递回执、执行日清单、阻断告警与投递失败告警的去重记录，按事件类型/计划版本分别去重 |
| `out/signals/<策略键>/<date>/` | 信号产物 |
| `out/forward/<预设>/<date>/` | 前瞻记录与被内容寻址对象库共享的输入快照 |
| `docs/forward-manifest.json` | 前瞻记录摘要（提交到仓库，供 CI 校验） |
| `out/forward/<预设>/<date>/` | 前瞻记录与被内容寻址对象库共享的输入快照 |
| `docs/forward-manifest.json` | 前瞻记录摘要（提交到仓库，供 CI 校验） |
| `out/signals/<策略键>/state.json` | 策略提醒去重状态 |
| `data/market.db` | 在线行情与公司行动数据库 |
| `data/snapshot/latest/` | 本地冻结快照 |

真实账户配置、持仓、历史备份、个人报价、计划、报告和状态默认不进公共仓库。

## 错误模型

`InvVolError` 包含稳定错误码和可读消息，例如：

- `HOLDINGS_MISSING`
- `HOLDINGS_INVALID`
- `HOLDINGS_AFTER_SIGNAL`
- `PLAN_STALE`
- `DATA_STALE`
- `SIGNAL_MISSING`
- `SIGNAL_INVALID`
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
