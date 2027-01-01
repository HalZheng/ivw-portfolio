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
| 公共策略 | `universe`、`strategy.type/lookback/max_weight/cap_basis/hot_cash_weight/cap_seed_*`、`schedule.*`、信号用的 `data_source` | 只能写在 `config/presets/<preset>.yaml` |
| 个人执行 | `execution.*`、`fees.*`、`alerts.*`、`strategy.min_cash_ratio`、`strategy.execution_buffer` | preset 给默认值，账户可覆盖 |
| 个人现金变体 | `strategy.target_cash_weight` | 账户可显式覆盖；会派生新的 `strategy_hash` 和独立信号，不再共享预设的公共信号 |
| 产品偏好 | `preferences.<策略代码>.buy` / `.sell` | 仅账户；填写当前快照内同方向的产品 ID（直接持仓可用其代码）；首选缺失或不足时按规则回退并警告 |
| 推送渠道 | `notify.channel`、`notify.key_env`、`notify.webhook_env`、`notify.secret_env`、`notify.app_id_env`、`notify.app_secret_env`、`notify.receive_id_env`、`notify.receive_id_type`、`notify.failure_alert`（可选备用渠道） | 仅账户；只写环境变量名，不写密钥 |
| 账户身份 | `id`、`label`、`role`、`preset`、估值用的 `data_source` | 只能写在 `accounts/<id>/account.yaml` |

例如场内 ETF 不需要常态现金时，可以在账户里把常态目标现金设为 0%，让策略仓满仓运行，只留一点执行调整池：

```yaml
# accounts/<id>/account.yaml
id: <id>
label: 我的场内账户
role: primary
preset: guard-4-515450-erp
strategy:
  target_cash_weight: 0.0   # 派生个人变体；公共回测分数不适用于它
  min_cash_ratio: 0.01      # 可选：调整池底线，独立于目标现金
```

`target_cash_weight: 0` 时信号只输出资产池内各标的的归一化权重（合计 100%），不再输出 `CASH` 目标；`min_cash_ratio` 是个人执行底线，独立于策略目标现金，可以高于或低于它。`hot_cash_weight` 仍由预设控制，波动急升防守触发时策略仍会主动切出现金（默认预设为 10%），这是策略防守而不是常态现金目标。该覆盖只影响本账户；其他绑定同一预设的账户仍使用预设的 10%。

```yaml
# accounts/demo/account.yaml
id: demo
label: 演示账户
role: primary
preset: guard-cash-4   # 绑定哪个策略配置
# data_source: snapshot # 可省略；省略时沿用策略配置的 data_source
```

账户里写公共参数会在加载时被拒绝，而不是被静默忽略：

- `universe`、`schedule` 或 `strategy` 里除 `min_cash_ratio`、`execution_buffer`、`target_cash_weight` 外的字段 → `CONFIG_INVALID`，并提示改到 `config/presets/<preset>.yaml`；
- 未知字段（例如把 `fees` 写成 `fee`）→ `CONFIG_INVALID`，避免"以为改了、其实没改"；
- `id` 必须与账户目录名一致。

## 推送配置 notify

`notify` 只能写在 `accounts/<id>/account.yaml`，写入共享预设会在加载时被拒绝。它只保存渠道和环境变量名，SendKey、Webhook URL、应用凭证与签名密钥都放在运行环境里：

```yaml
# Server酱
notify:
  channel: serverchan
  key_env: IVW_SERVERCHAN_KEY

# 飞书自定义机器人（Webhook 模式）
notify:
  channel: feishu
  webhook_env: IVW_FEISHU_WEBHOOK
  secret_env: IVW_FEISHU_SECRET   # 可选，开启签名校验时使用

# 飞书应用机器人（App 模式，发送卡片模板消息）
notify:
  channel: feishu
  app_id_env: IVW_FEISHU_APP_ID
  app_secret_env: IVW_FEISHU_APP_SECRET
  receive_id_env: IVW_FEISHU_RECEIVE_ID
  receive_id_type: chat_id   # 可选，默认 chat_id
```

| 字段 | 含义 |
|---|---|
| `channel` | `serverchan` 或 `feishu` |
| `key_env` | Server酱：保存 SendKey 的环境变量名 |
| `webhook_env` | 飞书 Webhook 模式：保存机器人 Webhook URL 的环境变量名 |
| `secret_env` | 飞书 Webhook 模式可选：保存签名校验密钥的环境变量名 |
| `app_id_env` | 飞书 App 模式：保存应用 App ID 的环境变量名 |
| `app_secret_env` | 飞书 App 模式：保存应用 App Secret 的环境变量名 |
| `receive_id_env` | 飞书 App 模式：保存接收者 ID 的环境变量名 |
| `receive_id_type` | 飞书 App 模式：`chat_id`（默认）、`open_id`、`user_id`、`union_id` 或 `email` |
| `failure_alert` | 可选：主渠道投递失败时使用的备用渠道，结构与上面的 `notify` 相同但不允许再嵌套 `failure_alert`；缺省关闭，不额外发消息 |

`failure_alert` 仅在主渠道投递失败时发一条脱敏告警，按账户+日期+错误码+渠道去重，本身失败不会递归；`doctor` 会把主渠道与备用渠道所需的环境变量名一并检查（只列名，不输出值）。

字段值必须是环境变量名（例如 `IVW_SERVERCHAN_KEY`），不能直接填密钥。Server酱按 SendKey 前缀自动选择 Turbo / Server酱³ / Max 入口。飞书两种模式二选一：Webhook 模式用自定义机器人，App 模式用应用凭证换取 tenant_access_token 后调用发送消息接口；两者都发送卡片 JSON 2.0 模板消息，卡片被业务拒绝时自动降级为文本消息。`notify` 不进入 `strategy_hash`、`execution_hash`、`config_hash` 或 `plan_hash`，之后添加或更换渠道不会使已有计划失效。用法见[推送通知](NOTIFY.md)。

账户 id 同时也是目录名，必须匹配 `^[a-z][a-z0-9-]{2,19}$`：3–20 位小写字母、数字或连字符，且以字母开头。

新建账户时先写 `account.yaml`，再用 `ivw init --account <id> --capital <金额> --date <实际日期>` 生成初始持仓快照。`plan` 只能使用信号日或更早的快照；月中可用 `gap`。

因此未覆盖 `target_cash_weight` 时，绑定同一个 preset 的所有账户拿到完全相同的 `StrategySpec` 和同一份目标比例；账户显式覆盖 `target_cash_weight` 时会派生独立的 `StrategySpec`、`strategy_hash` 和信号目录，不与原预设共享公共信号。想换其他策略参数（标的、算法、调度等）仍需换绑另一个 preset 或新建 preset。换绑后不再属于新资产池的旧持仓会按目标 0 在计划中卖出，详见[持仓说明](HOLDINGS.md)。

## 两类参数与指纹

| 类别 | 参数 | 指纹 |
|---|---|---|
| 策略结论 | `preset` 文件里的 `universe`、`strategy.type/lookback/max_weight/cap_basis/target_cash_weight/hot_cash_weight/cap_seed_*`、`schedule.*`，以及账户覆盖的 `strategy.target_cash_weight` | `strategy_hash` |
| 个人执行 | `execution.*`、`fees.*`、`alerts.*`、`preferences`、`strategy.min_cash_ratio`、`strategy.execution_buffer` | `execution_hash` |

- 未覆盖 `target_cash_weight` 时，绑定同一个 preset 的账户共享同一份目标比例；改手续费或提醒阈值不会改变它。
- 改 `lookback`、`max_weight`、`target_cash_weight`、`universe` 或调度会改变 `strategy_hash`，目标比例随之改变。账户覆盖 `target_cash_weight` 会得到独立的变体信号；预设自带的回测分数只适用于预设原值。
- `min_cash_ratio` 与 `execution_buffer` 写在 `strategy` 块里，但属于个人执行约束，不进入 `strategy_hash`。
- `min_cash_ratio` 是执行层调整池底线（`0 <= ratio < 1`），与策略目标现金相互独立，可以高于或低于 `target_cash_weight`。只覆盖 `target_cash_weight` 且未单独指定 `min_cash_ratio` 时，预设里显式写出的现金底线若高于新目标会自动压到新目标值；账户同时显式写出两者时按账户值保留。
- 信号用的 `data_source` 不进入 `strategy_hash`：行情内容由信号里的 `data_hash` 单独指纹，数据源本身写在信号键和信号文件里。`data_hash` 只指纹截至信号日实际消费的行情与公司行动，信号日之后新增的行不会改变它；非默认种子字段参与策略指纹。

`ivw signal` 只读取策略配置，不读任何账户和持仓：

```bash
ivw signal --preset guard-cash-4 --as-of 2026-10-30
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
| `data.primary` | 主行情源，目前仅支持 `tencent`；其他值返回 `NOT_IMPLEMENTED` |
| `data.verify` | 交叉校验源，目前仅支持 `eastmoney`；其他值返回 `NOT_IMPLEMENTED` |
| `data.strict_verify` | 默认是否等同 `ivw data sync --strict`（布尔值）；命令行 `--strict` 可显式开启，`--no-verify` 可跳过校验 |
| `data.snapshot_sessions` | 首次生成快照的默认交易日数量（正整数）；同一目录刷新只追加不裁旧行 |
| `runtime.timezone` | 当前仅作为运行口径信息 |

`system.yaml`、预设 YAML 与账户 YAML 的未知键、未知节和非法类型会在加载时返回 `CONFIG_INVALID`/`NOT_IMPLEMENTED`，不会被静默忽略。整数配置项（如 `lookback`、`every`、`lot`）不接受小数或布尔值。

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

- `exchange` 只能是 `SH` 或 `SZ`，并且是 `data sync` / `data actions detect` 选择行情代码前缀和 secid 的唯一真值；不填时抓取函数才按代码首位推断（例如临时产品代码）；
- `price_mode` 只实现 `raw_plus_dividends`；
- `currency` 只实现 `CNY`；
- 整手数量由 preset 的 `execution.lot` 统一配置，不在资产级重复声明；
- 未识别字段会返回 `CONFIG_INVALID`，不会静默忽略。

## preset

默认 `config/presets/guard-4-515450-erp.yaml`（2026-12-29 起沿用 2026-12-27 仅红利 vs 债规则；以下为展开字段，ERP 叠加参数在 `strategy` 中）：

```yaml
preset_id: guard-4-515450-erp
universe: [511270, 515450, 518880, 513100]
data_source: snapshot   # 信号用哪套行情；不写默认 fixture
strategy:
  type: erp_guard
  bond: "511270"
  target_vol: 0.06
  bond_step: 0.10
  lookback: 60
  max_weight: 0.50
  cap_basis: invested
  target_cash_weight: 0.10
  min_cash_ratio: 0.10
  execution_buffer: 0.002
  hot_cash_weight: 0.10
  erp_window: 1250
  erp_smooth: 4
  erp_lambda: 0.30
  erp_scope: dividend
schedule:
  every: 1
  unit: month
  anchor: last
  execute: next_close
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

`execution`、`fees`、`alerts` 和 `strategy.min_cash_ratio` / `strategy.execution_buffer` 是个人参数的默认值；账户可以在 `account.yaml` 里覆盖，它们不影响目标比例。`min_cash_ratio` 是执行层调整池底线，与 `target_cash_weight` 相互独立。账户也可以显式覆盖 `strategy.target_cash_weight`，这会派生新的 `strategy_hash` 和独立信号，属于个人现金变体；可用 `ivw backtest --preset <preset> --target-cash <ratio>` 单独回测该变体。快照里的现金是策略账户内可立即下单的调整池，不是生活费或货基账本，详见[个人投资者指南](INVESTOR.md#现金策略仓的调整池)。

### strategy

| 字段 | 范围/含义 |
|---|---|
| `type` | `inverse_vol`、`target_vol`、`bond_fusion`、`multi_cap`、`shrink_cap`、`tail_guard`、`nasdaq_guard`、`erp_guard` 或仅回测的 `nav_regime` |
| `bond` | 除 `inverse_vol` 外必填，资产池中作为债券的代码 |
| `target_vol` | 目标年化波动率，例如 `0.06`；范围 `(0, 1]` |
| `bond_step` | 债券上限每月最多变化的比例，`0` 代表不限，最大 `0.4` |
| `hot_cash_weight` | 仅融合类预设：波动急升触发防守时的目标现金，范围 `[0.10, 0.55]`；除 `bond_fusion` 外不得低于 `target_cash_weight`；非默认时参与策略指纹 |
| `cap_seed_date` | 限速回放的月末锚点，默认 `2020-12-31`；只在债仓策略中可用 |
| `cap_seed_value` | 锚点处的初始债仓档位，默认 `0.30` |
| `cap_legacy_seed_date` | 融合类策略在锚点之前使用的更早月末，默认 `2014-12-31`；留空表示不启用。非默认时参与策略指纹 |
| `erp_window` | 仅 `erp_guard`：股债利差滚动分位窗口（交易日），默认 `1250`，范围 `500..2500` |
| `erp_smooth` | 仅 `erp_guard`：对最近多少个月末信号的分位分数取平均，默认 `4`，范围 `1..24` |
| `erp_lambda` | 仅 `erp_guard`：倾斜强度，默认 `0.30`，范围 `(0, 1]`；被倾斜的风险资产乘 `exp(+λq)`、债券乘 `exp(−λq)` |
| `erp_scope` | 仅 `erp_guard`：倾斜范围，`dividend`（默认，只调红利 515450 vs 债 511270）或 `all_risky`（研究候选 `guard-4-515450-erp-all`，调红利/黄金/纳指全部风险资产 vs 债；外部检验未通过） |
| `lookback` | 20–500 个有效收益 |
| `max_weight` | 风险资产预算中的单资产上限，且不得低于等权 |
| `cap_basis` | 仅 `invested` |
| `target_cash_weight` | 常态目标现金，范围 `[0, 1)`；账户可显式覆盖并派生独立信号；为 0 时信号只输出资产权重（不输出 `CASH` 键） |
| `min_cash_ratio` | 交易后现金底线（执行层调整池），范围 `[0, 1)`，独立于目标现金；默认跟随目标现金 |
| `execution_buffer` | 买入预算缓冲，范围 `[0, 0.05)` |

`target_vol` 至少需要 3 个标的，使用 `max_weight: 0.50`。上述额外参数只放在预设的 `strategy` 中，参与策略指纹。

`bond_step > 0` 的债仓档位由上期档位每月最多移动 `bond_step` 推得。策略不保存可变状态，而是逐月向前回放直到上下界收敛；回放起点由 `cap_seed_date` / `cap_seed_value`（融合类还有 `cap_legacy_seed_date`）显式给出，默认值沿用历史研究口径。历史不足时报错会写明回放到哪个月末、离信号日几个月和使用的种子；`signal.md` 也记录本次回放起点与月数。需要缩短对早期历史的依赖时可显式改种子，但这会改变 `strategy_hash`，属于新信号变体。见[四个预设](CANDIDATES.md)。

`nasdaq_guard` 是 `guard-nasdaq-4` 使用的类型，要求 513100 在四资产池中且不作为债券。60 日波动窗、250 个历史读数、75 分位和 0.70 配权输入乘数固定在策略里。分位预热需要 311 个交易日的收盘价，预热期间沿用多窗口防守的权重。见[纳指波动门](CANDIDATES.md#guard-nasdaq-4纳指波动门)。

`erp_guard` 是默认 `guard-4-515450-erp` 使用的类型：在 `multi_cap` 规则之上读取 `data/macro/cn_erp_inputs.csv` 的中证红利股息率减前日 10 年国债收益率，用 `erp_window` 日滚动分位与最近 `erp_smooth` 个月末信号平均得到 q，按 `erp_scope` 调整权重（`dividend`：只对红利权重乘 `exp(+erp_lambda*q)`、债券乘 `exp(-erp_lambda*q)`；`all_risky`：红利/黄金/纳指都乘 `exp(+erp_lambda*q)`、债券乘 `exp(-erp_lambda*q)`），再归一化并保持单只 ≤45%；历史不足时不调整。需要 513100 与 518880 在四资产池中且不作为债券；`dividend` 还要求除债券、黄金、纳指外恰有一只红利资产。宏观输入刷新见 `scripts/update_macro_erp.py` 与 `docs/DATA.md`；宏观文件最新日期早于信号日时信号 `warnings` 会给出 `ERP_MACRO_STALE`，并以 `macro_hash` 决定旧信号缓存是否可复用。

### schedule

| 字段 | 支持值 |
|---|---|
| `every` | 仅 `1` |
| `unit` | `month`、`quarter`、`year` |
| `anchor` | `first`、`mid`、`last` |
| `execute` | `next_close`（默认，下一交易日收盘成交）、`next_open`（下一交易日开盘成交，自定义/旧研究口径）、`close`（信号日当天收盘成交，仅研究对照） |
| `custom_dates` | 显式信号日期列表 |

`execute` 省略时按内置预设的新标准默认为 `next_close`：信号日收盘算目标权重，下一交易日按当日收盘价成交（场内可在尾盘按收盘价附近下单，场外基金在当日 15:00 前提交按当日净值确认，与 `next_close` 时点一致）。`next_open` 保留给自定义配置和旧研究复现；`close` 假设能按信号日同一收盘价成交，不能当作可执行收益。完整回测口径见[回测口径](BACKTEST.md)。

未实现值在加载配置时直接返回 `CONFIG_INVALID` 或 `NOT_IMPLEMENTED`，不会等到运行中才失败。所有债仓策略（`target_vol`、`bond_fusion`、`multi_cap`、`shrink_cap`、`tail_guard`、`nasdaq_guard`、`erp_guard`、`nav_regime`）还会强制 `unit: month`、`anchor: last`、`every: 1` 且 `custom_dates` 为空，执行时点只允许 `next_close` 或 `next_open`（不允许同日 `close`），因为限速回放与防守逻辑按月末定义；其他类型可以使用表中列出的锚点和执行时点，但 `every` 目前只支持 `1`。15 个内置预设统一使用月末信号 / 下一交易日收盘执行（`next_close`）。

### execution / fees / alerts

| 字段 | 含义 |
|---|---|
| `lot` | 整手份额，A 股 ETF 默认 100 |
| `min_trade` | 小于该权益比例的订单不生成 |
| `max_order_pct` | 单笔金额上限；`null` 表示不限制；设置时必须 `>= min_trade`，否则加载时报 `CONFIG_INVALID` |
| `fees.bps` | 单边费率基点 |
| `fees.min` | 单笔最低费用 |
| `alerts.drift` | `run-due` 的权重偏离阈值 |

## 回测配置

`config/backtest.yaml` 是默认真实回测配置。命令行 `--preset` 优先于配置文件顶层 `preset`，预设覆盖内联的资产池、策略和调度。删除 `preset` 即使用内联逆波动配置。旧名 `c0-270` 和 `diversified-5` 仍可用，分别对应 `classic-4` 和 `defensive-5`。主要字段：

```yaml
preset: guard-cash-4
universe: [511270, 515450, 518880, 513100]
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
- 仓库不内置真实行情；自带的 `config/presets/guard-4.yaml`、`config/presets/guard-cash-4.yaml` 已声明 `data_source: snapshot`，离线试跑需要显式 `--source fixture`。
