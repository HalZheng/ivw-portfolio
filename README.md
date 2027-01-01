# ivw — 场内 ETF 多资产配置、回测与调仓计划

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)
![Monthly Rebalance](https://img.shields.io/badge/rebalance-monthly-f59e0b?style=flat-square)
![No Broker API](https://img.shields.io/badge/broker-none-6b7280?style=flat-square)

> **IVW PORTFOLIO · 多资产配置**
> `DIVERSIFICATION · DISCIPLINE · LONG-TERM`

用境内上市 ETF 做多资产配置：把**策略研究 → 公共信号 → 个人订单 → 前瞻验证**串成一条可复现的链路。不接券商、不自动下单、不预测市场。

> [!IMPORTANT]
> **🗓️ 投资纪律：每个月末调仓一次** — 月底计算 · 次日收盘执行 · 平时持有。
> 平时不需要盯盘，也不依赖主观判断。

## 📌 30 秒看懂 IVW

**理念**：分散到债券、红利股票、黄金和海外市场，靠定期再平衡控制集中度，争取长期风险收益比，而不是押注单一市场。

### 💰 资金如何分配？

历史快照权重（2026-12-21，旧默认 `guard-4-515450`；**非固定比例**，新默认 `guard-4-515450-erp` 在此基础上叠加 ERP 倾斜）：

| 资产 | 收益来源 | 权重 |
|---|---|---:|
| 🏛️ 地方政府债券 | 债券利息及价格变化 | **34.1%** |
| 💎 红利低波股票 | 股息收入与股票增值 | **36.2%** |
| 🥇 黄金 | 参与黄金价格变化 | **10.6%** |
| 🌐 纳斯达克 | 参与美国科技股市场 | **7.9%** |
| 💵 现金 | 流动性与防守空间 | **11.1%** |

### 🔧 它是如何赚钱和控制风险的？

**再平衡为什么有用**：假设 100 万元按 50/50 配股票和债券，股票上涨后变成 75 万 / 50 万（60/40）；卖出 12.5 万股票补进债券，回到 50/50。这样在涨跌交替中有机会兑现部分涨幅、避免仓位越集中，但股票继续上涨时也会少赚。50/50 仅用于解释原理，不是 IVW 实际配置；再平衡不保证盈利。

### 📊 历史表现如何？

| 📈 年化收益率 | ⚖️ 夏普比率 | 🛡️ 最大回撤 | 📊 年化波动率 |
|---:|---:|---:|---:|
| **13.50%** | **2.00** | **-4.73%** | **6.45%** |

回测区间 2021.01.04—2026.11.30，默认 `guard-4-515450-erp`，按下一交易日收盘价执行，模拟本金 100 万元，含模拟交易费用，现金年化 1.5%、夏普无风险利率 0%。

> [!WARNING]
> ⚠️ **需要了解的风险**：历史回测不代表未来收益，最大回撤不是未来亏损上限。默认策略的已知代价是最大回撤略深、2022 年单独负贡献，参数来自历史网格选优；调仓订单需人工执行。本项目仅用于量化研究与技术学习，不构成投资建议。

---

## 内置预设与怎么选 📊

项目从逆波动加权（IVW）起步，扩展到目标波动、相关性调整、高波动防守、尾部共跌、纳指波动门、央企红利与账户净值状态，共 **15 个内置预设**。

近期样本 2021-01-04 至 2026-11-30。默认 `guard-4-515450-erp` 在 `guard-4-515450` 的规则上叠加股债性价比（中证红利股息率 − 10 年国债收益率）慢速分位倾斜，只调红利 515450 与债 511270（黄金、纳指不动）；红利腿用 515450（标普A股大盘红利低波50）；研究候选 `guard-4-515450-erp-all` 则把倾斜扩到全部风险资产 vs 债（2026-12-29 外部检验未通过，仅作候选）。其余预设（含 `guard-4-515450` 基础版、`guard-4` 基准与 `guard-cash-4` 研究候选）的红利腿用 512890 或 515450 见各行。四资产为 511270、红利、518880、513100，五资产另加 159985（豆粕 ETF）。统一口径：100 万元、10% 目标现金、单边万五最低 5 元、100 份整手、现金年化 1.5%。**2027-01-01 起所有内置预设改为下一交易日收盘价执行（`schedule.execute: next_close`：月末收盘算目标、次一交易日收盘成交）**；下表默认、研究候选与基础版三行按新口径在 1603 日快照（2020-05-22..2026-12-31）重算，其余 12 行沿用 2026-12-29 及以前按旧次日开盘口径与旧研究快照的成绩、未按新口径重算，跨行不可直接横比。

| 预设 | 规则要点 | 近期年化 | 最大回撤 | v4 |
|---|---|---:|---:|---:|
| `guard-4-515450-erp`（默认） | `guard-4-515450` + 股债性价比分位倾斜，仅红利 515450 vs 债 511270（W1250/平滑4/λ0.30） | 13.50% | -4.73% | 81.84 |
| `guard-4-515450-erp-all`（研究候选） | 同上，但 ERP 倾斜扩到红利/黄金/纳指全部风险资产；跨市场外部检验未通过 | 14.20% | -4.94% | 83.39 |
| `guard-4-515450` | `guard-4` 规则，红利腿 515450（标普红利低波50，单行业 ≤30%） | 13.04% | -4.28% | 81.06 |
| `guard-4`（512890 基准） | 多窗口相关性调整 + 高波动防守 | 12.94% | -4.41% | 81.22 |
| `guard-cash-4`（研究候选，515450） | 高波动防守触发时现金 55%、债 45%、风险仓清零 | 13.83% | -4.25% | **84.41** |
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

\* `guard-soe-4` 受 561580 上市时间限制只有 725 个日收益（2023-12 起），不足 756 期没有总分；同窗口 `guard-4` 年化 16.71%。`guard-cash-4` 同规则若用 512890 为 13.25% / -4.39% / v4 82.43（2021 起），2020-09 起 515450 为 v4 79.82、512890 为 76.88。v4 分数越高越好，不同版本分数不能直接相减。旧名 `c0-270` → `classic-4`、`diversified-5` → `defensive-5` 继续可用。2027-01-01 起默认、全风险候选与基础版三行按下一交易日收盘口径与 1603 日快照重算，其余预设沿用此前研究快照与旧次日开盘口径，跨行不可直接横比；同口径对比见[默认预设规则与依据](docs/DEFAULT-PRESET.md)。

**为什么默认 `guard-4-515450-erp`（2026-12-29 起，沿用 2026-12-27 仅红利 vs 债规则）**

- 规则：中证红利股息率（全收益−价格代理，`data/macro/cn_erp_inputs.csv`）减前一日 10 年国债收益率，取最近 1250 个交易日滚动分位 `q=2×分位−1`，对最近 4 个月末信号取均值平滑；**只把红利 515450 乘 `exp(+0.30q)`、债券 511270 乘 `exp(−0.30q)`，黄金 518880 与纳指 513100 不施加 ERP 乘数**（仅随整体归一化同比例微调），再归一化回原投入 90% 并保持单只 ≤45%、现金 10%。其余信号与 `guard-4` 相同。算法版本升至 `3`，旧信号缓存自动失效重算。
- 为什么不是扩大版：2026-12-28 曾把 ERP 倾斜从「仅红利 vs 债」扩到「全部风险资产 vs 债」（现在保留为研究候选 `guard-4-515450-erp-all`）；2026-12-29 重算三处跨市场外部检验，扩大版相对 `guard-4` 的 v4 差为 +0.02 / −0.30 / −1.04（美股 TLT 池、美股 IEF 池、A 股 2005–2014 代理），三项都弱于旧版 ERP 的 +0.43 / +0.65 / +1.93，且美股池 2022–2025 连续四年为负。加上「红利股息率价差」本来只衡量红利对债券的性价比、外推到黄金与纳指缺少机制支持，2026-12-29 按用户决定退回仅红利 vs 债口径。
- 按 1603 日快照、下一交易日收盘口径同口径对比 `guard-4-515450`（2021-01-04..2026-11-30）：年化 13.04%→13.50%、v4 81.06→81.84、最大回撤 −4.28%→−4.73%；压力（10 万+10bp）v4 79.65→80.14、小资金（5 万）v4 79.62→79.74。6 年中 5 年正贡献，唯一负年 2022 −0.32pp，完整 6 年简单平均 **+0.45pp/年**。代价是回撤加深 0.45pp、夏普 2.09→2.00、换手升 4.1pp。早期代理（2015–2020，511010/510880/518880/513100，旧次日开盘口径未重算）：基础版 v4 66.25 / 年化 9.89% → 默认 v4 66.63 / 年化 10.31%，回撤 −6.16%→−6.90%；三项外部检验同样是旧口径记录。仍是样本内结果，外部检验为方向性参考（代理资产不同、515450 本身不在覆盖内）。
- **通俗版**：ERP 不预测大盘涨跌，只比较红利股和债券谁更便宜。中证红利股息率 − 10 年国债收益率可以看作“买红利拿到的现金回报比买国债高多少”；差值处于过去约 5 年高位时，说明红利相对债券便宜，就把红利乘 `exp(+0.30q)`、债券乘 `exp(−0.30q)`，反之退回来；黄金和纳指不参与这个倾斜。慢窗口和 4 个月平滑避开单月噪声，相当于长期“便宜多拿一点、贵了退一点”的再平衡。
- 规则细节、与基础版的完整成绩对比表、跨市场外部检验与扩大版候选记录见[默认预设规则与依据](docs/DEFAULT-PRESET.md)与 [`default-preset.json`](docs/default-preset.json)；研究推导见[股债性价比研究](docs/MACRO.md)第 11 节。

**为什么此前默认 `guard-4-515450`（2026-12-23 起，现为无 ERP 叠加的基础版）**

- 默认是**地板**：`guard-4` 规则（四资产、单层高波动防守，不额外做现金清仓）加红利腿 515450。选 515450 的依据是**指数编制规则**，不是回测分数：它跟踪标普中国A股大盘红利低波50，单一 GICS 行业权重 ≤ 30%、单只 ≤ 5%、每年 1 月和 7 月调样，银行权重约 29–31%；512890 跟踪的中证红利低波动不设行业权重上限，银行权重约 50% 以上。要的是多行业分摊现金流，不把一半红利仓押在银行一个行业上。判定见[默认预设规则与依据](docs/DEFAULT-PRESET.md)与 [`default-preset.json`](docs/default-preset.json)。
- **这条腿没有样本外证据，不当成已验证**：515450 只有 2020 年以来历史，三项外部检验覆盖不到它；代价是银行领涨的年份会落后 512890（如 2022 年）。选它是先验决定，以后只在指数编制规则变化时重审，不因为某段回测分数高低来回换。
- 规则里**没有例外**。2026-12-21 曾按 v4 把默认改成 `guard-cash-4 + 515450` 并走「显式例外」；被撤回的是**现金清仓开关**：三项外部检验全部差于 `guard-4`（美股 TLT 池 41.52 对 43.09、IEF 池 41.18 对 44.32，2005–2014 A 股代理 42.82 对 45.19，早期 CSCV PBO 0.557），增量自举置信区间跨 0，现金防守的增益只来自 2022 一年（2023–2026 与 `guard-4 + 515450` 完全相同）。`guard-cash-4` 保留为研究候选。2026-12-28 把 ERP 倾斜扩到全部风险资产的尝试同样因三项外部检验未通过，于 2026-12-29 撤回，扩大版降为研究候选 `guard-4-515450-erp-all`。
- 前瞻观察只判**实现保真**与**回撤边界**：相对地板的收益差（0.9pp/年 量级）在 756 个交易日里测不出来（配对差波动压到 2–3pp 也需 20–44 年）。
- 样本内对照（新口径三行为下一交易日收盘，其余为旧次日开盘口径）：`guard-4-515450` 81.06（13.04% / -4.28%），`guard-4 + 512890` 81.22（12.94% / -4.41%），`guard-cash-4 + 515450` 84.41 最高但含被否掉的现金开关；扩大版候选 `guard-4-515450-erp-all` 83.39（14.20% / -4.94%，新口径）但外部检验未通过。`defensive-5` 回撤最低（-3.82%），代价是年化少约 1.5 个百分点；`classic-4` 年换手仅 77%，适合小资金或高成本账户。

- **圈内定位**：逆波动 + 相关性调整 + 目标波动债仓 + 高波动防守，属于风险基准配置与波动率管理的成熟分支（Maillard, Roncalli & Teïletche 2010；Moreira & Muir 2017, *JF*）。该分支的共识是**风险结构改善有实证支持、稳定超额收益未被证明**：Cederburg 等 (2020, *JFE*) 对 103 个策略做实时检验，未复现 Moreira & Muir 的收益增益；近年复现也多把效果归于回撤控制而非 alpha。本项目据此把「回撤边界 + 执行保真」设为验收目标，并用外部检验与前瞻观察约束资产池与历史区间的后视镜质疑。

**从哪套策略开始**：`ivw backtest` 和演示账户默认 `guard-4-515450-erp`；想要 512890 红利腿用 `--preset guard-4`；`guard-4-515450-erp-all`（全风险资产倾斜，外部检验未通过）、`guard-cash-4`、`guard-nasdaq-4`、`guard-soe-4` 建议先只做前瞻观察。新规则先用 `ivw observe` 独立记录，详见[候选预设](docs/CANDIDATES.md)。

默认四只 ETF：

| 代码 | 场内简称 | 类型 |
|---|---|---|
| 511270 | 10年地方债ETF海富通 | 债券 ETF |
| 515450 | 标普A股大盘红利低波50ETF南方 | 股票 ETF |
| 518880 | 黄金ETF华安 | 商品 ETF |
| 513100 | 纳指ETF国泰 | QDII ETF |

`guard-4-515450-erp` 关键参数：在 `guard-4` 之上叠加 ERP 倾斜——`erp_window: 1250`、`erp_smooth: 4`、`erp_lambda: 0.30`、`erp_scope: dividend`（仅红利 vs 债；研究候选 `guard-4-515450-erp-all` 用 `erp_scope: all_risky`）；宏观输入 `data/macro/cn_erp_inputs.csv`（中证红利股息率代理 − 前日 10 年国债收益率，`scripts/update_macro_erp.py` 刷新）。基础规则同 `guard-4`——60 日回看；债仓融合 EWMA40 与 6% 目标波动、每月最多移动 10 个百分点；非债按波动率与 60 日相对强弱分配，再用 60/90/120 日平均相关性避免重复押注；单资产上限 50%；60/120 日波动比均值 > 1.2 时切至债 45% / 现金 10% / 风险仓 45%，市场反弹后解除额外防守；红利腿为 515450（编制规则理由见上）。执行参数：100 份整手、单边 5 bps 最低 5 元、目标现金 10%、交易现金底线 10%、执行缓冲为权益的 0.2%。完整定义见 [`config/presets/guard-4-515450-erp.yaml`](config/presets/guard-4-515450-erp.yaml)；基础版见 [`guard-4-515450.yaml`](config/presets/guard-4-515450.yaml)。

## 🔗 两步走：先策略，后个人

同一份策略配置对所有人给出**同一个目标比例**；账户绑定策略后，再结合各自持仓生成自己的订单。

**第一步：策略配置 → 公共目标比例**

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
  execute: next_close   # 下一交易日收盘执行（内置预设默认）
```

```bash
ivw signal --preset guard-4 --as-of 2026-10-30 --source fixture
```

输出 `out/signals/` 下的 `signal.json`、`targets.csv`、`signal.md`，含各标的目标比例、信号日收盘价、年化波动率与 `strategy_hash` / `data_hash` / `signal_hash`，不涉及任何人的持仓。

**第二步：账户绑定策略 → 个人调仓计划**

```yaml
# accounts/demo/account.yaml
id: demo
label: 演示账户
role: primary
preset: guard-4         # 绑定哪个策略配置
# data_source: snapshot # 可省略；只用于个人层估值
```

```bash
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

工具拿同一目标比例，加上账户最新现金和份额，算出先卖后买、整手、留够现金底线的订单。整手计划输出目标比例、当前现金与份额、参考价/限价/预计金额与费用、计划后现金、未调到位原因，并写出 `plan.json`、`planned.csv`、`plan.md`。若账户含混合产品、在途或待核对分红，则输出 `mode=mixed`：场内标的照常给出整手订单，场外或金额估算产品给出金额指引，两者共用同一预算、费用、最小交易额和现金底线；在途方向冻结。

**职责边界**：标的、权重算法、调度、信号用的行情源都只属于策略配置；账户只写身份、个人执行参数（`execution`、`fees`、`alerts`、`preferences`、`strategy.min_cash_ratio`、`strategy.execution_buffer`）、估值用的 `data_source`，以及可选的 `strategy.target_cash_weight`。`min_cash_ratio` 是执行层调整池底线，独立于目标现金。账户里写策略专有字段会在加载时被拒绝；覆盖 `target_cash_weight` 会派生新的 `strategy_hash` 和独立信号（如场内 0%、场外 10%），不再共享预设的公共信号；设为 0 时信号只输出资产权重（合计 100%），防守触发时仍可主动持现。快照里的现金是策略账户内可立即下单的调整池，不是生活费、货基或其他理财账本，详见[个人投资者指南](docs/INVESTOR.md#现金策略仓的调整池)。这样策略结论与持仓解耦，个人参数改动只影响自己的计划；换绑策略后不在新资产池的旧持仓会按目标 0 在下一份计划里卖出，见[持仓说明](docs/HOLDINGS.md)。

**两层数据源**：策略层的 `data_source` 决定公共信号，账户层的 `data_source` 只用于 `gap`、`report`、偏离提醒的估值和 `--value` 录入（账户不写时沿用策略配置）。`--source` 会同时覆盖两层；自带 `guard-4`、`guard-cash-4` 声明了 `data_source: snapshot`，离线试跑加 `--source fixture`。

## 🚀 安装与快速开始

### 💻 安装

需要 Python 3.12+（`python --version` 确认）。在仓库根目录执行：

```bash
python -m venv .venv
# Windows PowerShell:  .\.venv\Scripts\Activate.ps1   （被禁时改用 activate.bat 或直接用 ivw.exe）
# Windows CMD:         .\.venv\Scripts\activate.bat
# Linux / macOS:       source .venv/bin/activate
python -m pip install -e .           # 仅使用
python -m pip install -e ".[dev]"    # 需要跑测试和检查
```

不激活虚拟环境也可直接调用 `.venv\Scripts\ivw.exe`（Linux/macOS 为 `.venv/bin/ivw`）；`ivw --help` 查看全部命令。`ivw` 应在仓库根目录运行，或用全局 `--root` 指定仓库路径。

### ▶️ 三步跑通

```bash
# 1. 体检：逐项检查配置、资产登记、持仓、数据源、推送环境变量、池内分红记录与逾期未确认计划
ivw doctor --account demo --source fixture

# 2. 离线验证安装（合成数据，不代表真实行情；报告顶部会标 SYNTHETIC_DATA）
ivw backtest --config config/backtest.example.yaml
ivw plan --account demo --as-of 2026-10-30 --source fixture

# 3. 获取真实行情并生成快照，再跑默认回测
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27
ivw data check --account demo --as-of 2026-11-27
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
ivw backtest
```

`data sync` 自动创建 `data/` 和 `data/market.db`。默认行情主源为腾讯日 K，东财用于可选交叉校验（不可用时降级为 warning，`--strict` 才失败）。`data/`、`out/` 和账户运行产物都被 `.gitignore` 排除。

回测结果写入 `out/backtest/`（文件名取决于配置的数据源）：`summary.json`（指标、期末状态、配置指纹与 v4 评分卡）、`equity.csv`、`weights.csv`、`trades.csv`、`attribution.csv`、`report.md`。回测含预热期、整手取整、费用、现金底线和公司行动，结果取决于你获取的数据。

**日常更新真实行情**：每个信号日前先同步到最新交易日，校验并重新生成快照，再跑 `run-due` / `ops`。一条命令即可完成「分红核对/合并 + 同步 + 校验 + 快照」（`<最近已收盘交易日>`：15:00 前取上一交易日、收盘后取当天）：

```bash
ivw preflight --preset guard-4-515450-erp --as-of <最近已收盘交易日> --repair --allow-missing
# 等价分步：
ivw data sync --account demo --start 2020-01-01 --end <最新交易日>
ivw data check --account demo --as-of <最新交易日>
ivw data snapshot --account demo --as-of <最新交易日> --sessions 1600 --allow-missing
```

所有「今天/收盘」判断统一按 `Asia/Shanghai`；`runtime.timezone` 只接受 `Asia/Shanghai`。交易日 15:00 前对真实数据源执行 `data sync` / `data snapshot` / `ops` / 生成信号计划会返回 `NOT_CLOSED`（退出码 1），避免盘中半截日 K 入库或算进信号。

### 🕒 定时运行、前置门禁与部署模式

所有定时场景共用同一条确定性流水线（前置门禁 → 修复 → 计算 → 按出口交付）：

- **`ivw preflight [--mode signal|morning|daily] [--repair] [--code-policy off|check|auto]`**：只检查/可选修复。门禁项：`code`（`git fetch` 比对 origin，`auto` 在干净工作区自动 `--ff-only` 快进，`pyproject.toml` 变化自动重装；策略哈希变化只提示不覆盖已出计划；本地领先报 `CODE_AHEAD`；若自动更新涉及 `src/` 或 `pyproject.toml`，本次返回 `CODE_UPDATED_RESTART_REQUIRED` 要求用新进程重跑，`scripts/live_run.py` 与定时 Prompt 已内置自动重跑一次）、`session_close`（盘中 `NOT_CLOSED`；`morning` 模式自动用上一交易日）、`seed`（联网 F10 比对 `seed.csv`：抓取失败≠无新分红，干净分红自动合并，`review`/冲突阻断，写 `seed.meta.json` 记录核对时间；`freshness.seed_checked_at` 仅本次通过时出现，失败时保留 `seed_last_ok_at`）、`market_data`（`data check` + 快照日期/会话数/`ACTION_MISSING`）、`otc_quotes`（持仓与 `preferences` 场外代码刷新，普通 OTC 允许滞后 2 日、场内映射 0 日；刷新接口失败但旧净值仍新鲜时 WARN `QUOTES_REFRESH_FAILED` 且不记 `quotes_synced`，超滞后 ERROR 阻断）。返回 `status`（`ok`/`warnings`/`blocked`/`not_session`）、`checks[]`、`freshness{}`；`blocked` 退出码 1。
- **`ivw ops`**：统一调度入口，内置上述 preflight（含自动修复）→ `sync/check/snapshot` → 信号日生成计划 → 交付。新增 `--deliver chat|push|none`（`chat` 返回渲染好的 `title`/`message` 且用 `run_due` 事件键去重不刷屏；`push` 走 `notify` 渠道与回执账本；`none` 仅落盘数据）、`--code-policy off|check|auto`、`--force`（chat 重发）。多账户时自动跳过 `demo`（所有交付模式一致）。
- **三种触发方式**：① Windows 任务计划 / cron 直接跑 `scripts/live_run.py --role daily|morning --deliver push|chat|none`（stdout/JSON/日志落盘 `out/logs/`，门禁失败即停）；② Agent 定时任务（WorkBuddy / 豆包工作云电脑等）：按 git 跟踪的 [`skills/ivw-live-runner/SKILL.md`](skills/ivw-live-runner/SKILL.md) 薄胶水角色规范或 `docs/GO-LIVE-GUIDE.md` 第 12 节可复制 Prompt 运行，配了 Key 用 `--deliver push`、无 Key 用 `--deliver chat` 由 Agent 在对话里直接回复；③ 手动对话用交互式 skill/CLI。
- 详细部署步骤、换电脑迁移与定时任务配置见 [`docs/GO-LIVE-GUIDE.md`](docs/GO-LIVE-GUIDE.md) 第 9、11.1、12 节。

### 🧾 公司行动：检测 → 核对 → 导入

首次可复制模板，再填入核对过的真实事件：

```bash
# Linux / macOS
mkdir -p data/actions && cp examples/actions/seed.example.csv data/actions/seed.csv
# Windows PowerShell
New-Item -ItemType Directory -Force data\actions | Out-Null; Copy-Item examples\actions\seed.example.csv data\actions\seed.csv

ivw data actions detect --account demo --start 2020-07-03 --end 2026-11-27  # 候选写入 data/actions/<年份>.csv
# 人工核对基金公告后，只把确认的事件写进 data/actions/seed.csv
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27             # 导入 seed.csv 并刷新行情
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
```

检测只是候选生成器，**不要整份导入**：低价 ETF 的 qfq/raw 比值带四舍五入噪声，六年四只 ETF 实测 531 条候选，绝大多数不是真实分红，整份导入会让回测收益与波动率严重失真。`review` 行不能导入（`ACTION_REVIEW_REQUIRED`）；导入后必须重新生成快照。也可用 `ivw data actions import --account demo --file <csv>` 单独导入。公司行动模板可选：没有 `data/actions/seed.csv` 时同步照常完成，仅提示 `ACTIONS_SEED_MISSING`，回测忽略分红与拆分。注意整个 `data/actions/`（含你核对好的 `seed.csv`）都被 `.gitignore` 忽略：按 `DATA-NOTICE.md` 约定，公共仓库不分发第三方公司行动清单；换电脑时请把核对好的 `seed.csv` 作为私有文件拷贝过去，或在新机器上重新走核对流程。

**东财分红送配草稿**（半自动补录，需要联网，仅写草稿、不碰 seed/数据库/快照）：

```bash
ivw data actions dividends --account demo --start 2020-07-03 --end 2026-12-24
# 默认写 data/actions/dividends_draft.csv；可用 --out 指定路径，或用 --preset <名字> 代替 --account
```

抓取天天基金 F10 分红送配页，把「每 10 份派 X 元」换算为每份 `cash_per_share`，尽量带出 `record_date` / `pay_date`；非人民币、单位不明或折算比例待披露的公告写成 `review` 行。所有行的 `source` 都标为 `eastmoney_fhsp_draft_pending_review`，`ivw data actions import` 会直接拒绝（`ACTION_REVIEW_REQUIRED`）。输出摘要包含新增、与已有 seed/数据库重叠和数值冲突条数，以及抓取失败警告。完整闭环：

1. 生成草稿 → 2. 逐条核对基金公告（尤其 `pay_date`、拆分折算与币种）→ 3. 把确认的事件改写 `source` 为 `manual` 并合并进 `data/actions/seed.csv` → 4. `ivw data sync` → `ivw data snapshot` → `ivw plan --force` 重建计划。

**一键合并进 `seed.csv`（免手改 CSV，换机初始化与日常滚动更新首选）**：

```bash
ivw data actions seed --preset guard-4-515450-erp --dry-run   # 只输出合并预览（added/unchanged/冲突/review 跳过），不写文件
ivw data actions seed --preset guard-4-515450-erp             # 幂等合并写入本地 data/actions/seed.csv
```

它把抓到的干净 `cash_dividend`/`split` 行标 `source: manual` 合并进 `seed.csv`：已有值冲突时不覆盖原值并列入 `conflict_details`，`review` 行列入 `review_skipped` 不写盘，写入前先经 `read_action_seed` 校验。`seed.csv` 不进 git（遵守 `DATA-NOTICE.md`），所以新电脑拉代码后跑这条命令即可本地重建同一套分红，再跑 `data sync` + `data snapshot` 生效。`ivw preflight` / `ivw ops` 的 seed 门禁复用同一合并逻辑：默认自动合并干净分红，`review`/冲突或抓取失败会阻断并报告。

## ⌨️ 命令速查

| 场景 | 命令 |
|---|---|
| 体检 / 公共信号 / 个人计划 | `ivw doctor --account demo --source fixture` · `ivw signal --preset guard-4 --as-of <信号日>` · `ivw plan --account demo --as-of <信号日>` |
| 月中差额 / 估值 | `ivw gap --account demo [--cash-change 8000] [--buy-only]` · `ivw report --account demo [--source fixture]` |
| 持仓管理 | `ivw holdings show\|set\|update\|confirm --account demo ...` · `ivw fill --account demo --date <执行日> --fill ORDER=SHARES[@PRICE]` · `ivw init --account <id> --capital 500000 --date <日期>` |
| 现金流与实盘收益 | `ivw cashflow add\|list\|void\|opening --account demo ...` · `ivw performance --account demo [--as-of <日期>] [--json] [--open]` |
| 场外报价 / 到期提醒 / 推送 | `ivw quotes sync --account demo` · `ivw run-due --account demo --as-of <日期>` · `ivw notify --account demo --as-of <日期>` · `ivw morning --account demo --as-of <执行日>` |
| 信号日一体调度 | `ivw ops --as-of <信号日>` |
| 回测 / 前瞻观察 | `ivw backtest --preset guard-4` · `ivw observe --preset guard-4` 或 `ivw observe --all-candidates` |
| 行情与快照 | `ivw data sync\|check\|snapshot ...` · `ivw data actions detect\|dividends\|import ...` |

**信号日与 `--as-of`**：`signal`、`plan` 的 `--as-of` **必须正好是信号日**（每月最后一个上交所交易日，如 2026-10-30、2026-11-30）。传其他交易日返回 `NOT_SIGNAL_DATE` 并提示正确日期，非交易日 `NOT_SESSION`，数据未覆盖 `DATA_MISSING_SIGNAL`。不确定时用 `run-due`，它在非信号日不报错，只列出该提醒的事。

### 📦 月中资金进出与持仓快照

项目只要求调仓所需的最小状态，中间成交、平均成本、已实现盈亏和历史流水都可省略：

```json
{
  "as_of": "2026-11-02",
  "cash": 111234.24,
  "positions": { "511270": 3600, "512890": 151900, "518880": 14500, "513100": 49700 }
}
```

对应的写入命令（Linux/macOS 用 `\` 续行，PowerShell 写成一行或用反引号续行）：

```bash
ivw holdings set --account <id> --date 2026-11-02 --cash 111234.24 \
  --position 511270=3600 --position 512890=151900 \
  --position 518880=14500 --position 513100=49700
ivw holdings show --account demo
```

- `holdings set` 是**完整覆盖**，每次须提供最新现金和全部非零持仓（清仓用 `--empty`）；`holdings update` 只改给出的字段（如 `holdings update --cash 32000`），`history` / `restore` 查看或恢复备份。已生成计划的场内整手成交可直接用 `ivw fill` 按订单报成交量与成交价（可部分成交、可多次补录），一次生成新快照并同步现金与佣金；场外或金额指引仍用 `holdings confirm --status executed|partial|skipped` 确认，在途申赎可用 `--settle` 结清。
- 可混用直接份额、其他场内产品（`--exchange`）、场外基金份额（`--otc`）及仅金额估算（`--value`）；`quotes sync` 只更新产品价格，不改持仓。
- 快照日期**不能晚于信号日**，否则 `plan` 返回 `HOLDINGS_AFTER_SIGNAL`。持仓、信号、个人参数或估值变化后重跑 `plan` 返回 `PLAN_STALE`，确认后用 `--force` 覆盖；`run-due` 在执行日也会复核并暂停失效计划。`ivw plan --as-of <信号日> --source snapshot` 会复用信号目录里同预设、同日期的结论而不重算，更改 `--source` 时同样按 `--force` 处理。
- 月中预览：`ivw gap --account demo --as-of 2026-11-18 --cash-change 8000 --source fixture`（取款用 `-8000`）。到账或转出后建议 `ivw cashflow add --account <id> --date <到账日> --amount -8000 --also-cash` 同时记现金流并更新快照现金；**已写回余额后请用 `gap --buy-only`，不要再加一次金额**。`gap` 与 `plan` 共用同一套执行规则，按最近一期信号给出场内整手订单和场外金额指引；信号日用 `plan` 生成正式计划。详见[持仓快照说明](docs/HOLDINGS.md)与[报价何时算过期](docs/HOLDINGS.md#报价何时算过期)。

### 📈 实盘收益（TWRR / MWRR）与现金流台账

持仓快照不是账本。有工资入金、大额取款时，直接用期末权益算收益率会把出入金当成策略本事；`performance` 用 append-only 的现金流台账把两者拆开：

- **TWRR（单位净值）**：按持仓历史快照 + 当日行情重建逐日权益，入金按当日收盘净值折算份额、不改当日净值，可与基金净值、回测直接对比。
- **MWRR / XIRR（资金加权）**：按期初权益、每笔内外部现金流与期末权益求年化 IRR；累计收益金额 = 期末权益 − 累计净投入。
- **策略理论净值叠加**：复用本地保存的该账户策略月度 `signal.json` 权重，按账户预设的执行时点（内置预设为下一交易日收盘）、整手、现金底线和账户费率回放理论单位净值，与实盘单位净值叠画，并给出跟踪偏离、跟踪误差、理论费用和滑点成本（成交价相对信号日收盘）；没有本地信号文件时该区域明确显示不可用。
- 只记录资金跨越投资组合边界的实际转入/转出（银行 ↔ 证券/基金账户）；调仓、申赎、在途、分红、费用都不算外部现金流。期初权益始终由快照与行情重建。

```bash
ivw cashflow add --account demo --date 2026-12-10 --amount 10000 --also-cash \
  --note "工资" --request-id msg-001
ivw cashflow list --account demo                                # 查流水、状态与 ledger_hash
ivw cashflow void --account demo --id <流水id> --note "记错"     # 追加等额反向条目冲正，不删改历史
ivw cashflow void --account demo --id <流水id> --also-cash      # 冲正同时把金额从当前快照现金反向计回
ivw cashflow opening --account demo --date 2026-12-01           # 一次性建账；省略时自动取最早快照
ivw performance --account demo                                  # 文本摘要 + 生成 performance.html
ivw performance --account demo --as-of 2026-11-30 --json
ivw performance --account demo --open                           # 打开自包含 HTML（内嵌 ECharts，无 CDN）
```

台账写 `accounts/<id>/state/cashflows.json`，报告写 `accounts/<id>/reports/<日期>.md`（现金流报告另写 `performance.html`）。首页是累计收益金额，净值曲线上出入金只打点不改曲线，TWRR / MWRR 可切换，附年度成绩、流水与对账诊断。台账日期不晚于当前快照时 `cashflow add` 必须带 `--also-cash`（钱已在快照内则用 `--already-in-cash`）；流水日期须晚于上一份快照；`--if-hash <ledger_hash>` 可写前乐观锁，`request-id` 保证幂等，重试仍返回原条目。个人账户配置、台账、历史和报告默认被 `.gitignore` 排除，请与 `accounts/<id>` 整体备份。详细口径见[实盘收益设计](docs/LIVE-PERFORMANCE-DESIGN.md)。

## ⏰ 提醒、观察与信号日调度

### 🔔 `run-due`：到期检查与提醒

```bash
ivw run-due --account demo --as-of 2026-10-30 --source fixture
```

按作用域、日期和事件去重，不自动下单，也不覆盖已发布的信号或计划。输出分 `signals`（策略结论，与持仓无关）和 `accounts`（个人事项）两段：

- 策略事件：`SIGNAL_DUE`、`DATA_MISSING`。
- 账户事件：`PLAN_DUE`、`EXECUTION_DUE`、`PLAN_STALE`（执行日复核发现变化，暂停旧清单并给出 `--force` 重建命令）、`HOLDINGS_STALE`、`DRIFT_ALERT`、`HOLDINGS_MISSING` / `HOLDINGS_INVALID`、`DATA_MISSING` / `DATA_STALE`。
- 上一期计划未确认时，暂缓生成同策略、同信号源的新计划，策略结论照常产出。策略算法版本是信号身份的一部分，改算法并更新版本后旧信号自动失效重建。

### 📲 `notify`：把个人调仓差额推到手机

```bash
ivw notify --account demo --as-of 2026-10-30 --dry-run   # 预览，不联网
ivw notify --account demo --test                          # 测试渠道
ivw notify --all --as-of 2026-10-30                       # 正式检查并投递
```

在 `accounts/<id>/account.yaml` 绑定私有渠道，只写环境变量名、不写密钥：

```yaml
notify:
  channel: serverchan
  key_env: IVW_SERVERCHAN_KEY
# 飞书 Webhook：channel: feishu + webhook_env / secret_env(可选)
# 飞书 App：channel: feishu + app_id_env / app_secret_env / receive_id_env / receive_id_type
```

`notify` 先跑 `run-due`，只推信号日 `PLAN_DUE` 且确有交易差额的一条私人消息；无交易、合成行情、数据缺失或过期、计划失效、已确认都不发。投递回执另记在 `accounts/<id>/state/notify.json`，按账户、执行日和 `plan_hash` 去重（`sent` 状态）；飞书卡片使用 JSON 2.0，失败时降级为纯文本。可选 `notify.failure_alert` 配置备用渠道，当主渠道投递失败时发一条脱敏告警（按账户+日期+错误码+渠道去重、严格防递归，未配置则不发）。调度由外部定时任务负责，详见[推送通知](docs/NOTIFY.md)。

**执行日早 9:00 今日执行清单**：`ivw morning --account demo --as-of <执行日>`（或 `--all`、`--dry-run`）与信号日 `PLAN_DUE` 分开，只在该日等于计划 `effective_date`、未确认且有调仓、并通过新鲜度校验时推送完整清单（名称（代码）、方向、份额/金额、参考价/限价、费用、现金前后、场外指引与提示）；独立键 `MORNING_DUE:<执行日>:<plan_hash>` 去重。Windows 任务计划 / cron / 手机 Agent 示例见[推送通知 · 外部调度](docs/NOTIFY.md#6-外部调度)。**若用云电脑 + Agent 自带定时任务、不想配任何推送 Key**：`notify --dry-run` 与 `morning --dry-run` 在账户不配 `notify` 时也会返回渲染好的 `message`（不联网、不写回执），由 Agent 直接在对话里回复给你；配套 `data actions seed` 一键生成 `seed.csv`，完整搭建步骤与可直接粘贴的定时 Prompt 见 [实盘上手指南 · 第 12 节](docs/GO-LIVE-GUIDE.md)。

### 🔭 `observe`：积累前瞻观察记录

独立模拟资金，不读个人持仓，记录写入 `out/forward/<预设>/<日期>/`。**首次必须在月末最后一个交易日、上海时间 15:00 后等行情完整再运行，以后每个信号日都要运行；不接受补填历史日期。**

```bash
ivw observe --preset guard-4-515450-erp
ivw observe --preset guard-cash-4   # 研究候选，继续独立记录
ivw observe --all-candidates     # 一次记录/回放全部 13 个观察候选
```

1. 运行前先更新真实行情并生成完整快照（不允许缺交易日）；每次保存 `inputs/` 与 `record.json`，记录采集时间、快照校验、配置指纹与目标权重。
2. 下次运行先更新快照，程序用新增行情段和当时冻结的权重按下一交易日收盘回放，输出累计权益、成交、评分与归因。
3. 同日同数据重复调用返回原记录；变更历史输入、改配置、漏月末或行情断档都会停止，不补算错过的信号。保留整个 `out/forward/` 并自行备份；每次成功记录会更新 `docs/forward-manifest.json` 摘要（不含行情本体），请随记录一起提交供 CI 校验。
4. 不足 756 期不打表现总分。`regime-4` 仅支持回测，不能用于 `signal` / `plan` / `observe`。支持观察的预设：`guard-4-515450-erp`、`guard-4-515450`、`guard-4`、`guard-nasdaq-4`、`guard-cash-4`、`classic-4`、`defensive-5`、`fusion-4`、`shrink-4`、`tail-4`、`adaptive-4`、`balanced-5`、`guard-soe-4`。详见[从今天开始积累新的观察记录](docs/CANDIDATES.md#从今天开始积累新的观察记录)。

### ⚙️ `ops`：一个命令跑完信号日流程

```bash
ivw ops --as-of 2026-11-30                 # 同步并校验行情 → 生成快照 → run-due + notify
ivw ops --as-of 2026-11-30 --dry-run        # 同上，但只预览通知不投递
ivw ops --as-of 2026-11-30 --skip-notify    # 只更新数据与快照
ivw ops --as-of 2026-11-30 --observe        # 月末信号日额外记录全部候选前瞻观察
```

默认对 `accounts/` 下全部账户取资产池与持仓标的并集，只同步一次并生成共享快照，再调用与 `notify` 相同的安全门和投递逻辑；数据校验出现 `ERROR` 会在生成快照前停止。`--skip-data` 跳过行情步骤，`--account <id>` 只处理单个账户。加 `--observe` 时还会并入全部观察候选预设的标的（如 515450、561580、159985），并对每个候选执行一次 `observe`。

## 🧩 账户、回测与自定义策略

### 👤 新建自己的账户

1. 账户目录名即账户 id：3–20 位小写字母、数字或连字符，以字母开头（如 `zhangsan`、`my-2`）。
2. 新建 `accounts/<id>/account.yaml`，只写身份与绑定策略：

```yaml
id: <id>          # 必须与目录名一致
label: 我的账户
role: primary
preset: guard-4
```

3. 生成初始全现金快照，之后与 `demo` 一样使用：

```bash
ivw init --account <id> --capital 500000 --date 2026-10-30
ivw doctor --account <id> --source fixture
ivw plan --account <id> --as-of 2026-10-30 --source fixture
```

`--date` 省略时默认今天；快照晚于信号日会返回 `HOLDINGS_AFTER_SIGNAL`，月中可用 `gap --buy-only` 参考最近一期信号。

### 🔬 回测配置

| 文件 | 数据源 | 用途 |
|---|---|---|
| `config/backtest.yaml` | snapshot | 默认真实回测，`ivw backtest` 不带参数时用它 |
| `config/backtest.example.yaml` | fixture | 离线验证，无需真实数据 |
| `config/backtest.snapshot.example.yaml` | snapshot | 短区间真实回测示例 |
| `config/backtest.c0-270.yaml` | snapshot | 经典逆波动对照，输出到 `out/backtest-c0-270` |
| `config/backtest.c0-270.close.yaml` | snapshot | 研究对照：信号日收盘执行，不能当作可执行收益 |

也可直接按预设回测：`ivw backtest --preset <名字>`（`regime-4` 只支持回测）。默认请求至少 500 日快照预热；含债仓策略时未指定 `--sessions` 取系统设置与 500 中的较大值。不加杠杆、不做空，现金收益按年化 1.5% 粗估，不考虑盘中交易、申赎、税费和冲击成本模型。

### 🛠️ 自定义资产池与策略

1. 在 `config/assets.yaml` 登记 ETF；
2. 复制 `config/presets/classic-4.yaml` 写新策略配置（标的、权重算法、调度、信号用的 `data_source`）；
3. 在 `accounts/<id>/account.yaml` 用 `preset` 绑定，再用 `ivw init` 生成初始持仓快照；
4. 复制 `config/backtest.yaml` 修改 `preset`、日期和数据源；直接配置逆波动资产池时删除 `preset`；
5. 运行 `ivw doctor`、`ivw backtest`、`ivw signal --preset <名字>` 和 `ivw plan`。

| `strategy.type` | 含义 |
|---|---|
| `inverse_vol` | 经典逆波动 + 单资产上限 |
| `target_vol` | 逆波动起步，用 60 日协方差和目标波动选择债券档位（可限速） |
| `bond_fusion` | 融合债仓 + 60 日相对反向 + 非债逆波动 1.5 次方 |
| `shrink_cap` | `bond_fusion` + 90 日相关性收缩 25% + 高波动防守 |
| `multi_cap` | `bond_fusion` + 60/90/120 日平均相关性调整 + 高波动防守 |
| `nasdaq_guard` | `multi_cap` + 纳指波动门 |
| `tail_guard` | `multi_cap` + 共跌时额外下行联动调整 |
| `nav_regime` | 市场/账户状态 + 目标债仓，依赖模拟净值，仅回测 |

调度支持月度/季度/年度、`first/mid/last` 锚点和 `next_close/next_open/close` 执行，但 `every` 目前只能是 `1`；所有债仓策略（15 个内置预设中的 13 个）强制月末最后一个交易日信号执行（执行时点只能是 `next_close` 或 `next_open`，不能用同日 `close`），因为限速回放按月末定义。**15 个内置预设统一使用月末信号 / 下一交易日收盘执行（`next_close`）**；`next_open` 保留给自定义配置与旧研究复现，`close` 仅用于研究对照。未实现选项在配置加载时直接拒绝。详见[配置参考](docs/CONFIGURATION.md)、[数据与公司行动](docs/DATA.md)、[回测口径](docs/BACKTEST.md)、[架构说明](docs/ARCHITECTURE.md)。

## 📚 文档索引

**想知道什么 / 读哪篇**

| 主题 | 文档 |
|---|---|
| 策略推导与反例 | [fusion 叠加](docs/FUSION-OVERLAYS.md) · [尾部共跌](docs/TAIL.md) · [状态规则](docs/REGIMES.md) · [转现金（研究候选）](docs/VOL-RISK-OFF.md) · [防守参数](docs/DEFENSE.md) · [替代品](docs/ASSET-ALTERNATIVES.md) · [场外费率](docs/OFFMARKET-FEES.md) · [资产池](docs/UNIVERSES.md) · [算法内部](docs/IVW-INTERNALS.md) · [波动率系数](docs/COEFFICIENTS.md) |
| 评分与验证 | [评分 v4 与可靠性证据分](docs/VALIDATION.md) · [首轮评分](docs/SCORING.md) · [外部验证](docs/EXTERNAL-VALIDATION.md) · [版本化脚本与日志](research/validation/README.md) · [默认预设规则与依据](docs/DEFAULT-PRESET.md) |
| 操作与账户 | [候选预设](docs/CANDIDATES.md) · [持仓说明](docs/HOLDINGS.md) · [个人投资者指南](docs/INVESTOR.md) · [旧持仓一次性迁移](docs/MIGRATE-TO-STRATEGY.md) · [个人计划](docs/PERSONAL-PLAN.md) · [推送通知](docs/NOTIFY.md) |
| 图表 | [复现脚本](research/comparisons/compare_alpha_beta.py)：内置预设阿尔法-贝塔四象限（图表产物放 `out/research/`，不入库） |

## 🛠️ 发布、开发与设计边界

**发布方式**：不发布 PyPI 包，也不提供二进制安装包；成品就是源码仓库本身（拉代码 → 安装 → 自行获取行情 → 运行 CLI）。CI 只做测试、检查与构建验证，不上传制品。也可直接安装：`python -m pip install "git+https://github.com/HalZheng/ivw-portfolio.git"`。

**开发与测试**：

```bash
python -m pytest -q --cov=ivw --cov-report=term
python -m ruff check src tests
python research/validation/smoke.py
python -m build
```

测试不依赖真实网络，CI 还会跑外部检验的离线冒烟，并校验 README 预设表与 [`docs/preset-results.json`](docs/preset-results.json) 一致。完整外部检验需 `pip install -e ".[research]"` 且首次联网，见[研究脚本说明](research/validation/README.md)。

**设计边界**

- 不自动交易，不接券商 API，不保存券商账号、密码或对账单；真实账户配置与运行产物默认被 `.gitignore` 排除，[备份与恢复](docs/HOLDINGS.md#备份账户和演练恢复)。
- 缺失数据默认停止生成计划；估值报告可显示带日期和警告的已有报价。
- 默认可执行执行价为信号次日收盘（`execute: next_close`，2027-01-01 起全部内置预设采用）；`next_open` 仅作自定义/旧研究口径，`execute: close`（信号日当天收盘）仅用于研究对照，不能当作可执行收益；基准在有公司行动时与策略同用总收益口径（含分红与拆分），区间内没有基准公司行动时标为 `raw_close_price`，`summary.json` 另存原始收盘价格收益对照。
- 外部检验与前瞻观察用于约束研究结论，不是可投资业绩。同一批历史被多轮研究反复使用，任何预设或候选的样本内高分都应视为待前瞻验证的假设。

---

**分散配置 · 定期再平衡 · 长期投资** — `OPEN SOURCE PROJECT` · [MIT License](LICENSE) · [github.com/HalZheng/ivw-portfolio](https://github.com/HalZheng/ivw-portfolio)

仓库不分发真实行情或公司行动数据；自行获取的数据须遵守提供方条款，见[数据声明](DATA-NOTICE.md)。

> 本项目仅用于量化研究和技术学习，不构成投资建议。历史回测不预示未来收益。
