# 持仓快照说明

## 定位

`holdings.json` 是**最新持仓快照**，不是严格会计账本。

最小用法只需三项，旧文件可以直接读取：

- 快照日期；
- 最新现金（策略账户里可立即下单的**调整池**，不是生活费或货基余额）；
- 各 ETF 最新份额。

还可以混用场外份额、金额估计和在途。系统备份余额快照，不记每笔买卖、成本或资金流水。生活费、货币基金和其他理财留在项目外，不录入也不参与策略；只有净入金 / 净取出跨越策略仓边界时才更新现金。首次迁移和资金进出例子见[个人投资者指南](INVESTOR.md)。

## 先选一个操作

以下使用已创建的 `lin` 账户。日期用实际日期；除完整覆盖、手填报价等要求显式日期的命令外，省略时默认今天。

| 你想做什么 | 用哪条命令 |
|---|---|
| 全部重填，清除不再持有的项目 | `ivw holdings set --account lin --date 2026-11-02 --cash 28795 --position 518880=1000` |
| 做 T 后只报两项最新余额 | `ivw holdings update --account lin --cash 29795 --position 518880=900` |
| 删除一个已清仓的标的 | `ivw holdings update --account lin --position 518880=0` |
| 看资产现值、每项确认日期 | `ivw report --account lin` |
| 看当下差额，允许卖出再买 | `ivw gap --account lin` |
| 预览一笔尚未发生的入金或取款 | `ivw gap --account lin --cash-change 8000` 或 `--cash-change -8000` |
| 入金优先补欠配，只卖超配超出阈值的部分 | `ivw gap --account lin --cash-change 8000 --sell-threshold 0.05` |
| 资金变化已经写回，只补低配或只补现金 | `ivw gap --account lin --buy-only` 或 `--sell-only` |
| 获取正式月末调仓清单 | `ivw plan --account lin --as-of 2026-11-30` |

**`gap` 只预览，`holdings update` 会写入。** `--cash 32000` 是把可用现金设为 32,000 元，`--cash-change 8000` 是在原余额上增加 8,000。优先用绝对余额。相对变化重复执行会重复增加；自动调用可从 `holdings show` 读取 `holdings_hash`，更新时加 `--if-hash <旧哈希>`，状态已变化则拒绝写入。

`gap` 用截至策略 ETF 行情日最近一次计划内的信号；本地存在就复用，否则用当时的历史行情补算并保存信号。当前估值用个人行情源，目标比例用策略行情源。加 `--json` 查看分项；`--as-of` 不能早于当前快照。正的 `--cash-change` 只补低配，负值只减高配；它与 `--buy-only`、`--sell-only` 互斥。`--sell-only` 用于取款或生活费场景，只卖出补足目标现金缺口所需的金额，不会卖出其他高配方向去补低配。买卖分配与 `plan` 共用同一套执行管线：先卖后买、按目标权重从高到低填充、整手取整，并计算费用、最小交易额、单笔上限和现金底线；场内标的给出整手订单，场外或金额估算产品给出金额指引。预览取款时会尝试补足取款后的目标现金；在途或高配资产不足时显示现金缺口。`可先买` 已包含在建议金额里，卖出未到账之前先看这一列。

正的 `--cash-change` 可加 `--sell-threshold 0.05`（0 到 1 之间，不含 1）：新增资金先补欠配，只有当前权重高于「目标权重 + 该阈值」的资产才卖出超出部分，其余超配暂时不动，以减少手续费、整手误差和在高溢价时被迫卖出。不传该参数时维持原来的只买不卖；取款场景（负 `--cash-change` 或 `--sell-only`）不支持该参数。

## 多种产品怎么录入

下列例子假设地方债直接持有，黄金同时持有两种产品，纳指只知道总金额。`产品ID:策略ETF代码=数量` 左边是你实际持有的产品，右边是归入哪个策略方向。代码和金额仅作示例。

```bash
ivw holdings set --account lin --date 2026-11-02 --cash 30000 --position 511270=800 --position 518880=3000 --otc 000216:518880=12506.32 --value nasdaq:513100=30000
ivw quotes sync --account lin --date 2026-11-30
ivw report --account lin --as-of 2026-11-30
ivw gap --account lin --as-of 2026-11-30
```

| 参数 | 等号右侧 | 估值来源 |
|---|---|---|
| `--position 518880=3000` | 策略 ETF 的整数份额 | 策略标的行情 |
| `--exchange 518800:518880=3000` | 同方向其他场内产品的整数份额 | 该产品收盘价 |
| `--otc 000216:518880=12506.32` | 场外基金的实际份额，可含小数 | 该产品单位净值 |
| `--value nasdaq:513100=30000` | 估值日的人民币市值 | 录入时有该产品报价就用该报价，否则用对应 ETF 价格作基准 |

同一方向可有多个产品，同一笔资产只填一次。ID 用字母、数字、点、横线或下划线。各选项可重复，局部更新用原 ID，等号右侧填 `0` 可移除。金额模式保存基准价与日期，之后按「确认金额 × 最新价 ÷ 基准价」估算，ETF 代理可能因溢价、分红和跟踪误差偏离真实市值。请定期用实际余额覆盖。

`quotes sync` 只为已登记的六位代码 `--otc`、`--exchange` 联网拉取天天基金净值和腾讯收盘价。它不刷新策略行情，月末还需按 README 同步策略数据。手工提供价格用 `ivw quotes set --account lin --date 2026-11-30 --price 000216=2.3456`；同一日期的报价以最后一次写入为准，`quotes sync` 会覆盖已有日期的旧报价（便于基金公司修正净值或纠正录错的手填价），之后 `quotes set` 仍可再覆盖。金额模式用自定义产品报价时，录入前先手填基准报价，之后也手动维护。读取使用截至估值日的本地最后一条记录，早于策略 ETF 行情日的报价会提示；缺少所需报价时停止估值。`quotes` 写入会持有 `.quotes.lock` 并原子替换 `quotes.json`，并发更新会返回 `QUOTES_BUSY`。

### 报价何时算过期

按报价日之后、截至估值日的**上交所交易日**计算滞后，周末和休市日不计入：

| 报价 | 允许滞后 |
|---|---:|
| 策略 ETF、映射场内产品的收盘价（含 ETF 代理估值） | 0 个交易日 |
| 场外基金单位净值、金额模式使用的自填产品报价 | 2 个交易日 |

`report` 和 `gap` 仍可展示带 `DATA_STALE` 的旧价估值；正式 `plan` 和 `run-due` 的计划、执行及偏离提醒要求报价在有效期内。执行提醒复核**信号日**的收盘和产品报价，不要求执行日收盘数据（自定义 `next_open` 与内置预设 `next_close` 均如此；`next_close` 表示下一交易日收盘成交，上午清单仍用信号日收盘的参考价/限价，成交价以当日实际成交为准）。发现超期后，同步策略行情和 `quotes sync`，或者用 `quotes set` 补录已核实的报价，再重跑对应命令。

策略 ETF 已知拆分会调整估计份额，最后一次现金确认后、持有期间发生的已知分红先按待核对金额计入，不直接拿去买。局部入金不会确认分红，应用实际 `--cash` 核对。映射产品若发生拆分或现金分配，请直接更新实际份额和余额。

一个方向有多只产品时默认只给合计金额。可选：在 `account.yaml` 指定买卖偏好，代码建议加引号。首选产品可直接写当前快照内该方向的产品 ID（场内直接持仓用其策略 ETF 代码）。买入时首选未持有则回退到当前唯一或持仓金额最大的产品并警告；卖出时先卖首选，持仓金额不足再按持仓金额从大到小从其他产品补足并警告。买入首选未持有的新场外产品仍不会自动开户，仍需先录入映射和报价。

```yaml
preferences:
  "518880":
    buy: "000216"
    sell: "518880"
```

## 申购未确认、赎回未到账

示例：从 30,000 元现金里申购黄金联接 2,000 元，份额还没确认。过两天确认后，该产品**总份额**变成 13,300.25 份。`p1` 是本笔在途的短 ID。

```bash
ivw holdings update --account lin --date 2026-11-03 --cash 28000 --pending-buy p1:518880=2000
ivw holdings update --account lin --date 2026-11-05 --otc 000216:518880=13300.25 --settle p1
```

再赎回一部分，剩余 12,300.25 份，预计收到 2,500 元。实际到账 2,495 元后，可用余额为 30,495 元：

```bash
ivw holdings update --account lin --date 2026-11-06 --otc 000216:518880=12300.25 --pending-sell r1:518880=2500
ivw holdings update --account lin --date 2026-11-10 --cash 30495 --settle r1
```

申购报**扣款后现金和未含新增份额的持仓**，赎回报**扣减后的剩余份额和未含到账款的现金**。申购计入相应方向、赎回计入待到账现金。在途期间暂停该方向的调整。确认时使用 `--settle` 同时更新真实数字，不能先录入新份额又继续保留同笔在途。`set` 会替换全部在途项，未结算的也要重填。

## 确认本月执行和恢复旧快照

下面三种选一种，`executed` 已执行、`partial` 部分完成、`skipped` 已核对但本次跳过。按真实余额填写全部有变化的项目，不自动套用计划。命令默认对应最新计划，自动调用可加 `--plan-hash <计划哈希>`。若本期计划本来就没有任何买卖差额，`executed` 也允许不提供 `--cash` 和持仓，直接确认即可。

```bash
ivw holdings confirm --account lin --status executed --cash 20317 --position 518880=4000
ivw holdings confirm --account lin --status partial --cash 24200 --position 518880=3600
ivw holdings confirm --account lin --status skipped
```

也可在 `set` 或 `update` 时带 `--confirm partial` 等。执行日或之后完整覆盖视为已核对；普通局部更新不会自动确认上期。跳过不会改现金和份额的确认日期。

### 按计划成交一键入账（`ivw fill`）

如果按计划只做了场内整手订单，不必自己算新现金和份额，直接用 `ivw fill` 报成交：

```bash
ivw fill --account lin --date 2026-02-02 \
  --fill O-20260130-001=all@4.123 \
  --fill O-20260130-002=400 \
  --fee 12.5
```

- `ORDER` 可写计划里的 `order_id`、序号（如 `1`）或唯一匹配的代码/资产；`=all` 或省略股数视为全量成交，省略 `@PRICE` 时用计划参考价。`--fill` 可重复，支持部分成交与同一订单拆成多笔；同一计划可跨次补录剩余成交，累计成交不能超过计划股数。
- 一次命令在同一个持仓锁内更新直接持仓或已映射场内产品、扣减/增加现金并按 `--fee` 扣佣金（未给 `--fee` 时按账户费率估算），同时生成历史备份和新快照；佣金不是外部现金流，不需要也不应再记 `cashflow add --also-cash`。
- 计划所有场内订单都足额成交且没有场外/金额指引时，状态记为 `executed`；仍有未成交订单或计划含场外/金额指引时记为 `partial` 并给出警告。场外或金额指引仍需用 `holdings confirm` / `holdings update` 处理；已确认 `executed` 的计划不能再继续 `fill`。
- 校验计划执行日、`--plan-hash` 与 `--if-hash`；卖出成交超过当前持仓会返回 `HOLDINGS_INVALID`。确认记录会保留累计 `fills`、`fee` 与状态。

```bash
ivw holdings history --account lin
ivw holdings show --account lin --snapshot <列表中的文件名>
ivw holdings restore --account lin --snapshot <列表中的文件名>
```

每次覆盖前保存原文件，恢复前也一样。历史只保存持仓快照，不含行情、报价库和计划。恢复后请核对最新情况和在途，再重新查看差额。

## 备份账户和演练恢复

1. 暂停账户写入，将 `accounts/<id>/` 备份到仓库外的私有目录。估值需要 `account.yaml`、`holdings.json` 和已用到的 `quotes.json`；保留 `history/` 才能恢复旧快照。要接着确认或去重提醒，同时保留 `plans/`、`state/` 和 `out/signals/` 中对应的信号与状态。
2. 一并保存当时的 `config/` 和所用行情。快照数据源备份完整 `data/snapshot/latest/`；DB 数据源用 SQLite 的备份功能保存数据库。重拉行情可能得到修订过的价格或公司行动，无法保证重现原估值。
3. 在独立工作目录按原路径恢复文件。以同一 `--as-of` 和 `--source` 跑 `holdings show` 和 `report`，比对 `holdings_hash`、权益、报价日期及产品市值。要重现更早的报告，先在恢复目录用 `holdings show --snapshot <文件名>` 检查，再用 `holdings restore --snapshot <文件名>` 恢复对应持仓。

## 文件位置

```text
accounts/<account_id>/holdings.json
```

真实账户的配置、快照、历史、报价和计划等默认被 `.gitignore` 排除；仓库保留演示配置和快照：

```text
accounts/demo/account.yaml
accounts/demo/holdings.json
```

新建账户时用 `ivw init --account <id> --capital <金额> --date <日期>` 生成初始快照（全部现金）；`--date` 省略时填今天。

## JSON 格式

```json
{
  "schema_version": "1.0",
  "as_of": "2026-11-02",
  "cash": 111234.24,
  "positions": {
    "511270": 3600,
    "512890": 151900,
    "518880": 14500,
    "513100": 49700
  },
  "updated_at": "2026-12-04T14:45:00+08:00",
  "notes": ""
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| `schema_version` | 否 | 写出时自动标注：简单持仓 `1.0`，含映射产品或在途 `2.0` |
| `as_of` | 是 | 最新持仓对应的日期 |
| `cash` | 是 | 非负现金余额；策略账户内可立即下单的调整池 |
| `positions` | 是 | 代码到份额的映射；零份额可省略 |
| `updated_at` | 否 | 写入时间，不参与持仓哈希 |
| `notes` | 否 | 人工备注，不参与持仓哈希 |
| `dates` | 否 | 各直接持仓最后更新日、现金最后更新日 `CASH` 和最近一次完整覆盖日 `FULL`（局部更新不改变 `FULL`） |
| `cash_confirmed` | 否 | 最近一次录入绝对现金余额的日期 |
| `products` / `pending` | 否 | 以 ID 为键的产品估值和未确认金额，各自带日期 |
| `confirmation` | 否 | 最近一次明确确认的计划哈希、状态和日期；`fill` 追加累计 `fills` 与 `fee` |

## 查看

```bash
ivw holdings show --account demo
```

## 完整覆盖

```bash
ivw holdings set \
  --account demo \
  --date 2026-11-02 \
  --cash 111234.24 \
  --position 511270=3600 \
  --position 512890=151900 \
  --position 518880=14500 \
  --position 513100=49700
```

`holdings set` 是完整覆盖，局部变更用 `update`：

> 整手规则补充：买入始终按整手；部分减仓按整手向下取整；清仓（目标为 0）时若持仓含零股，允许把零股余额一次性卖出。若预算或单笔上限使实际下单金额低于 `min_trade`，该笔订单会被跳过并在 `shortfalls` 标记 `MIN_TRADE`。

> 整手规则补充：买入始终按整手；部分减仓按整手向下取整；清仓（目标为 0）时若持仓含零股，允许把零股余额一次性卖出。若预算或单笔上限使实际下单金额低于 `min_trade`，该笔订单会被跳过并在 `shortfalls` 标记 `MIN_TRADE`。

- 必须提供最新现金；
- 必须提供全部非零持仓；
- 全部清仓时使用 `--empty`；
- `--position` 直接持仓代码必须是 6 位数字；
- 场内份额必须是非负整数；
- 现金必须有限且非负。

写入使用临时文件加原子替换，避免留下半写入 JSON。

## 与计划的关系

纯场内计划 `mode=lots` 提供整手清单；含混合产品、在途或待核对分红时 `mode=mixed`：场内标的照常生成整手订单（`orders`），场外或金额估算产品写入 `guidance.rows` 并输出 `planned.csv`。两类动作共用同一份可用现金、费用预估、最小交易额、单笔上限和现金底线，在途方向冻结不调整；旧的 `mode=amount` 计划仍可读取。`ivw plan` 读取：

1. 策略信号（目标权重、信号日收盘价、指纹）；
2. 最新持仓快照；
3. 已录入产品的本地报价（截至信号日）及适用的公司行动；
4. 个人执行配置：场内与场外走同一条执行管线，按资产缺口、产品映射、分产品取整和费用校验生成结果。

信号由策略层生成，不依赖任何持仓；信号不存在时 `plan` 会按策略层自动计算并落盘。计划中的策略 ETF 参考价随信号冻结，由策略配置的 `data_source` 或命令行 `--source` 决定。

计划会记录：

- `holdings_as_of`；
- `holdings_hash`；
- `signal_hash` 和 `strategy_hash`；
- 当前份额；
- 计划后现金；
- 目标权重、预计执行后权重和残差，以及整手订单与未达标原因或金额指引。

持仓快照日期晚于信号日时返回 `HOLDINGS_AFTER_SIGNAL`，避免把信号日之后的交易带入本次计划。

## 计划过期

同一信号日已有计划时，只有以下指纹都未变化才直接复用：

- 持仓哈希；
- 信号哈希（策略或行情变化会改变它）；
- 个人执行参数哈希；
- 计划哈希（用于估值的产品报价变化也可能改变它）。

任一变化都会返回 `PLAN_STALE`，升级前生成的旧计划也可能因指纹或输出格式变化而过期。确认覆盖旧计划后使用：

```bash
ivw plan --account demo --as-of 2026-10-30 --force
```

## 与提醒的关系

`ivw doctor --account <id> [--as-of <日期>]` 还会检查 `plans/` 中最近一份执行日已过、仍未确认的计划，输出 `WARN PLAN_UNCONFIRMED`（列出计划日期、`plan_hash` 与 `ivw fill` / `holdings confirm` 建议命令）；`executed` / `partial` / `skipped` 或完整覆盖都算已确认，未到执行日的计划不会误报。

`ivw run-due` 先跑策略层，再跑个人层。策略层的 `SIGNAL_DUE` 不需要持仓；个人层按快照、计划确认及当前估值判断：

- 信号日已生成个人计划：`PLAN_DUE`；
- 执行日尚未确认且通过复核：`EXECUTION_DUE`；
- 持仓、信号日行情、产品报价或执行配置让原计划失效：`PLAN_STALE`，事件不带金额指引；只追加信号日之后的行情不会让旧计划过期；
- 需要的行情超期：`DATA_STALE`，暂停对应的个人计划或提醒；
- 执行日已过但上次仍未确认：`HOLDINGS_STALE`，期间同策略、同信号源的新个人计划暂不由 `run-due` 生成；
- 已确认，且执行日之后的估值偏离目标超过阈值：`DRIFT_ALERT`；
- 文件缺失：`HOLDINGS_MISSING`；
- JSON 或字段非法：`HOLDINGS_INVALID`。

## 资产池外持仓（实盘换标的）

快照中的直接持仓、映射方向或在途方向不在当前策略资产池内时（例如账户从 `guard-4` 换绑到 `guard-soe-4`，旧的红利低波 512890 仍留在持仓里），按目标 0 处理，在下一份计划中先卖出，再按新目标买入：

- `plan` 会为池外标的生成卖出订单（或金额指引），`outside` 字段列出这些标的，警告提示“资产池外持仓将按目标 0 处理”；整手、先卖后买、现金底线和费用与普通订单相同。
- `gap` 给出池外标的的减仓金额，`report` 在持仓表标记“（资产池外）”，`run-due` 的计划和偏离提醒同样纳入。
- 池外标的必须有信号日行情：`ivw data sync --account <id>`、`ivw data snapshot --account <id>`、`ivw data check --account <id>` 会自动带上当前持仓中的标的，即使它不在绑定 preset 的 `universe` 内。用 `--preset` 生成的快照只含预设资产池，缺旧标的行情时计划会返回 `DATA_MISSING` 或 `DATA_MISSING_SIGNAL`。
- 若旧持仓是映射产品，换绑后仍可按原产品 ID 和原方向用 `holdings update`、`holdings confirm` 更新或填 `0` 移除。

常见换标流程：

1. 把账户绑定切到新 preset（或先新建 preset，并用 `ivw observe` 独立观察）；
2. 用 `--account` 重新同步并生成包含新旧标的的快照；
3. 在下一个信号日运行 `ivw plan`；若同一信号日已有旧预设的计划，升级时加 `--force`；
4. 按计划自行成交后，用 `holdings confirm` 或 `holdings set` 更新实际余额。

工具不会自动下单，也不会静默忽略资产池外持仓。
