# 配置参考

项目使用 YAML 配置，核心文件只有四类：

| 文件 | 作用 |
|---|---|
| `config/system.yaml` | 本地数据路径、在线数据源和运行时信息 |
| `config/assets.yaml` | 可用 ETF 的基础信息 |
| `config/presets/*.yaml` | 策略配置：标的、权重算法、调度、信号用的数据源，以及个人参数默认值 |
| `accounts/<id>/account.yaml` | 账户身份、绑定哪个策略配置，以及个人参数覆盖项 |

回测另有独立配置 `config/backtest*.yaml`，不会读取账户持仓。

## 配置合并与边界

账户通过 `preset` 绑定一个策略配置。公共层只从策略配置读取，账户层只允许写个人设置：

| 层 | 归属 | 允许出现在哪里 |
|---|---|---|
| 公共策略 | `universe`、`strategy.type/lookback/max_weight/cap_basis/target_cash_weight/hot_cash_weight`、`schedule.*`、信号用的 `data_source` | 只能写在 `config/presets/<preset>.yaml` |
| 个人执行 | `execution.*`、`fees.*`、`alerts.*`、`strategy.min_cash_ratio`、`strategy.execution_buffer` | preset 给默认值，账户可覆盖 |
| 产品偏好 | `preferences.<策略代码>.buy` / `.sell` | 仅账户；填写当前快照内同方向的产品 ID |
| 账户身份 | `id`、`label`、`role`、`preset`、估值用的 `data_source` | 只能写在 `accounts/<id>/account.yaml` |

```yaml
# accounts/demo/account.yaml
id: demo
label: 演示账户
role: primary
preset: guard-4         # 绑定哪个策略配置
# data_source: snapshot # 可省略；省略时沿用策略配置的 data_source
```

账户里写公共参数会在加载时被拒绝，而不是被静默忽略：

- `universe`、`schedule` 或 `strategy` 里的公共字段 → `CONFIG_INVALID`，并提示改到 `config/presets/<preset>.yaml`；
- 未知字段（例如把 `fees` 写成 `fee`）→ `CONFIG_INVALID`，避免"以为改了、其实没改"；
- `id` 必须与账户目录名一致。

账户 id 同时也是目录名，必须匹配 `^[a-z][a-z0-9-]{2,19}$`：3–20 位小写字母、数字或连字符，且以字母开头。

新建账户时先写 `account.yaml`，再用 `ivw init --account <id> --capital <金额> --date <实际日期>` 生成初始持仓快照。`plan` 只能使用信号日或更早的快照；月中可用 `gap`。

因此绑定同一个 preset 的所有账户拿到完全相同的 `StrategySpec` 和同一份目标比例；想换策略就换绑另一个 preset，或新建一个 preset。

## 两类参数与指纹

| 类别 | 参数 | 指纹 |
|---|---|---|
| 策略结论 | `preset` 文件里的 `universe`、`strategy.type/lookback/max_weight/cap_basis/target_cash_weight/hot_cash_weight`、`schedule.*` | `strategy_hash` |
| 个人执行 | `execution.*`、`fees.*`、`alerts.*`、`preferences`、`strategy.min_cash_ratio`、`strategy.execution_buffer` | `execution_hash` |

- 绑定同一个 preset 的账户共享同一份目标比例；改手续费或提醒阈值不会改变它。
- 改 `lookback`、`max_weight`、`target_cash_weight`、`universe` 或调度会改变 `strategy_hash`，目标比例随之改变。
- `min_cash_ratio` 与 `execution_buffer` 写在 `strategy` 块里，但属于个人执行约束，不进入 `strategy_hash`。
- `min_cash_ratio` 不得高于 `target_cash_weight`：现金底线是个人约束，策略目标现金是本次调仓要达到的上限，两者冲突时在配置加载阶段直接拒绝。
- 信号用的 `data_source` 不进入 `strategy_hash`：行情内容由信号里的 `data_hash` 单独指纹，数据源本身写在信号键和信号文件里。

`ivw signal` 只读取策略配置，不读任何账户和持仓：

```bash
ivw signal --preset guard-4 --as-of 2026-10-30
```

## system.yaml

```yaml
schema_version: "2.0"
data:
  panel: examples/fixtures/panel.csv
  actions: examples/fixtures/actions.csv
  db: data/market.db
  snapshot_dir: data/snapshot/latest
  seed_actions: data/actions/seed.csv
  history_start: "2020-01-01"
  primary: tencent
  verify: eastmoney
  strict_verify: false
  snapshot_sessions: 120
runtime:
  timezone: Asia/Shanghai
```

| 字段 | 含义 |
|---|---|
| `data.panel` | fixture 模式的收盘宽表 |
| `data.actions` | fixture 模式的公司行动 |
| `data.db` | 在线抓取后的 SQLite 路径 |
| `data.snapshot_dir` | `data snapshot` 输出目录 |
| `data.seed_actions` | 导入数据库的公司行动文件 |
| `data.history_start` | 未传 `--start` 时的抓取起点 |
| `data.strict_verify` | 交叉校验不可用时是否直接失败 |
| `data.snapshot_sessions` | 默认快照交易日数量 |
| `runtime.timezone` | 当前仅作为运行口径信息 |

## assets.yaml

```yaml
assets:
  "511270":
    name: "10年地方债ETF"
    exchange: SH
    price_mode: raw_plus_dividends
    currency: CNY
```

当前约束：

- `exchange` 只能是 `SH` 或 `SZ`；
- `price_mode` 只实现 `raw_plus_dividends`；
- `currency` 只实现 `CNY`；
- 整手数量由 preset 的 `execution.lot` 统一配置，不在资产级重复声明。

## preset

默认 `config/presets/guard-4.yaml`（以下含展开的默认字段）：

```yaml
preset_id: guard-4
universe: [511270, 515100, 518880, 513100]
data_source: snapshot   # 信号用哪套行情；不写默认 fixture
strategy:
  type: multi_cap
  bond: "511270"
  target_vol: 0.06
  bond_step: 0.10
  lookback: 60
  max_weight: 0.50
  cap_basis: invested
  target_cash_weight: 0.10
  min_cash_ratio: 0.10
  execution_buffer: 0.002
schedule:
  every: 1
  unit: month
  anchor: last
  execute: next_open
  custom_dates: []
execution:
  lot: 100
  min_trade: 0.005
  max_order_pct: null
fees:
  bps: 5
  min: 5
alerts:
  drift: 0.05
```

`universe` 决定这个策略买哪些标的，至少两只、不重复，且必须在 `config/assets.yaml` 里登记过。

`data_source` 决定这个策略的**公共信号**用哪套行情，可为 `fixture`、`snapshot` 或 `db`，不写时默认 `fixture`。真实策略建议写 `data_source: snapshot`，避免把合成数据当成真实信号；信号、计划和提醒都会在用到合成数据时给出 `SYNTHETIC_DATA` 警告。

`execution`、`fees`、`alerts` 和 `strategy.min_cash_ratio` / `strategy.execution_buffer` 是个人参数的默认值；账户可以在 `account.yaml` 里覆盖，它们不影响目标比例。

### strategy

| 字段 | 范围/含义 |
|---|---|
| `type` | `inverse_vol`、`target_vol`、`bond_fusion`、`multi_cap`、`shrink_cap`、`tail_guard`、`nasdaq_guard` 或仅回测的 `nav_regime` |
| `bond` | 除 `inverse_vol` 外必填，资产池中作为债券的代码 |
| `target_vol` | 目标年化波动率，例如 `0.06`；范围 `(0, 1]` |
| `bond_step` | 债券上限每月最多变化的比例，`0` 代表不限，最大 `0.4` |
| `hot_cash_weight` | 仅融合类预设：波动急升触发防守时的目标现金，范围 `[0.10, 0.55]`；非默认时参与策略指纹 |
| `lookback` | 20–500 个有效收益 |
| `max_weight` | 风险资产预算中的单资产上限，且不得低于等权 |
| `cap_basis` | 仅 `invested` |
| `target_cash_weight` | 目标现金，范围 `[0, 1)` |
| `min_cash_ratio` | 交易后现金底线，不得高于目标现金 |
| `execution_buffer` | 买入预算缓冲，范围 `[0, 0.05)` |

`target_vol` 至少需要 3 个标的，使用 `max_weight: 0.50`、每月末信号、次交易日开盘。上述三个额外参数只放在预设的 `strategy` 中，参与策略指纹。限速依赖前期信号，历史不足时请扩大快照覆盖范围。见[四个预设](CANDIDATES.md)。

`nasdaq_guard` 是 `guard-nasdaq-4` 使用的类型，要求 513100 在四资产池中且不作为债券。60 日波动窗、250 个历史读数、75 分位和 0.70 配权输入乘数固定在策略里。分位预热需要 311 个交易日的收盘价，预热期间沿用多窗口防守的权重。见[纳指波动门](CANDIDATES.md#guard-nasdaq-4纳指波动门)。

### schedule

| 字段 | 支持值 |
|---|---|
| `every` | 仅 `1` |
| `unit` | `month`、`quarter`、`year` |
| `anchor` | `first`、`mid`、`last` |
| `execute` | `next_open`、`close` |
| `custom_dates` | 显式信号日期列表 |

未实现值在加载配置时直接返回 `CONFIG_INVALID` 或 `NOT_IMPLEMENTED`，不会等到运行中才失败。

### execution / fees / alerts

| 字段 | 含义 |
|---|---|
| `lot` | 整手份额，A 股 ETF 默认 100 |
| `min_trade` | 小于该权益比例的订单不生成 |
| `max_order_pct` | 单笔金额上限；`null` 表示不限制 |
| `fees.bps` | 单边费率基点 |
| `fees.min` | 单笔最低费用 |
| `alerts.drift` | `run-due` 的权重偏离阈值 |

## 回测配置

`config/backtest.yaml` 是默认真实回测配置。命令行 `--preset` 优先于配置文件顶层 `preset`，预设覆盖内联的资产池、策略和调度。删除 `preset` 即使用内联逆波动配置。旧名 `c0-270` 和 `diversified-5` 仍可用，分别对应 `classic-4` 和 `defensive-5`。主要字段：

```yaml
preset: guard-4
universe: [511270, 515100, 518880, 513100]
data:
  source: snapshot
  snapshot_dir: data/snapshot/latest
  missing_sessions: fail
backtest:
  start: "2020-07-03"
  end: latest
  initial_cash: 1000000
  benchmark: null
  risk_free: 0.0
  cash_yield: 0.015  # 现金年收益假设；省略为 0，与夏普无风险利率独立
  out: out/backtest
```

`end: latest` 表示使用本地快照最后一个交易日；需要固定区间时填具体交易日。

`data.source` 支持：

- `fixture`：CSV 宽表；
- `snapshot`：冻结快照；
- `db`：本地 SQLite。

`data.missing_sessions` 支持：

- `fail`：资产池任一标缺 bar 时停止，默认；
- `drop`：显式排除不完整交易日，并在报告中警告。

## 数据源参数

`signal`、`plan`、`gap`、`report`、`doctor`、`run-due` 以及持仓写入命令的 `--source` 支持：

| 值 | 数据 |
|---|---|
| `fixture` | 合成测试数据，新用户无需联网即可生成示例计划 |
| `snapshot` | `system.yaml` 指向的本地生成快照 |
| `db` | 本地 SQLite |

数据源分两层，默认值各自由配置决定，命令行 `--source` 优先级更高：

| 层 | 作用 | 默认值来源 | 命令 |
|---|---|---|---|
| 策略层 | 决定公共信号用哪套行情 | `config/presets/<preset>.yaml` 的 `data_source`，缺省 `fixture` | `signal`、`plan`、`gap` 的目标信号、`run-due` 的策略段 |
| 个人层 | 用于当前估值及金额持仓的 ETF 基准价 | `accounts/<id>/account.yaml` 的 `data_source`，缺省沿用策略配置的 `data_source` | `gap` 的当前估值、`report`、`run-due` 的偏离提醒、录入 `--value` 时的 ETF 参考价 |

- `plan` 依据信号冻结价、本地产品报价及公司行动估值；账户的 `data_source` 不直接参与计划估值。
- `gap`、`run-due` 和 `doctor` 的 `--source` 会同时覆盖两层；只覆盖一层时请改配置文件。本地个人产品报价由 `quotes set` 和 `quotes sync` 管理。
- `plan` 会校验策略和行情指纹，必要时重算信号；`gap` 优先使用最近信号日已保存的信号，缺失时才补算。
- 仓库不内置真实行情；自带的 `config/presets/guard-4.yaml` 已声明 `data_source: snapshot`，离线试跑需要显式 `--source fixture`。
