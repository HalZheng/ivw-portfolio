# 配置参考

项目使用 YAML 配置，核心文件只有四类：

| 文件 | 作用 |
|---|---|
| `config/system.yaml` | 本地数据路径、在线数据源和运行时信息 |
| `config/assets.yaml` | 可用 ETF 的基础信息 |
| `config/presets/*.yaml` | 策略、调度、执行和提醒参数 |
| `accounts/<id>/account.yaml` | 账户使用的 preset 与资产池 |

回测另有独立配置 `config/backtest*.yaml`，不会读取账户持仓。

## 配置合并

账户配置先加载 preset，再深度合并 `account.yaml`；账户中的同名字段覆盖 preset。

```yaml
# accounts/demo/account.yaml
id: demo
label: 演示账户
role: primary
preset: c0-270
data_source: fixture
universe: [511270, 515100, 518880, 513100]
```

`data_source` 是该账户未传 `--source` 时使用的默认数据源，可为 `fixture`、`snapshot` 或 `db`；真实账户建议设为 `snapshot`。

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

默认 `config/presets/c0-270.yaml`：

```yaml
strategy:
  type: inverse_vol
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

### strategy

| 字段 | 范围/含义 |
|---|---|
| `type` | 仅 `inverse_vol` |
| `lookback` | 20–500 个有效收益 |
| `max_weight` | 风险资产预算中的单资产上限，且不得低于等权 |
| `cap_basis` | 仅 `invested` |
| `target_cash_weight` | 目标现金，范围 `[0, 1)` |
| `min_cash_ratio` | 交易后现金底线，不得高于目标现金 |
| `execution_buffer` | 买入预算缓冲，范围 `[0, 0.05)` |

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

`config/backtest.yaml` 是默认真实回测配置。主要字段：

```yaml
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

`plan`、`report`、`doctor` 和 `run-due` 的 `--source` 支持：

| 值 | 数据 |
|---|---|
| `fixture` | 合成测试数据，默认选项，新用户无需联网即可生成示例计划 |
| `snapshot` | `system.yaml` 指向的本地生成快照 |
| `db` | 本地 SQLite |

账户可用 `data_source` 设置默认数据源；命令行 `--source` 优先级更高。真实账户建议配置 `data_source: snapshot`，仓库不内置真实行情。
