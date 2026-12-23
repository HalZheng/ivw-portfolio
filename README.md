# ivw — 场内 ETF 多资产配置、回测、前瞻观察与调仓计划

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)
![Monthly Rebalance](https://img.shields.io/badge/rebalance-monthly-f59e0b?style=flat-square)
![No Broker API](https://img.shields.io/badge/broker-none-6b7280?style=flat-square)

## 📌 先看这里：30 秒了解 IVW

> **IVW PORTFOLIO · 多资产配置**
> `DIVERSIFICATION · DISCIPLINE · LONG-TERM`

**让投资更有章法**：不押注单一市场，不依赖主观预测。把资金分散投资于债券、红利股票、黄金和海外市场，通过定期调整，争取在获取长期收益的同时，控制整体投资风险。

> [!IMPORTANT]
> **🗓️ 最重要的投资纪律：每个月末调仓一次**
> **月底计算 · 次日执行 · 平时持有**
>
> 每个月末重新评估市场风险和资产比例，下一个交易日执行调整。平时不需要频繁操作，也不需要每天盯盘。

### 💰 01 / 资金如何分配？

| 资产 | 收益来源 | 权重 |
|---|---|---:|
| 🏛️ 地方政府债券 | 债券利息及价格变化 | **34.2%** |
| 💎 红利低波股票 | 股息收入与股票增值 | **36.2%** |
| 🥇 黄金 | 参与黄金价格变化 | **10.6%** |
| 🌐 纳斯达克 | 参与美国科技股市场 | **7.9%** |
| 💵 现金 | 保留流动性与防守空间 | **11.1%** |

以上是 2026-12-21 模拟组合的实际权重，**并非固定比例**，会随策略调整。

### 🔧 02 / 它是如何赚钱和控制风险的？

收益来自各类资产各自的市场回报，月度调仓负责在这些收益之间动态分配、避免仓位过度集中，最终体现为下方的风险收益指标。

**① 不同资产，提供不同收益来源** — 股票有股息和企业增长，债券有利息收入，黄金和海外股票也有各自的市场机会。让多种资产共同参与长期收益，而不是把所有希望押在一种投资上。

**② 涨多了适当卖，配置不足再补** — 举个简单例子：假设最初有 100 万元，计划一半投股票、一半投债券。

| 阶段 | 📈 股票 | 🏛️ 债券 | 占比 |
|---|---:|---:|---|
| 最初配置 | 50 万元 | 50 万元 | 50 / 50 |
| 股票上涨后 | 75 万元 | 50 万元 | 60 / 40 |
| 重新平衡 | 62.5 万元 | 62.5 万元 | 50 / 50 |

股票占比从 50% 升到 60%，组合风险也可能随之增加。卖出 12.5 万元股票、转投债券，恢复 50/50 配置。假如之后股票回调，之前卖出的部分就避免了进一步下跌；而如果股票继续上涨，提前减仓也可能少赚。长期反复进行这种调整，在不同资产涨跌交替时，有机会兑现部分涨幅、利用资产轮动改善组合表现，同时避免仓位越来越集中。

**③ 不同资产分散，降低单一风险** — 不同资产不一定同时涨跌。当股票表现不好时，债券或黄金有机会提供缓冲，降低整个组合对单一市场的依赖。模型还会根据近期波动调整各类资产的配置比例。

> [!NOTE]
> 🛡️ **额外防守机制**：市场触发高波动条件时，临时切换为 **45% 债券、55% 现金**，暂时退出风险资产。详见[转现金实验](docs/VOL-RISK-OFF.md)。

### 📊 03 / 历史表现如何？

| 📈 年化收益率 | ⚖️ 夏普比率 | 🛡️ 最大回撤 | 📊 年化波动率 |
|---:|---:|---:|---:|
| **13.85%** | **1.95** | **-4.25%** | **6.00%** |

回测区间：2021.01.04—2026.12.21；模拟本金 100 万元，包含模拟交易费用；夏普采用年化 1.5% 的无风险利率假设。

> [!WARNING]
> ⚠️ **需要了解的风险**：历史回测不代表未来收益，最大回撤不是未来亏损上限。当前默认策略的独立外部验证仍有不足，前瞻观察记录尚不充分。项目不连接券商，调仓订单需要人工执行。

**分散配置 · 定期再平衡 · 长期投资** — 让不同资产共同承担收益机会与风险，追求更好的长期风险收益比。

`OPEN SOURCE PROJECT` · [MIT License](LICENSE) · [github.com/HalZheng/ivw-portfolio](https://github.com/HalZheng/ivw-portfolio)

> 说明：50/50 案例仅用于解释再平衡原理，不是 IVW 实际配置。再平衡不保证盈利，也不保证每次都能低买高卖。历史回测仅供参考，不构成投资建议。

---

上面是给新手的直觉介绍；下面是给想动手运行或做策略研究的完整说明。

`ivw` 面向用境内上市 ETF 做多资产配置的个人投资者，把**策略研究 → 公共信号 → 个人订单 → 前瞻验证**做成一条可复现的链路。

项目从逆波动加权（Inverse Volatility Weighting，IVW）起步，现已扩展到目标波动、相关性调整、高波动防守、尾部共跌、纳指波动门、央企红利与账户净值状态等 **12 个内置预设**。同一份策略配置对所有人给出同一个目标比例，再结合各自持仓生成各自的整手订单或金额指引。

- **策略有层次**：从最简单的四资产逆波动（`classic-4`）到融合债仓（`fusion-4`）、相关性收缩（`shrink-4`）、多窗口防守（`guard-4`）、尾部共跌（`tail-4`）、波动转现金（`guard-cash-4`）、纳指波动门（`guard-nasdaq-4`）、央企红利（`guard-soe-4`），每个预设都能回测、出信号、前瞻观察并生成个人计划。
- **证据可复核**：每份回测给出当前 v4 表现评分（已取代 v2/v3），并附带压力场景（10 万元、额外滑点）、收益/风险归因和执行敏感性；候选预设的三项外部检验脚本、日志和摘要已纳入版本控制，结果作为风险提示而非一票否决，默认预设的准入与例外条件可机读检查。
- **策略信号与个人持仓分离**：策略结论只依赖策略配置和行情，不读取任何账户；账户绑定策略后，只处理自己的整手、费率、现金底线、提醒和估值。
- **能落地执行**：整手订单、金额指引、混合持仓、场外联接、在途资金、月末确认、偏离提醒、`gap` 资金进出预览，并有一整套防呆错误码。
- **数据自己掌控**：仓库不分发真实行情，`data sync` 从公开源拉取并生成本地快照；不接券商、不自动下单、不保存账户密码。

**从哪套策略开始？** `ivw backtest` 和演示账户默认使用四资产波动转现金 `guard-cash-4`（红利腿用 515450）；想要 512890 红利腿的基准规则看 `guard-4`，想降低换手看 `classic-4`，五资产看 `defensive-5`。`guard-nasdaq-4`、`guard-soe-4` 建议先只作前瞻观察，不建议直接作为默认实盘起点（技术上可绑定，但历史样本或外推证据较弱）。详见[内置预设、旧名兼容和操作步骤](docs/CANDIDATES.md)。

## 内置预设与怎么选

近期样本为 2021-01-04 至 2026-11-30。默认 `guard-cash-4` 的红利腿使用 515450（标普A股大盘红利低波50），其余预设使用 512890（红利低波）；四资产为 511270、红利、518880、513100，五资产另加 159985（豆粕 ETF）。口径：100 万元、10% 目标现金、月末信号次日开盘、单边万五最低 5 元、100 份整手，现金年化假设 1.5%。

| 预设 | 规则要点 | 近期年化 | 最大回撤 | v4 |
|---|---|---:|---:|---:|
| `guard-cash-4`（默认，515450） | 高波动防守触发时现金 55%、债 45%、风险仓清零 | 13.83% | -4.25% | **84.41** |
| `guard-4`（512890 基准） | 多窗口相关性调整 + 高波动防守 | 12.94% | -4.41% | 81.22 |
| `classic-4` | 四资产经典逆波动 | 9.73% | -4.16% | 73.79 |
| `defensive-5` | 五资产，目标波动 5% | 11.42% | -3.82% | 78.07 |
| `fusion-4` | 融合债仓 + 60 日相对反向 + 非债逆波动 1.5 次方 | 12.48% | -4.43% | 79.33 |
| `shrink-4` | `fusion-4` + 90 日相关性收缩 25% | 12.92% | -4.40% | 81.07 |
| `tail-4` | `guard-4` + 共跌时额外调整下行联动 | 13.10% | -4.41% | 81.57 |
| `adaptive-4` | 四资产，目标波动 6%，每月限速 | 12.31% | -4.83% | 76.80 |
| `balanced-5` | 五资产，目标波动 6%，每月限速 | 12.14% | -4.37% | 77.80 |
| `regime-4` | 市场状态 + 模拟账户净值回撤，**仅回测** | 13.26% | -4.85% | 81.32 |
| `guard-nasdaq-4`（观察） | 纳指 60 日波动不高时把纳指配权乘 `1 / 0.70` | 13.04% | -4.41% | 82.03 |
| `guard-soe-4`（观察） | 央企红利 561580 替换 512890，其余同 `guard-4` | 19.46%\* | -4.80% | — |

\* `guard-soe-4` 受 561580 上市时间限制只有 725 个日收益（2023-12 起），不足 756 期没有总分；同窗口 `guard-4` 年化 16.71%。`guard-cash-4` 同规则若用 512890 为 13.25% / -4.39% / v4 82.43（2021 起），2020-09 起 515450 为 v4 79.82、512890 为 76.88。v4 分数越高越好，不同版本分数不能直接相减。旧名 `c0-270` → `classic-4`、`diversified-5` → `defensive-5` 继续可用。

**为什么默认是 `guard-cash-4 + 515450`？**

- v4 下它是两个窗口的样本内第一：2021 起 84.41（对 `guard-4 + 512890` 81.22），2020-09 起 79.82（对 75.78）；压力 v4 83.04 / 78.39、5 万小资金 83.13 / 78.70 也都是第一。
- 515450 在 11 个可替换红利的预设、两个窗口里全部高于 512890；但 515450 只有 2020 年以来历史，超额集中在 2024、2026 年，2022、2025 年落后，这是采用它的主要代价。
- `guard-cash-4` 的三项外部检验在 v4 下仍差于 `guard-4`：美股 TLT 池 41.52 对 43.09、IEF 池 41.18 对 44.32，2005–2014 A 股代理 42.82 对 45.19，早期 CSCV PBO 0.557。这些检验改用不同市场/时期的代理资产，作为风险提示而非一票否决；默认走的是**显式记录的例外**，准入规则和四个可检查条件见[默认预设准入规则](docs/DEFAULT-PRESET.md)与 [`default-preset.json`](docs/default-preset.json)，前瞻满 756 期后必须复核。仍需知道现金防守的增益集中在 2022 年，2023-2026 窗口研究口径下它与 `guard-4 + 515450` 完全相同（v4 均为 88.36）。
- `guard-nasdaq-4 + 515450` 以 83.10 排第二；`tail-4 + 515450` 82.79、`guard-4 + 515450` 82.52、`guard-cash-4 + 512890` 82.43。`defensive-5` 最大回撤最低（-3.82%），代价是年化少约 1.5 个百分点；`classic-4` 年换手仅 77%，适合小资金或高成本账户；`guard-soe-4` 不够 756 期，只作观察。
- 想避开现金择时或 515450 的短历史，用 `--preset guard-4` 回到 512890 基准；想尝试别的预设用 `--preset` 切换，新规则先用 `ivw observe` 独立记录前瞻表现。

**研究地图**（想看推导和反例从这里进）：

| 想知道什么 | 读哪篇 |
|---|---|
| 相关性调整、债券限速与高波动防守怎么叠加 | [fusion 上的叠加实验](docs/FUSION-OVERLAYS.md) |
| 尾部共跌能否改善 `multi-cap` | [尾部共跌实验](docs/TAIL.md) |
| 市场四状态与组合净值回撤控制 | [状态规则](docs/REGIMES.md) |
| 波动急升时把风险仓换成现金 | [转现金实验](docs/VOL-RISK-OFF.md) |
| 债券上限、目标波动、第五资产、跨境溢价 | [防守参数研究](docs/DEFENSE.md) |
| 换红利标的或换第五类资产 | [替代品研究](docs/ASSET-ALTERNATIVES.md) |
| 没有场内账户、买场外联接选 A 还是 C | [场外费率研究](docs/OFFMARKET-FEES.md) |
| 12 个内置预设的阿尔法-贝塔四象限（可切时间范围） | [打开图表](阿尔法贝塔四象限_内置策略.html) · [复现脚本](examples/compare_alpha_beta.py) |
| 表现分 v4 与可靠性证据分 | [评分与验证](docs/VALIDATION.md) · [首轮评分](docs/SCORING.md) |
| 过拟合概率、美股池、2005–2014 A 股代理 | [外部验证](docs/EXTERNAL-VALIDATION.md) · [版本化脚本与日志](research/validation/README.md) |
| 默认预设为什么不只看样本内分数 | [准入规则](docs/DEFAULT-PRESET.md) · [机读记录](docs/default-preset.json) |
| 资产池、逐只移除与扩容实验 | [资产池研究](docs/UNIVERSES.md) |
| 逆波动内部变体、波动率估计器、风险平价 | [算法内部](docs/IVW-INTERNALS.md) · [波动率系数](docs/COEFFICIENTS.md) |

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

账户文件只能写"我是谁"、"我的交易习惯"和显式的现金配置：绑哪个策略、整手、费率、现金底线、提醒阈值、个人估值用的数据源，以及可选的 `strategy.target_cash_weight`。标的、权重算法、调度和**信号用的行情源**都属于策略配置；账户里写这些会在加载时被拒绝。覆盖 `target_cash_weight` 会派生新的 `strategy_hash` 和独立信号（例如场内账户用 0%、场外账户用预设的 10%），不再共享预设的公共信号；其他账户不受影响。

自带的 `guard-4` 策略配置声明了 `data_source: snapshot`。上面两条命令都显式加了 `--source fixture`：还没有生成本地快照时用它就能离线跑通，输出会带 `SYNTHETIC_DATA` 警告；生成本地快照后去掉 `--source`，用的就是真实行情。

**为什么要分两步**

- 策略结论和"谁持仓、持仓多少"完全无关，所以可以一个人算、所有人用；
- 有人没更新持仓、或者持仓文件坏了，不影响其他人收到策略结论；
- 个人参数（整手、费率、现金底线、提醒阈值）改了，只影响他自己的计划，不会改变策略结论；
- 想换策略就换绑另一个策略配置，或者新建一个策略配置，而不是在账户里偷偷改参数；换绑后不再属于新资产池的旧持仓会按目标 0 在下一份计划里卖出，见[持仓说明](docs/HOLDINGS.md)。

## 核心命令

| 我想…… | 命令 |
|---|---|
| 检查缺什么文件、数据源是否就绪 | `ivw doctor --account demo --source fixture` |
| 只算公共策略结论 | `ivw signal --preset guard-4 --as-of <信号日>` |
| 生成个人调仓计划（整手订单或金额指引） | `ivw plan --account demo --as-of <信号日>` |
| 看当下差额、月中资金进出预览 | `ivw gap --account demo [--cash-change 8000] [--buy-only]` |
| 给最新持仓估值 | `ivw report --account demo` |
| 记录入金/出金（现金流台账） | `ivw cashflow add\|list\|void\|opening --account demo ...` |
| 查看实盘收益（TWRR/MWRR）与报告 | `ivw performance --account demo [--as-of <日期>] [--json] [--open]` |
| 查看/覆盖/局部更新/确认持仓 | `ivw holdings show\|set\|update\|confirm --account demo ...` |
| 拉取场外净值或映射产品报价 | `ivw quotes sync --account demo` |
| 到期检查与幂等提醒 | `ivw run-due --account demo --as-of <日期>` |
| 推送信号日个人调仓差额到手机 | `ivw notify --account demo --as-of <日期>` |
| 前瞻观察：冻结当日收盘并回放旧信号 | `ivw observe --preset guard-4` 或 `ivw observe --all-candidates` |
| 信号日一体调度：同步行情→校验→快照→推送 | `ivw ops --as-of <信号日>` |
| 回测 | `ivw backtest --preset guard-4` |
| 拉取/检查/生成行情快照 | `ivw data sync\|check\|snapshot ...` |

默认示例的四只 ETF（`guard-cash-4`，其余预设红利腿仍为 512890）：

| 代码 | 场内简称 | 类型 |
|---|---|---|
| 511270 | 10年地方债ETF海富通 | 债券 ETF |
| 515450 | 标普A股大盘红利低波50ETF南方 | 股票 ETF |
| 518880 | 黄金ETF华安 | 商品 ETF |
| 513100 | 纳指ETF国泰 | QDII ETF |

`guard-cash-4` 默认参数要点：60 日回看；债仓融合 EWMA40 与 6% 目标波动两套估计，每月最多移动 10 个百分点；非债按波动率和 60 日相对强弱分配，再用 60/90/120 日平均相关性避免重复押注；单资产上限 50%；波动急升（60/120 日波动比均值 > 1.2）时债券提到 45%、现金提到 55%、风险仓清零（`guard-4` 同条件只把债券提到 45%、现金 10%、风险仓压缩到 45%），连续高波动但市场反弹时解除额外防守。默认执行参数：100 份整手、单边 5 bps 最低 5 元、目标现金 10%、交易现金底线 10%、执行缓冲为权益的 0.2%。默认请求至少 500 日快照用于预热；含任意债仓策略（`BOND_STRATEGIES`）时未指定 `--sessions` 会取系统设置与 500 中的较大值。不加杠杆、不做空，默认回测按现金年收益 1.5% 粗估。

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

仓库**不内置任何真实行情、公司行动快照或 `bars.csv`**。真实数据由你自己抓取并生成：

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

`data/`、`out/` 和账户运行产物均被 `.gitignore` 排除。回测包含预热期、整手取整、费用、现金底线和公司行动（取决于 `seed.csv` 有没有核对过的记录）；结果取决于你获取的数据，历史回测不构成未来收益目标。

默认回测结果写入 `out/backtest/`：

```text
summary.json   指标、期末状态、数据与配置指纹（含 v4 表现评分卡）
equity.csv     逐日权益与回撤
weights.csv    逐日实际权重（含 CASH）
trades.csv     成交明细
attribution.csv 逐只收益与风险贡献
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

标的不用再传，它写在策略配置里。输出各标的目标比例、信号日收盘价、年化波动率和 `strategy_hash`、`data_hash`、`signal_hash`，产物 `signal.json`、`targets.csv`、`signal.md` 落在 `out/signals/` 下。

### 5. 生成一次调仓计划

```bash
ivw plan --account demo --as-of 2026-10-30 --source snapshot
```

使用本地生成的真实快照；还没算过策略结论时会自动先算一遍，算过且数据没变就直接复用。信号用哪套行情由策略配置的 `data_source` 决定，`--source` 可以临时覆盖。账户自己的 `data_source` 用于 `gap`、`report` 和偏离提醒的估值，也用于录入 `--value` 时选取 ETF 基准价。

整手计划的输出包括目标比例、当前现金和份额、先卖后买的整手订单、参考价/限价/预计金额和费用、计划后现金、预计执行后比例与目标的差距及未调到位原因（整手取整 / 最小成交 / 单笔上限 / 现金底线），并写出 `plan.json`、`planned.csv`、`plan.md`。

若账户有混合产品、在途或待核对分红，则输出金额计划：同名文件，`planned.csv` 按方向列出金额建议，`plan.json` 中 `orders` 为空。计划使用信号日冻结的 ETF 参考价，并按信号日可用的本地报价估值其他产品。

如果第 1 步已用 fixture 生成过同一个信号日（2026-10-30）的计划，这里会返回 `PLAN_STALE`，确认后加 `--force` 覆盖旧计划：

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

## 月中资金进出与持仓管理

```bash
# 离线练习：在演示账户的全现金余额上预览入金 8000 元，不会修改持仓
ivw gap --account demo --as-of 2026-11-18 --cash-change 8000 --source fixture
```

实际账户用自己的 ID 和真实行情。`gap --cash-change -8000` 预览取款；到账或转出后，建议用 `ivw cashflow add --account <id> --date <到账日> --amount -8000 --also-cash` 同时记现金流并更新快照现金；只改快照余额也可以用 `holdings update --cash 32000`，但那样收益口径会少一笔外部流。**已经写回余额后，请用 `gap --buy-only`，不要再加一次 8000。** `gap` 按最近一期信号给出金额指引；信号日用 `plan` 生成正式计划，直接持有策略 ETF 且无在途或待核对分红时给出整手清单，其他情况按方向给出金额建议。

### 持仓快照，不是严格账本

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

- `holdings set` 完整替换，`holdings update` 只改给出的字段，`holdings history` 和 `restore` 查看或恢复备份；
- 可混用直接份额、其他场内产品（`--exchange`）、场外基金份额（`--otc`）及仅金额估算（`--value`）；`quotes sync` 单独更新产品价格，不会更改持仓；
- 成交后用 `holdings confirm --status executed|partial|skipped` 确认本期状态；
- 申购未确认、赎回未到账可记在途，确认后用 `--settle` 结清；
- 更多格式与示例见[持仓快照说明](docs/HOLDINGS.md)和[个人投资者指南](docs/INVESTOR.md)。

持仓快照日期**不能晚于信号日**：执行日成交后写入的快照只能用于下一个信号日的计划，对同一个信号日再跑 `plan` 会返回 `HOLDINGS_AFTER_SIGNAL`。

如果已有计划对应的持仓、信号、个人执行参数或估值发生变化，再次运行 `plan` 会返回 `PLAN_STALE`；确认后使用 `--force` 重新生成。`run-due` 在执行日也会复核这些输入，发现计划失效时返回 `PLAN_STALE` 并暂停使用旧清单。

## 实盘收益（TWRR / MWRR）与现金流台账

持仓快照只记录最新余额，不是账本。实盘有工资入金、大额取款时，账户权益涨跌里混着"钱本身变多或变少"，直接用期末权益算收益率会把出入金当成策略本事。`performance` 把两者拆开：

- **现金流台账** `accounts/<id>/state/cashflows.json`（append-only）：只记录资金跨越投资组合边界（银行 ↔ 证券/基金账户）的实际转入、转出。调仓、申赎、在途、分红、费用都不算外部现金流。
- **单位净值（TWRR）**：按持仓历史快照时间线 + 当日行情（场内 raw 收盘价、场外单位净值）重建逐日权益，入金按当日收盘净值折算份额、不改当日净值；可与基金净值、回测直接对比。
- **资金加权（MWRR / XIRR）**：按期初权益、每笔入金/出金与期末权益求年化内部收益率；**累计收益金额** = 期末权益 − 累计净投入（期初权益 + 期间净入金）。
- 快照不要求每天生成：份额不变时用最近快照 × 当日价格；份额变化时请把 `--date` 填成实际成交/执行日，确认后自动留 history 备份。

```bash
# 到账后记一笔入金，并同时更新持仓快照现金（不写重复：request-id 幂等）
ivw cashflow add --account demo --date 2026-12-10 --amount 10000 \
  --note "工资" --also-cash --request-id msg-001
ivw cashflow list --account demo                      # 查流水、状态与 ledger_hash
ivw cashflow add --account demo --date 2026-12-10 --amount 10000 --also-cash \
  --request-id msg-001 --if-hash <ledger_hash>       # 写前乐观锁（重试仍会幂等返回原条目）
ivw cashflow void --account demo --id <流水id> --note "记错"   # 追加等额反向条目冲正，不删改历史
ivw cashflow void --account demo --id <流水id> --also-cash     # 冲正同时把金额从当前快照现金反向计回
ivw cashflow opening --account demo --date 2026-12-01          # 一次性建账；省略时自动取最早快照
ivw performance --account demo                       # 文本摘要 + 写 accounts/demo/reports/performance.html
ivw performance --account demo --as-of 2026-11-30 --json
ivw performance --account demo --open                # 打开自包含 HTML（内嵌 ECharts，无 CDN）
```

说明：

- `performance.html` 首页是累计收益金额，净值曲线上的出入金只打点不改曲线，TWRR / MWRR 可切换，附年度成绩、现金流流水与对账诊断（重建权益 vs `value_portfolio`、数据滞后、重复快照提示）。
- 流水日期不晚于当前持仓快照日期时，`cashflow add` 必须带 `--also-cash`（否则台账与快照现金会分叉）；若用户之前已把含这笔钱的余额报进快照，用 `--already-in-cash`（与 `--also-cash` 互斥）。流水日期还必须晚于上一份快照，否则拒绝并提示先核对持仓。
- 默认统计起点是账本 `opening` 指定的日期；没有 opening 时自动取最早一份持仓快照，期初权益**始终**由快照与行情重建。`cashflow opening --equity` 只用于核对（与重建值相差超过 1 元会报错），不能覆盖重建值；如实际权益不同请修正持仓快照。建账日及之前的流水计入期初权益。
- 场外 T+1 口径：外部现金流按资金实际到账/划出日记录（申购、赎回本身不是流）；场外产品按 `quotes.json` 的净值日期估值，份额按确认后 App 显示的实际份额填报；在途申购计入对应资产、在途赎回计入应收款（与 `report` 估值一致），期间不记现金流；分红、手续费同样不计流。
- `performance` 默认数据源：账户 `data_source` 为 `snapshot` 且本地有 `data/market.db` 时优先用 `db` 以覆盖更长历史，否则用账户 `data_source`；`--source` 可显式覆盖。
- 若该账户已有现金流台账或已生成 `performance.html`，`holdings update/confirm/set/restore` 与 `cashflow add/void/opening` 成功后会尽力刷新 `performance.html`；刷新失败只在 stderr 告警，不影响主命令。
- 个人账户的配置、台账、历史和报告默认被 `.gitignore` 排除；`accounts/<id>` 是唯一账本，请与 `history/` 一起整体备份。

## 信号日与 `--as-of`

`signal`、`plan` 的 `--as-of` **必须正好是信号日**。默认策略的信号日是每月最后一个上交所交易日，例如 2026-10-30、2026-11-30。

- 传其他交易日：返回 `NOT_SIGNAL_DATE`，并直接告诉你应该用哪一天；
- 传非交易日：返回 `NOT_SESSION`；
- 传数据里还没有的信号日：返回 `DATA_MISSING_SIGNAL`，并提示当前数据覆盖到哪天。

不确定今天是不是信号日、或者今天有没有待办事项时，用 `run-due` 最省事：它对非信号日不会报错，只会把该提醒的事列出来。

## 提醒与前瞻观察

### `run-due`：到期检查与提醒

```bash
ivw run-due --account demo --as-of 2026-10-30 --source fixture
```

`run-due` 可由外部调度器调用，默认按作用域、日期和事件去重，`PLAN_DUE` 额外按计划版本去重。它不会自动下单，也不会在信号日覆盖已发布的信号或计划：输入一致时复用，输入变化导致计划不一致时返回 `PLAN_STALE` 并给出 `ivw plan --account <id> --as-of <信号日> --force` 重建命令（`plan --force` 也会强制重算信号）；`--force` 只重新发出提醒事件。策略算法版本是信号身份的一部分，修改目标权重算法并更新版本后旧信号会自动失效重建。未传 `--source` 时两层各用自己的数据源：策略层用策略配置的 `data_source`（决定公共信号），个人层用账户的 `data_source`（用于估值和偏离提醒，账户不写时沿用策略配置）；传了 `--source` 会同时覆盖两层。自带的 `guard-4`、`guard-cash-4` 已声明 `data_source: snapshot`，离线试跑加 `--source fixture`。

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

### `notify`：把个人调仓差额推到手机

```bash
ivw notify --account demo --as-of 2026-10-30 --dry-run   # 预览，不联网
ivw notify --account demo --test                          # 测试渠道
ivw notify --all --as-of 2026-10-30                       # 正式检查并投递
```

示例里的 `demo` 需先在 `accounts/demo/account.yaml` 加上 `notify` 配置；真实账户换成自己的 id。

先在 `accounts/<id>/account.yaml` 绑定本人私有渠道，只写环境变量名，不写密钥：

```yaml
notify:
  channel: serverchan
  key_env: IVW_SERVERCHAN_KEY
# 或飞书（Webhook / App 模式二选一，均发送卡片模板消息）：
# notify:
#   channel: feishu
#   webhook_env: IVW_FEISHU_WEBHOOK
#   secret_env: IVW_FEISHU_SECRET   # 可选，开启签名校验时填写
# notify:
#   channel: feishu
#   app_id_env: IVW_FEISHU_APP_ID
#   app_secret_env: IVW_FEISHU_APP_SECRET
#   receive_id_env: IVW_FEISHU_RECEIVE_ID
#   receive_id_type: chat_id
```

`notify` 内部先跑 `run-due` 生成本地计划，再只推信号日 `PLAN_DUE` 且确有交易差额的一条私人消息；无交易、合成行情、数据缺失或过期、计划失效、已确认都不发。`run-due` 的 `state/run_due.json` 只表示本地事件已生成，投递回执另记在 `accounts/<id>/state/notify.json`：渠道业务确认成功才算 `sent`，失败可重试，同一账户、执行日和 `plan_hash` 不重复发送。飞书发送卡片 JSON 2.0 模板消息（标题、副标题、买卖动作彩色富文本、灰色页脚），卡片被业务拒绝时自动降级为文本。调度仍由外部定时任务负责，完整配置、Server酱/飞书差异和状态码见[推送通知](docs/NOTIFY.md)。

### `observe`：从今天开始积累新的前瞻记录

前瞻观察使用独立模拟资金，不读个人持仓，记录写入 `out/forward/<预设>/<日期>/`。**首次必须在月末最后一个交易日、上海时间 15:00 后，等行情完整再运行；以后每个信号日都要运行。** 命令不接受补填历史日期。

```bash
ivw observe --preset guard-4
ivw observe --preset guard-cash-4
ivw observe --preset guard-nasdaq-4
ivw observe --all-candidates     # 一次记录/回放全部 11 个观察候选
```

1. 运行前先按本 README 更新真实行情并生成完整快照（不允许缺交易日）；
2. 每次在 `out/forward/<预设>/<日期>/` 保存 `inputs/` 与 `record.json`，记录采集时间、快照校验、配置指纹和目标权重；当晚没有次日成交结果；
3. 下一次运行须先更新快照，程序用各次归档中新增的行情段和当时冻结的权重，按次日开盘重算份额并回放，输出累计权益、成交、评分和归因；
4. 同日相同数据重复调用返回原记录；变更历史输入、改变配置、漏掉月末或两次记录之间行情断档都会停止，不补算错过的信号；保留整个 `out/forward/` 目录并自行备份；
5. 尚不足 756 期不打表现总分。`regime-4` 依赖模拟净值，仅支持回测，不能用于 `signal` / `plan` / `observe`。每次成功记录会更新 `docs/forward-manifest.json` 的摘要（记录哈希/快照哈希/目标权重，不含行情本体），请把它和前瞻记录一起提交，供 CI 校验计数与哈希。

支持前瞻观察的预设：`guard-4`、`guard-nasdaq-4`、`guard-cash-4`、`classic-4`、`defensive-5`、`fusion-4`、`shrink-4`、`tail-4`、`adaptive-4`、`balanced-5`、`guard-soe-4`。细节见[候选预设](docs/CANDIDATES.md#从今天开始积累新的观察记录)。

### `ops`：一个命令跑完信号日流程

```bash
ivw ops --as-of 2026-11-30                 # 同步并校验行情 → 生成快照 → run-due + notify
ivw ops --as-of 2026-11-30 --dry-run        # 同上，但只预览通知不投递
ivw ops --as-of 2026-11-30 --skip-notify    # 只更新数据与快照
ivw ops --as-of 2026-11-30 --observe        # 月末信号日额外记录全部候选前瞻观察
```

`ops` 默认对 `accounts/` 下全部账户取资产池与持仓标的的并集，只同步一次并生成一份覆盖所有账户的共享快照，再调用与 `notify` 相同的安全门和投递逻辑；数据校验出现 `ERROR` 会在生成快照前停止。`--skip-data` 可跳过行情步骤（只运行提醒），`--account <id>` 可只处理单个账户。

### `ops`：一个命令跑完信号日流程

```bash
ivw ops --as-of 2026-11-30                 # 同步并校验行情 → 生成快照 → run-due + notify
ivw ops --as-of 2026-11-30 --dry-run        # 同上，但只预览通知不投递
ivw ops --as-of 2026-11-30 --skip-notify    # 只更新数据与快照
ivw ops --as-of 2026-11-30 --observe        # 月末信号日额外记录全部候选前瞻观察
```

`ops` 默认对 `accounts/` 下全部账户取资产池与持仓标的的并集，只同步一次并生成一份覆盖所有账户的共享快照，再调用与 `notify` 相同的安全门和投递逻辑；数据校验出现 `ERROR` 会在生成快照前停止。`--skip-data` 可跳过行情步骤（只运行提醒），`--account <id>` 可只处理单个账户。

## 更新真实行情与公司行动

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

账户里能改的是个人执行参数（`execution`、`fees`、`alerts`、`preferences`、`strategy.min_cash_ratio`、`strategy.execution_buffer`）、估值用的 `data_source`，以及显式覆盖 `strategy.target_cash_weight`（会派生独立信号变体）；标的、权重算法和调度仍属于策略配置。

## 回测配置怎么选

| 文件 | 数据源 | 用途 |
|---|---|---|
| `config/backtest.yaml` | snapshot | 默认真实回测，`ivw backtest` 不带参数时用它 |
| `config/backtest.example.yaml` | fixture | 离线验证，不需要任何真实数据 |
| `config/backtest.snapshot.example.yaml` | snapshot | 短区间真实回测示例 |
| `config/backtest.c0-270.yaml` | snapshot | 经典逆波动对照，输出到 `out/backtest-c0-270` |
| `config/backtest.c0-270.close.yaml` | snapshot | 研究对照：信号日收盘执行，不能当作可执行收益 |

也可以直接按预设回测：`ivw backtest --preset <名字>`，例如 `ivw backtest --preset guard-4`、`ivw backtest --preset guard-soe-4`；`regime-4` 只支持回测。

## 自定义资产池与策略

1. 在 `config/assets.yaml` 登记 ETF；
2. 复制 `config/presets/classic-4.yaml` 写一个新的策略配置：标的、权重算法、调度，以及信号用的 `data_source`；
3. 在 `accounts/<id>/account.yaml` 用 `preset` 绑定它，并用 `ivw init --account <id> --capital <金额> --date <信号日>` 生成初始持仓快照；
4. 复制 `config/backtest.yaml` 修改 `preset`、日期和数据源；直接配置逆波动资产池时删除 `preset`；
5. 运行 `ivw doctor`、`ivw backtest`、`ivw signal --preset <名字>` 和 `ivw plan`。

可用的 `strategy.type`：

| 类型 | 含义 |
|---|---|
| `inverse_vol` | 经典逆波动 + 单资产上限 |
| `target_vol` | 逆波动起步，用 60 日协方差和目标波动选择债券档位（可限速） |
| `bond_fusion` | 融合债仓 + 60 日相对反向 + 非债逆波动 1.5 次方 |
| `shrink_cap` | `bond_fusion` + 90 日相关性收缩 25% + 高波动防守 |
| `multi_cap` | `bond_fusion` + 60/90/120 日平均相关性调整 + 高波动防守 |
| `nasdaq_guard` | `multi_cap` + 纳指波动门 |
| `tail_guard` | `multi_cap` + 共跌时额外下行联动调整 |
| `nav_regime` | 市场/账户状态 + 目标债仓，依赖模拟净值，仅回测 |

调度支持月度/季度/年度、`first/mid/last` 锚点和 `next_open/close` 执行，但 `every` 目前只能是 `1`；所有债仓策略（含 12 个内置预设中的 11 个）强制月末最后一个交易日信号、次日开盘执行，因为限速回放按月末定义。未实现选项会在配置加载时直接拒绝。绑定同一个策略配置的多个账户默认共享同一份目标比例，各自持仓和个人参数决定各自订单；账户可以显式覆盖 `strategy.target_cash_weight` 派生独立信号变体，其余策略公共参数仍只能在预设里修改。

详见：

- [配置参考](docs/CONFIGURATION.md)
- [数据与公司行动](docs/DATA.md)
- [回测口径](docs/BACKTEST.md)
- [架构说明](docs/ARCHITECTURE.md)

## 发布方式

这个项目**不发布 PyPI 包，也不提供二进制安装包**。成品就是源码仓库本身：拉代码 → 安装 → 自行获取行情 → 运行 CLI。CI 只做测试、代码检查和构建验证，不上传任何制品。

仓库推送后可直接使用：

```bash
python -m pip install "git+https://github.com/HalZheng/ivw-portfolio.git"
ivw --help
```

## 开发与测试

```bash
python -m pytest -q --cov=ivw --cov-report=term
python -m ruff check src tests
python research/validation/smoke.py
python -m build
```

测试不依赖真实网络。当前覆盖策略权重、信号层、共享执行规则与未达标原因、持仓快照、计划、回测不变量、行情解析、公司行动检测、数据指纹、提醒和 CLI 端到端流程。CI 还会跑外部检验的离线冒烟，并校验 README 预设表与 [`docs/preset-results.json`](docs/preset-results.json) 一致。完整外部检验需自行安装 `pip install -e ".[research]"`，首次运行需联网，见[研究脚本说明](research/validation/README.md)。

## 设计边界

- 不自动交易，不接券商 API；
- 不保存券商账号、密码或对账单；
- 真实账户配置、持仓、历史、报价和计划默认被 `.gitignore` 排除；[备份和恢复方法](docs/HOLDINGS.md#备份账户和演练恢复)；
- 缺失数据默认停止生成计划；估值报告可显示带日期和警告的已有报价；
- `execute: close` 仅用于研究对照，不能当作可执行收益；
- 基准在有公司行动时与策略同用总收益口径（含分红与拆分），区间内没有基准公司行动时标为 `raw_close_price`；`summary.json` 另存原始收盘价格收益对照；
- 现金收益按固定年率估算，不考虑盘中交易、申赎、税费和冲击成本模型；
- 外部检验和前瞻观察用于约束研究结论，历史回测与研究分数都不是可投资业绩，不保证未来收益；
- 同一批历史被多轮研究反复使用，任何预设或候选的样本内高分都应视为待前瞻验证的假设。

## 许可与数据声明

代码采用 [MIT License](LICENSE)。仓库不分发真实行情或公司行动数据；你自己获取的数据须遵守提供方条款，详见 [数据声明](DATA-NOTICE.md)。

> 本项目仅用于量化研究和技术学习，不构成投资建议。历史回测不预示未来收益。
