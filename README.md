# ivw — A 股 ETF 逆波动加权回测与调仓计划

`ivw` 是一个面向 A 股场内 ETF 的逆波动加权（Inverse Volatility Weighting，IVW）工具：

- 用真实历史行情做可复现回测；
- 根据最新持仓快照生成下一次调仓计划；
- 在信号日、执行日和持仓未更新时给出提醒；
- 不接券商、不自动下单、不保存账户密码。

项目默认示例固定为四只 ETF，但策略、资产池和数据源都可以通过配置替换。

## 默认示例

| 代码 | 场内简称 | 类型 |
|---|---|---|
| 511270 | 10年地方债ETF海富通 | 债券 ETF |
| 515100 | 红利低波100ETF景顺 | 股票 ETF |
| 518880 | 黄金ETF华安 | 商品 ETF |
| 513100 | 纳指ETF国泰 | QDII ETF |

默认策略：

- 波动率窗口：最近 60 个交易日；
- 权重：与年化波动率倒数成正比；
- 单资产风险预算上限：50%，再乘以风险资产仓位 90%；
- 目标现金：10%，交易现金底线 10%；
- 信号日：每月最后一个上交所交易日收盘；
- 执行日：下一交易日开盘；
- 交易单位：100 份整手；
- 费用：单边 5 bps，最低 5 元；
- 执行缓冲：权益的 0.2%；
- 不加杠杆、不做空，现金收益按 0。

IVW 不是等风险贡献（ERC）：它不考虑协方差，也不保证各资产风险贡献相等。

## 数据不随代码分发

仓库**不内置任何真实行情、公司行动快照或 `bars.csv`**。拉取代码后，真实数据由你自己抓取并生成：

```bash
cp examples/actions/seed.example.csv data/actions/seed.csv   # 空模板，按需填入已核验的公司行动
ivw data sync --account demo --start 2020-07-03 --end 2026-11-27
ivw data check --account demo --as-of 2026-11-27
ivw data snapshot --account demo --as-of 2026-11-27 --sessions 1600 --allow-missing
ivw backtest
```

`data/`、`out/` 和账户运行产物均被 `.gitignore` 排除，生成的文件不会被误提交。回测包含预热期、整手取整、费用、现金底线和公司行动；结果取决于你获取的数据，历史回测不构成未来收益目标。

只想离线验证代码时，可使用仓库内的合成 fixture：

```bash
ivw backtest --config config/backtest.example.yaml
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

合成数据不代表真实收益。

## 安装

需要 Python 3.12 或更高版本。请在克隆后的仓库根目录执行：

```bash
python -m venv .venv
python -m pip install -e ".[dev]"
```

项目默认从当前仓库根目录读取 `config/`、`accounts/` 和 `examples/`；`ivw` 命令应在仓库根目录运行，或通过全局 `--root` 指定仓库路径。

Windows 虚拟环境通常位于 `.venv\Scripts\python.exe`；Linux/macOS 位于 `.venv/bin/python`。下文命令都假定已激活虚拟环境。

## 发布方式

这个项目**不发布 PyPI 包，也不提供二进制安装包**。成品就是源码仓库本身：拉代码 → 安装 → 自行获取行情 → 运行 CLI。CI 只做测试、代码检查和构建验证，不上传任何制品。

仓库推送后可直接使用：

```bash
python -m pip install "git+https://github.com/HalZheng/ivw-portfolio.git"
ivw --help
```

## 五分钟上手

### 1. 先用合成数据离线跑通

```bash
ivw backtest --config config/backtest.example.yaml
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

合成 fixture 用于验证安装和代码行为，不代表真实行情。

### 2. 获取真实行情并生成快照

```bash
cp examples/actions/seed.example.csv data/actions/seed.csv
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

### 4. 生成一次调仓计划

```bash
ivw plan --account demo --as-of 2026-10-30 --source snapshot
```

使用本地生成的真实快照，输出：

- 目标权重；
- 当前现金和份额；
- 先卖后买的整手订单；
- 参考价、限价、预计金额和费用；
- 计划后现金；
- `plan.json`、`planned.csv` 和 `plan.md`。

### 5. 成交后覆盖最新持仓

```bash
ivw holdings set \
  --account demo \
  --date 2026-11-02 \
  --cash 111234.24 \
  --position 511270=3600 \
  --position 515100=151900 \
  --position 518880=14500 \
  --position 513100=49700
```

`holdings set` 是**完整覆盖**：每次必须提供最新现金和全部非零持仓；全部清仓时使用 `--empty`。

## 持仓快照，不是严格账本

项目只要求调仓所需的最小状态：

```json
{
  "as_of": "2026-11-02",
  "cash": 111234.24,
  "positions": {
    "511270": 3600,
    "515100": 151900,
    "518880": 14500,
    "513100": 49700
  }
}
```

中间成交、平均成本、已实现盈亏和历史资金流水都可以省略。项目不追求完整会计审计，只要最新现金和份额足以生成下一次调仓结论。

如果已有计划对应的持仓、配置或数据发生变化，再次运行 `plan` 会返回 `PLAN_STALE`；确认后使用 `--force` 重新生成。

详见 [持仓快照说明](docs/HOLDINGS.md)。

## 提醒

```bash
ivw run-due --account demo --as-of 2026-10-30
```

`run-due` 是调度器无关的幂等命令，同一账户同一天同一事件只提醒一次。它不会自动下单。未传 `--source` 时按账户的 `data_source` 选择数据源；真实账户建议在 `account.yaml` 配置 `data_source: snapshot`。

可能事件：

- `SIGNAL_DUE`：信号日计划已生成；
- `EXECUTION_DUE`：今天是执行日，持仓快照尚未更新；
- `HOLDINGS_STALE`：执行日已过，持仓快照仍早于执行日；
- `DRIFT_ALERT`：最新持仓与计划目标偏离超过阈值；
- `HOLDINGS_MISSING` / `HOLDINGS_INVALID`：缺少或无法读取持仓快照；
- `DATA_MISSING`：行情或计划数据不可用。

## 更新真实行情

数据是本地生成物，不随代码分发。更新到更晚日期时：

```bash
ivw data sync --account demo --start 2020-01-01 --end 2026-12-07
ivw data check --account demo --as-of 2026-12-07
ivw data snapshot --account demo --as-of 2026-12-07 --sessions 1600 --allow-missing
ivw plan --account demo --as-of 2026-12-31 --source snapshot
```

默认行情主源是腾讯日 K，东财用于可选交叉校验。网络请求不进入自动测试，但解析和公司行动检测逻辑有 mock 单元测试。公司行动检测结果必须人工核对公告后再写入 `data/actions/seed.csv` 并导入。

## 自定义资产池与策略

1. 在 `config/assets.yaml` 登记 ETF；
2. 在 `accounts/<id>/account.yaml` 设置 `universe` 和 `preset`；
3. 复制 `config/backtest.yaml` 修改资产池、参数、日期和数据源；
4. 准备 `accounts/<id>/holdings.json`；
5. 运行 `ivw doctor`、`ivw backtest` 和 `ivw plan`。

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

测试不依赖真实网络。当前覆盖策略权重、共享执行规则、持仓快照、计划、回测不变量、行情解析、公司行动检测、数据指纹、提醒和 CLI 端到端流程。

## 设计边界

- 不自动交易，不接券商 API；
- 不保存券商账号、密码或对账单；
- 真实持仓快照默认被 `.gitignore` 排除，只保留 `accounts/demo/holdings.json` 演示文件；
- 缺失数据默认 fail-closed，不做前向填充；
- `execute: close` 仅用于研究对照，不能当作可执行收益；
- 基准对比目前是原始收盘价格收益口径，不代表含分红总收益；
- 现金收益按 0，不考虑盘中交易、申赎、税费和冲击成本模型；
- 回测是研究估算，不是可投资业绩。

## 许可与数据声明

代码采用 [MIT License](LICENSE)。仓库不分发真实行情或公司行动数据；你自己获取的数据须遵守提供方条款，详见 [数据声明](DATA-NOTICE.md)。

> 本项目仅用于量化研究和技术学习，不构成投资建议。历史回测不预示未来收益。
