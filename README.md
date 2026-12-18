# ivw — 场内 ETF 多资产配置、回测与调仓计划

`ivw` 帮助个人投资者用境内上市 ETF 配置多类资产，把策略研究、前瞻观察和个人持仓调仓连起来。项目从逆波动加权（Inverse Volatility Weighting，IVW）起步，现已支持动态风险预算、相关性调整和尾部风险研究：

- 用真实历史行情做可复现回测；
- 先算策略结论：这次该配多少比例；
- 再算个人结论：结合你的持仓，今天该买多少、卖多少；
- 在信号日、执行日和持仓未更新时给出提醒；
- 不接券商、不自动下单、不保存账户密码。

项目默认示例固定为四只 ETF，但策略、资产池和数据源都可以通过配置替换。

**从哪套策略开始？** `ivw backtest` 和演示账户默认使用四资产多窗口防守 `guard-4`。想降低换手可比较 `classic-4`，五资产可看 `defensive-5`。研究候选 `guard-cash-4` 在波动急升时把风险仓换成现金；[`guard-nasdaq-4`](docs/CANDIDATES.md#guard-nasdaq-4纳指波动门) 在纳指波动不高时适度增配纳指，[`guard-soe-4`](docs/CANDIDATES.md#guard-soe-4央企红利观察预设) 用央企红利替换红利低波、仅作观察。完成快照后，在月末收盘运行 `ivw observe --preset guard-4` 开始前瞻观察。详见[内置预设、旧名兼容和操作步骤](docs/CANDIDATES.md)。

- **第一次用或有资金进出？** [从旧持仓开始：迁移、加钱、取钱和成交后更新](docs/INVESTOR.md)
- **怎么选策略？** [v3 与 v2 双评分、可靠性证据和逐年验证](docs/VALIDATION.md) · [四资产等权与首轮 v1 评分](docs/SCORING.md)
- **四只 ETF 值得换吗？** [逐只移除、替换和扩容实验，附早期市场对照](docs/UNIVERSES.md) · [红利低波替代与第五资产测试](docs/ASSET-ALTERNATIVES.md)
- **涨时少配债、跌时多配债有用吗？** [动态债券上限、溢价与第五类资产](docs/DEFENSE.md)
- **给每个标的的波动率加系数有用吗？** [静态倾斜、动态规则与跨期检验](docs/COEFFICIENTS.md)
- **逆波动算法内部能改什么？** [波动率估计器、风险平价与组合波动目标](docs/IVW-INTERNALS.md)
- **波动急升时多留现金有用吗？** [两段样本与压力下的防守对照](docs/VOL-RISK-OFF.md)
- **只想知道还差多少钱？** [混合持仓、净值、在途和执行确认](docs/HOLDINGS.md) · [通知设计（规划）](docs/PERSONAL-PLAN.md)

## 月中：先预览，到账后再更新

```bash
# 离线练习：在演示账户的全现金余额上预览入金 8000 元，不会修改持仓
ivw gap --account demo --as-of 2026-11-18 --cash-change 8000 --source fixture
```

实际账户用自己的 ID 和真实行情。`gap --cash-change -8000` 预览取款；`holdings update --cash 32000` 记录实际余额。**已经更新到账余额后，请用 `gap --buy-only`，不要再加一次 8000。** `gap` 按最近一期信号给出金额指引；信号日用 `plan` 生成正式计划，直接持有策略 ETF 且无在途或待核对分红时提供整手清单，其他情况按资产方向提供金额建议。

## 两步走：先策略，后个人

**第一步，策略配置 → 目标比例。**

一个策略配置就是 `config/presets/` 下的一个文件，里面写清楚"买哪些标的、怎么算权重、什么时候调"：

```yaml
# config/presets/guard-4.yaml
universe: [511270, 512890, 518880, 513100]   # 买哪些
data_source: snapshot                        # 信号用哪套行情；不写默认 fixture
strategy:
  type: multi_cap
  bond: "511270"
  target_vol: 0.06
  bond_step: 0.10
  lookback: 60          # 用最近 60 个交易日算波动率
  max_weight: 0.50      # 单个标的上限 50%
  target_cash_weight: 0.10
schedule:
  unit: month
  anchor: last          # 每月最后一个交易日出信号
  execute: next_open    # 下一个交易日开盘执行
```

想要几个策略就写几个文件。同一份配置对所有人算出**同一个结论**：

```bash
ivw signal --preset guard-4 --as-of 2026-10-30 --source fixture
```

输出就是"这次各标的该占多少比例"，不涉及任何人的持仓，可以直接群发。

**第二步，账户绑定策略配置 → 自己的调仓计划。**

每个账户只写自己绑哪个策略，以及自己的交易习惯：

```yaml
# accounts/demo/account.yaml
id: demo
label: 演示账户
role: primary
preset: guard-4         # 绑定哪个策略配置
# data_source: snapshot # 可省略；只用于个人层估值（report、偏离提醒）
```

```bash
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

工具拿同一个目标比例，加上这个账户的最新现金和份额，算出只属于他的订单：先卖后买、整手、留够现金底线。同一个信号，两个人的订单通常不一样。

账户文件只能写"我是谁"和"我的交易习惯"：绑哪个策略、整手、费率、现金底线、提醒阈值、个人估值用的数据源。标的、权重算法、调度和**信号用的行情源**都属于策略配置；账户里写这些会在加载时被拒绝，所以同一个策略配置永远对应同一份公共结论。

仓库不内置真实行情，自带的 `guard-4` 策略配置声明了 `data_source: snapshot`。所以上面两条命令都显式加了 `--source fixture`：还没有生成本地快照时用它就能离线跑通，输出会带 `SYNTHETIC_DATA` 警告；生成本地快照后去掉 `--source`，用的就是真实行情。

**为什么要分两步**

- 策略结论和"谁持仓、持仓多少"完全无关，所以可以一个人算、所有人用；
- 有人没更新持仓、或者持仓文件坏了，不影响其他人收到策略结论；
- 个人参数（整手、费率、现金底线、提醒阈值）改了，只影响他自己的计划，不会改变策略结论；
- 想换策略就换绑另一个策略配置，或者新建一个策略配置，而不是在账户里偷偷改参数。

## 默认示例

| 代码 | 场内简称 | 类型 |
|---|---|---|
| 511270 | 10年地方债ETF海富通 | 债券 ETF |
| 512890 | 红利低波ETF | 股票 ETF |
| 518880 | 黄金ETF华安 | 商品 ETF |
| 513100 | 纳指ETF国泰 | QDII ETF |

默认策略：

- 以 `fusion-4` 为基础，综合 60、90、120 日相关性分配非债资产；
- 波动急升时增配债券，连续高波动但市场反弹时解除额外防守。默认请求至少 500 日快照用于预热；
- 单资产风险预算上限：50%，再乘以风险资产仓位 90%；
- 目标现金：10%，交易现金底线 10%；
- 信号日：每月最后一个上交所交易日收盘；
- 执行日：下一交易日开盘；
- 交易单位：100 份整手；
- 费用：单边 5 bps，最低 5 元；
- 执行缓冲：权益的 0.2%；
- 不加杠杆、不做空，默认回测按现金年收益 1.5% 粗估。

经典版 `classic-4` 只按逆波动率分配；默认版会考虑资产相关性，两者均不保证各资产风险贡献相等。

## 数据不随代码分发

仓库**不内置任何真实行情、公司行动快照或 `bars.csv`**。拉取代码后，真实数据由你自己抓取并生成：

```bash
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27
ivw data check --account demo --as-of 2026-11-27
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
ivw backtest
```

`data sync` 会自动创建 `data/` 和 `data/market.db`，不需要手工建目录。公司行动模板是**可选**的：没有 `data/actions/seed.csv` 时同步照常完成，只会提示 `ACTIONS_SEED_MISSING`，同时回测会忽略分红和拆分。需要登记公司行动时先建目录再复制模板：

```bash
# Linux / macOS
mkdir -p data/actions && cp examples/actions/seed.example.csv data/actions/seed.csv
# Windows PowerShell
New-Item -ItemType Directory -Force data\actions | Out-Null; Copy-Item examples\actions\seed.example.csv data\actions\seed.csv
```

`data/`、`out/` 和账户运行产物均被 `.gitignore` 排除，生成的文件不会被误提交。回测包含预热期、整手取整、费用、现金底线和公司行动（公司行动取决于 `seed.csv` 里有没有核对过的记录）；结果取决于你获取的数据，历史回测不构成未来收益目标。

只想离线验证代码时，可使用仓库内的合成 fixture：

```bash
ivw backtest --config config/backtest.example.yaml
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

合成数据不代表真实收益。

## 安装

需要 Python 3.12 或更高版本（`python --version` 可确认）。请在克隆后的仓库根目录执行：

```bash
python -m venv .venv
```

然后**先激活虚拟环境再安装**，否则 `pip` 会装到系统 Python，`ivw` 命令也找不到：

```bash
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# Windows CMD
.\.venv\Scripts\activate.bat
# Linux / macOS
source .venv/bin/activate
```

激活后安装（只使用工具时不需要 `[dev]`）：

```bash
python -m pip install -e .           # 使用
python -m pip install -e ".[dev]"    # 需要跑测试和代码检查时
```

不想激活也可以，直接调用虚拟环境里的可执行文件：Windows 用 `.venv\Scripts\ivw.exe`，Linux/macOS 用 `.venv/bin/ivw`。PowerShell 若提示禁止执行脚本，可改用 `activate.bat` 或直接调用 `ivw.exe`。

项目默认从当前仓库根目录读取 `config/`、`accounts/` 和 `examples/`；`ivw` 命令应在仓库根目录运行，或通过全局 `--root` 指定仓库路径。

## 发布方式

这个项目**不发布 PyPI 包，也不提供二进制安装包**。成品就是源码仓库本身：拉代码 → 安装 → 自行获取行情 → 运行 CLI。CI 只做测试、代码检查和构建验证，不上传任何制品。

仓库推送后可直接使用：

```bash
python -m pip install "git+https://github.com/HalZheng/ivw-portfolio.git"
ivw --help
```

## 信号日与 `--as-of`

`signal`、`plan` 的 `--as-of` **必须正好是信号日**。默认策略的信号日是每月最后一个上交所交易日，例如 2026-10-30、2026-11-30。

- 传其他交易日：返回 `NOT_SIGNAL_DATE`，并直接告诉你应该用哪一天；
- 传非交易日：返回 `NOT_SESSION`；
- 传数据里还没有的信号日：返回 `DATA_MISSING_SIGNAL`，并提示当前数据覆盖到哪天。

不确定今天是不是信号日、或者今天有没有待办事项时，用 `run-due` 最省事：它对非信号日不会报错，只会把该提醒的事列出来。

## 五分钟上手

### 0. 先体检：缺什么一目了然

```bash
ivw doctor --account demo --source fixture
```

`doctor` 逐项检查策略配置、资产登记、持仓快照和所选数据源，缺哪个文件会直接给出路径。去掉 `--source fixture` 就是检查真实数据源是否已就绪。

### 1. 先用合成数据离线跑通

```bash
ivw backtest --config config/backtest.example.yaml
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

合成 fixture 用于验证安装和代码行为，不代表真实行情。

### 2. 获取真实行情并生成快照

```bash
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27
ivw data check --account demo --as-of 2026-11-27
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
ivw backtest
```

真实回测读取本地生成的 `data/snapshot/latest/bars.csv`；结果写入 `out/backtest/`：

```text
summary.json   指标、期末状态、数据与配置指纹
equity.csv     逐日权益与回撤
weights.csv    逐日实际权重（含 CASH）
trades.csv     成交明细
report.md      可读报告
```

### 3. 查看默认持仓快照

```bash
ivw holdings show --account demo
```

`demo` 是演示账户：100 万现金、无持仓，不对应任何真实账户。

### 4. 只算策略结论（不需要任何持仓）

```bash
ivw signal --preset guard-4 --as-of 2026-10-30 --source fixture
```

标的不用再传，它写在策略配置里。输出：

- 各标的目标比例和信号日收盘价；
- 年化波动率；
- `strategy_hash`、`data_hash`、`signal_hash`；
- `signal.json`、`targets.csv` 和 `signal.md`，落在 `out/signals/` 下。

### 5. 生成一次调仓计划

```bash
ivw plan --account demo --as-of 2026-10-30 --source snapshot
```

使用本地生成的真实快照；还没算过策略结论时会自动先算一遍，算过且数据没变就直接复用。信号用哪套行情由策略配置的 `data_source` 决定，`--source` 可以临时覆盖。账户自己的 `data_source` 用于 `gap`、`report` 和偏离提醒的估值，也用于录入 `--value` 时选取 ETF 基准价。

下面是整手计划的输出：

- 目标比例；
- 当前现金和份额；
- 先卖后买的整手订单；
- 参考价、限价、预计金额和费用；
- 计划后现金；
- 预计执行后比例、和目标的差距，以及没调到位的原因（整手取整 / 最小成交 / 单笔上限 / 现金底线）；
- `plan.json`、`planned.csv` 和 `plan.md`。

金额计划输出同名文件，`planned.csv` 改为按方向列出金额建议，`plan.json` 中 `orders` 为空。计划使用信号日冻结的 ETF 参考价，并按信号日可用的本地报价估值其他产品。

如果你在第 1 步已经用 fixture 生成过同一个信号日（2026-10-30）的计划，这里会返回 `PLAN_STALE`：确认后加 `--force` 覆盖旧计划。

```bash
ivw plan --account demo --as-of 2026-10-30 --source snapshot --force
```

### 6. 成交后覆盖最新持仓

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

`holdings set` 是**完整覆盖**：每次必须提供最新现金和全部非零持仓；全部清仓时使用 `--empty`。上面的 `\` 续行只适用于 Linux/macOS；Windows PowerShell 请写成一行，或用反引号 `` ` `` 续行。

### 7. 看看当前持仓值多少

```bash
ivw report --account demo --source fixture
```

`report` 用账户自己的数据源给最新持仓估值，输出权益、可用现金、待到账金额和各方向市值及权重，并写入 `accounts/<id>/reports/<日期>.md`。`--as-of` 省略时默认今天；策略 ETF 取截至该日的最近收盘价，其他产品按[持仓估值规则](docs/HOLDINGS.md)取价。

### 回测配置怎么选

| 文件 | 数据源 | 用途 |
|---|---|---|
| `config/backtest.yaml` | snapshot | 默认真实回测，`ivw backtest` 不带参数时用它 |
| `config/backtest.example.yaml` | fixture | 离线验证，不需要任何真实数据 |
| `config/backtest.snapshot.example.yaml` | snapshot | 短区间真实回测示例 |
| `config/backtest.c0-270.yaml` | snapshot | 经典逆波动对照，输出到 `out/backtest-c0-270` |
| `config/backtest.c0-270.close.yaml` | snapshot | 研究对照：信号日收盘执行，不能当作可执行收益 |

## 新建自己的账户

1. 账户目录名就是账户 id：3–20 位小写字母、数字或连字符，且以字母开头（例如 `zhangsan`、`my-2`）。
2. 新建 `accounts/<id>/account.yaml`，只写身份和绑定的策略配置：

```yaml
id: <id>          # 必须与目录名一致
label: 我的账户
role: primary
preset: guard-4    # 绑定哪个策略配置
```

3. 用 `ivw init` 生成初始持仓快照（全部现金）：

```bash
ivw init --account <id> --capital 500000 --date 2026-10-30
```

`--date` 填实际快照日期，省略时默认今天。若快照晚于要查看的信号日，`plan` 会返回 `HOLDINGS_AFTER_SIGNAL`；月中可用 `gap --buy-only` 参考最近一期信号。

4. 之后和 demo 一样使用：

```bash
ivw doctor --account <id> --source fixture
ivw plan --account <id> --as-of 2026-10-30 --source fixture
ivw holdings set --account <id> --date <成交日> --cash <现金> --position 511270=<份额>
```

账户里能改的是个人执行参数（`execution`、`fees`、`alerts`、`preferences`、`strategy.min_cash_ratio`、`strategy.execution_buffer`）和估值用的 `data_source`；标的、权重算法和调度属于策略配置。

## 持仓快照，不是严格账本

项目只要求调仓所需的最小状态：

```json
{
  "as_of": "2026-11-02",
  "cash": 111234.24,
  "positions": {
    "511270": 3600,
    "512890": 151900,
    "518880": 14500,
    "513100": 49700
  }
}
```

中间成交、平均成本、已实现盈亏和历史资金流水都可以省略。项目不追求完整会计审计，只要最新现金和份额足以生成下一次调仓结论。

`holdings set` 完整替换，`holdings update` 只改给出的字段，`holdings history` 和 `restore` 查看或恢复备份。可混用直接份额、其他场内产品、场外基金份额及仅金额估算。`quotes sync` 单独更新产品价格，不会更改持仓。成交后用 `holdings confirm` 确认本期状态。

持仓快照日期**不能晚于信号日**：执行日成交后写入的快照只能用于下一个信号日的计划，对同一个信号日再跑 `plan` 会返回 `HOLDINGS_AFTER_SIGNAL`。

如果已有计划对应的持仓、信号、个人执行参数或估值发生变化，再次运行 `plan` 会返回 `PLAN_STALE`；确认后使用 `--force` 重新生成。

详见 [持仓快照说明](docs/HOLDINGS.md)。

## 提醒

```bash
ivw run-due --account demo --as-of 2026-10-30
```

`run-due` 可由外部调度器调用，默认按作用域、日期和事件去重，`PLAN_DUE` 额外按计划版本去重。它不会自动下单。未传 `--source` 时两层各用自己的数据源：策略层用策略配置的 `data_source`（决定公共信号），个人层用账户的 `data_source`（用于估值和偏离提醒，账户不写时沿用策略配置）；传了 `--source` 会同时覆盖两层。自带的 `guard-4` 已声明 `data_source: snapshot`，离线试跑加 `--source fixture`。

输出分两段：`signals` 是策略结论（每个策略一条，和持仓无关），`accounts` 是每个人自己的事。

策略事件：

- `SIGNAL_DUE`：信号日目标比例已算出，内容只有比例、参考价和指纹，没有任何订单；
- `DATA_MISSING`：这个策略的行情不可用。

账户事件：

- `PLAN_DUE`：已用最新持仓把目标比例转成个人调仓计划；
- `EXECUTION_DUE`：今天是执行日，计划仍有效且尚未确认；
- `PLAN_STALE`：执行日复核发现持仓、信号、产品报价或执行配置变化，暂停使用旧清单；
- `HOLDINGS_STALE`：执行日已过，尚未完整更新或明确确认；
- `DRIFT_ALERT`：最新持仓与计划目标偏离超过阈值；
- `HOLDINGS_MISSING` / `HOLDINGS_INVALID`：缺少或无法读取持仓快照；
- `DATA_MISSING` / `DATA_STALE`：需要的行情不可用或[报价过期](docs/HOLDINGS.md#报价何时算过期)，暂停对应指引。

若上一期计划仍未确认，`run-due` 暂缓生成同策略、同信号源的该账户新计划，策略结论照常产出。

## 更新真实行情

数据是本地生成物，不随代码分发。更新到更晚日期时：

```bash
ivw data sync --account demo --start 2020-01-01 --end 2026-12-07
ivw data check --account demo --as-of 2026-12-07
ivw data snapshot --account demo --as-of 2026-12-07 --sessions 1600 --allow-missing
ivw plan --account demo --as-of 2026-11-30 --source snapshot
```

最后一行的 `--as-of` 只能是**数据里已经有的信号日**：快照只到 2026-12-07 时，2026-12-31 还没有行情，会返回 `DATA_MISSING_SIGNAL`；12 月的信号要等月末行情到位后再生成。

默认行情主源是腾讯日 K，东财用于可选交叉校验（不可用时降级为 warning，`--strict` 才失败）。网络请求不进入自动测试，但解析和公司行动检测逻辑有 mock 单元测试。

### 公司行动：检测 → 核对 → 导入

```bash
ivw data actions detect --account demo --start 2020-07-03 --end 2026-11-27   # 候选写入 data/actions/<年份>.csv
# 人工核对基金公告后，只把确认的事件写进 data/actions/seed.csv
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27             # 导入 seed.csv 并刷新行情
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
```

也可以用 `ivw data actions import --account demo --file <csv>` 单独导入一份已核对的文件。

检测只是候选生成器，**不要整份导入**：低价 ETF 的 qfq/raw 比值带四舍五入噪声，几年的数据可能产出几百条候选（实测四只 ETF 六年 531 条），其中绝大多数不是真实分红；整份导入会让回测收益和波动率严重失真。`review` 行不能导入，会返回 `ACTION_REVIEW_REQUIRED`。导入后必须重新生成快照，回测和计划才会用上新的公司行动。

## 自定义资产池与策略

1. 在 `config/assets.yaml` 登记 ETF；
2. 复制 `config/presets/classic-4.yaml` 写一个新的策略配置：标的、权重算法、调度，以及信号用的 `data_source`；
3. 在 `accounts/<id>/account.yaml` 用 `preset` 绑定它，并用 `ivw init --account <id> --capital <金额> --date <信号日>` 生成初始持仓快照；
4. 复制 `config/backtest.yaml` 修改 `preset`、日期和数据源；直接配置逆波动资产池时删除 `preset`；
5. 运行 `ivw doctor`、`ivw backtest`、`ivw signal --preset <名字>` 和 `ivw plan`。

绑定同一个策略配置的多个账户共享同一份目标比例，各自的持仓和个人参数决定各自的订单；账户不能修改策略配置里的任何公共参数。

当前仅实现 `inverse_vol`、月度/季度/年度调度、`first/mid/last` 锚点和 `next_open/close` 执行。未实现选项会在配置加载时直接拒绝。

详见：

- [配置参考](docs/CONFIGURATION.md)
- [数据与公司行动](docs/DATA.md)
- [回测口径](docs/BACKTEST.md)
- [架构说明](docs/ARCHITECTURE.md)

## 开发与测试

```bash
python -m pytest -q --cov=ivw --cov-report=term
python -m ruff check src tests
python -m build
```

测试不依赖真实网络。当前覆盖策略权重、信号层、共享执行规则与未达标原因、持仓快照、计划、回测不变量、行情解析、公司行动检测、数据指纹、提醒和 CLI 端到端流程。

## 设计边界

- 不自动交易，不接券商 API；
- 不保存券商账号、密码或对账单；
- 真实账户配置、持仓、历史、报价和计划默认被 `.gitignore` 排除；[备份和恢复方法](docs/HOLDINGS.md#备份账户和演练恢复)；
- 缺失数据默认停止生成计划；估值报告可显示带日期和警告的已有报价；
- `execute: close` 仅用于研究对照，不能当作可执行收益；
- 基准对比目前是原始收盘价格收益口径，不代表含分红总收益；
- 现金收益按固定年率估算，不考虑盘中交易、申赎、税费和冲击成本模型；
- 回测是研究估算，不是可投资业绩。

## 许可与数据声明

代码采用 [MIT License](LICENSE)。仓库不分发真实行情或公司行动数据；你自己获取的数据须遵守提供方条款，详见 [数据声明](DATA-NOTICE.md)。

> 本项目仅用于量化研究和技术学习，不构成投资建议。历史回测不预示未来收益。
