# 数据与公司行动

## 数据原则

- 波动率使用“原始收盘 + 公司行动”重建的总收益序列；
- 估值和成交参考使用原始价格；
- qfq 只用于公司行动检测和交叉校验，不作为唯一真值；
- 不做前向填充制造收益；
- 资产池不完整时默认 fail-closed；
- 快照带 SHA-256 指纹，文件被改动后拒绝加载。

## 三种数据源

| 来源 | 用途 | 特点 |
|---|---|---|
| `fixture` | 默认演示、自动测试 | 合成数据，离线可用，不代表真实收益 |
| `snapshot` | 真实回测和计划 | 本地生成的冻结文件、带不可变指纹 |
| `db` | 在线更新中间层 | SQLite，可增量抓取 |

公共信号用哪一套由策略配置的 `data_source` 决定，账户的 `data_source` 只影响个人层估值；详见[配置参考](CONFIGURATION.md)。

仓库不内置真实行情、真实公司行动或 `bars.csv`；真实快照必须由使用者在本地生成。

**时区与收盘门禁**：所有交易日/「今天」判断统一按 `Asia/Shanghai`（`system.yaml` 的 `runtime.timezone` 只接受 `Asia/Shanghai`）。交易日 15:00 前对真实数据源（`snapshot`/`db`）执行 `data sync`、`data snapshot` 或生成信号/计划会返回 `NOT_CLOSED`（退出码 1），不会把盘中未完结日 K 写入 `market.db` 或算进信号；需要时显式传上一已收盘交易日作为 `--end`/`--as-of`。

## 行情格式

### 宽表 fixture

`panel.csv` 和 `panel_open.csv` 使用日期索引、ETF 代码列：

```csv
date,511270,512890,518880,513100
2026-08-03,109.671,1.582,11.399,3.610
```

回测同时需要收盘和开盘宽表，日期与列必须完全一致。

### 长表 snapshot

`bars.csv` 每行是一个 ETF 的一个交易日：

```text
date,symbol,open,high,low,close,volume,amount,close_tr
```

- `open/close` 是原始未复权价格；
- `close_tr` 是数据生成时重建的总收益指数，仅用于检查；
- 回测会从 `open`、`close` 和 `actions.csv` 重新计算，不依赖 `close_tr`。

## 公司行动格式

```csv
symbol,event_type,ex_date,cash_per_share,ratio,source
A,cash_dividend,2025-12-30,0.2451,manual
B,split,2022-01-13,,5.0,manual
```

| `event_type` | 含义 | 必需字段 |
|---|---|---|
| `cash_dividend` | 每份现金分红 | `cash_per_share` |
| `split` | 每 1 份拆成 `ratio` 份 | `ratio` |

`record_date`、`pay_date` 可选。回测在除息日/拆分日对应的首个可用交易日应用事件；现金分红直接增加现金，拆分调整份额而不改变总成本。

## 总收益重建

对每个标的，逐日计算：

```text
总收益指数_t = 总收益指数_{t-1}
              × (原始收盘_t × 拆分比例_t + 每份现金分红_t)
              / 原始收盘_{t-1}
```

这使分红和拆分不会在波动率序列中形成虚假跳空。

## 公司行动检测

`ivw data actions detect` 比较腾讯 raw 与 qfq：

- 若有至少 5 个复权前后存在价差且原价变动的观察日，其中超过 80% 的价差不变，按价差变化推断小额现金分红；否则按正向比值跳变推断；
- 对识别到的整数拆分，过滤拆分前相邻两天均可由前复权报价三位小数舍入解释的噪声；
- 大幅跳变且原始价格接近整数倍拆分、qfq 连续：候选 `split`；
- 其他大幅跳变：标记 `review`；
- 非固定价差序列（至少 6 个报价）若出现超过 5% 的非整数折算疑似跳变，标记 `review`，此前区间不再推测小额现金分红，须从基金披露补全整段记录；
- `review` 行不能直接导入，导入会返回 `ACTION_REVIEW_REQUIRED`。

自动检测只是候选生成器。每条记录都应核对基金公告和上交所披露。

## 一键初始化 / 更新 `seed.csv`（`data actions seed`）

`ivw data actions seed --preset <名字> [--account <id>] [--start ...] [--end ...] [--out ...] [--dry-run]` 用于免手工编辑 CSV 地初始化或滚动更新本地 `seed.csv`（默认路径 `system.data.seed_actions` 即 `data/actions/seed.csv`；`--account` 与 `--preset` 二选一必填，换机尚未建账户时用 `--preset`）：

- 数据源同样是东财基金 F10 分红送配页；`--dry-run` 只返回合并摘要，不写任何文件。
- **幂等合并干净行**：把 `cash_dividend` / `split` 行按 `(symbol, event_type, ex_date)` 合并进 `seed.csv`，新行写 `source=manual`；`added == 0` 时不重写文件。默认起止为 `system.history_start` 与今天。
- **保留人工值、冲突不覆盖**：已存在的键若数值与本次抓取一致计入 `unchanged`；不一致时保留原值并列入 `conflict_details`（计数为 `conflicts`），由人核对。已有行绝不会被删除。已有 `seed.csv` 本身含未核对草稿或 `review` 行时直接报错（`ACTION_REVIEW_REQUIRED`）拒绝覆盖。
- **待审行不混入**：`review` 行（非人民币分红、份额折算比例待确认、同键公告数值冲突等）不会写入 `seed.csv`，原样列入 `review_skipped` 供人工处理。
- 写入前先用临时文件跑 `read_action_seed` 校验全部行（行数一致、金额/比例合法、来源非草稿），通过后才原子替换正式 `seed.csv`；接口全部失败时不触碰已有 `seed.csv`（`DATA_FETCH_FAILED`）。数据库与快照仍需随后跑 `data sync` 与 `data snapshot` 才会更新。
- `ivw preflight` / `ivw ops` 的 seed 门禁复用同一合并逻辑：每次联网比对，干净新增自动合并（`review` 或冲突阻断并报告明细）；部分标的抓取失败（摘要 `failed_symbols` 非空）报 `SEED_CHECK_UNAVAILABLE`，**不会**被当作「没有新分红」；核对通过后写 `data/actions/seed.meta.json`（最近核对时间、覆盖标的、行数）。`preflight.freshness.seed_checked_at` 仅在本次核对通过时出现；核对失败/过期时只保留旧记录的 `seed_last_ok_at` 与 `seed_check_status`，不会把上次成功时间冒充成本次已核对。

## 分红送配草稿（东财 F10）

`ivw data actions dividends --account <id> [--start ...] [--end ...] [--out ...]`（或 `--preset <名字>`）从 `https://fund.eastmoney.com/f10/fhsp_<代码>.html` 抓取公开分红送配表，生成待核对草稿 `data/actions/dividends_draft.csv`：

- 列与 seed 兼容：`symbol,event_type,ex_date,record_date,pay_date,cash_per_share,ratio,source,note`。
- 「每 10 份派现金 X 元」按 `X / 10` 换算为每份 `cash_per_share`；带出权益登记日、除息日、分红发放日（`pay_date`）。无法确定时留空或写成 `review` 行，不猜测币种或折算比例。
- 所有行 `source=eastmoney_fhsp_draft_pending_review`；`read_action_seed` 会拒绝含 `draft`/`pending_review` 标记的行（`ACTION_REVIEW_REQUIRED`），因此草稿不会误入 `data actions import`、`data sync` 或快照。
- 摘要给出 `new` / `overlap` / `conflict` / `duplicates` 和部分抓取失败警告；接口全部失败时不写草稿，也不修改 seed、数据库或快照。

逐条人工核对时的草稿流程：**生成草稿 → 人工核对基金公告并补齐/修正 `pay_date` 与拆分 → 改写 `source` 为 `manual` 后合并进 `data/actions/seed.csv` → `ivw data sync` → `ivw data snapshot` → `ivw plan --force`**。日常滚动补录优先用上面的 `data actions seed` 查看 `added` / `conflict_details` / `review_skipped`。

## 体检中的分红覆盖预警

`ivw doctor` 除检查公司行动 seed 外，还会检查账户 `universe` 内标的在当前数据源的现金分红记录。为避免臆造交易所规则，只在 `config/assets.yaml` 的名称含「红利」或「债」时视为**预期定期分红标的**；若这类标的没有任何 `cash_dividend` 记录，输出 `WARN ACTIONS_DIVIDEND_MISSING` 列出缺失标的并提示用 `ivw data actions dividends` 生成草稿（不阻塞体检退出码）。名称规则属于保守启发式，不覆盖所有可能分红的 ETF，也不是对交易所规则的断言。

## 缺失交易日

### 快照生成

`ivw data snapshot` 默认遇到资产池不完整日期就失败。确认这些日期应被排除后，使用：

```bash
ivw data snapshot --account demo --as-of 2026-11-30 --sessions 1600 --allow-missing
```

被排除日期写入 `meta.json` 的 `dropped_sessions`，回测输出警告。

快照在同一目录刷新时是**只增不裁**的：`--sessions` 决定首次生成的窗口（以及之后主动加大窗口时向前扩展多少），后续以更晚日期刷新只追加新交易日，不会丢掉最早的行。这样才能保证策略的 EWMA 预热和债券回放输入稳定、同一信号日的 `data_hash` 不变。需要重置窗口时删除该快照目录后重新生成。

合并时数据库是权威：同一 `(symbol, type, ex_date)` 的公司行动以数据库那一行为准，快照里旧的数值会被替换，而不是与新值相加（否则修正一笔分红会被重复计入总收益）。当 `data sync` 或 `data snapshot` 读取到存在的 `seed_actions` 文件时，会把该文件当作**公司行动全量清单**导入并替换数据库 `actions` 表（因此从 seed 中删除的错误记录会同步消失，快照也按数据库重建 actions，不再把旧快照的 actions 合并回来）。`--rebuild` 用于重新生成行情窗口和清理数据库中已删除的行情：它忽略现有快照、只用数据库，窗口按 `--sessions` 重新取，历史信号日的 `data_hash` 会随之变化：

```bash
ivw data snapshot --account demo --as-of 2026-12-07 --sessions 1600 --rebuild
```

`meta.json` 里 `sessions` 是实际写入的交易日数，`requested_sessions` 是本次请求的窗口，`merged_previous` 记录是否合并了上一份快照。

### 数据库回测

回测配置默认：

```yaml
data:
  missing_sessions: fail
```

只有显式设置为 `drop` 才会排除不完整日期。不会静默删除。

## 快照指纹

`meta.json` 记录：

- 数据截止日；
- 标的列表；
- 交易日和记录数；
- `bars.csv`、`actions.csv` 的 SHA-256；
- `snapshot_id`；
- 数据源和公司行动核验信息。

加载时任一哈希不匹配都会返回 `DATA_FINGERPRINT_MISMATCH`。`snapshot_id` 是整份快照的审计标识；信号里的 `data_hash` 不是它，而是截至信号日实际消费的行情行与公司行动重新计算的指纹。因此快照中新增后续交易日不会改变同一信号日的 `data_hash`、`signal_hash` 或 `plan_hash`。

## 在线更新

首次使用先准备本地公司行动模板：

```bash
cp examples/actions/seed.example.csv data/actions/seed.csv
```

然后抓取行情并生成快照：

```bash
ivw data sync --account demo --start 2020-01-01 --end 2026-12-07
ivw data check --account demo --as-of 2026-12-07
ivw data snapshot --account demo --as-of 2026-12-07 --sessions 1600
```

- 腾讯是默认主源；交易所前缀和 secid 以 `config/assets.yaml` 的 `exchange` 为准，不再按代码首位猜测；传入资产表时未登记的代码直接报 `CONFIG_INVALID`，不会静默回退；
- 东财是可选校验源，网络不可用时默认降级为 warning；
- `--strict` 会把校验不可用视为错误；
- `data sync` 先抓取并校验全部标的，再把行情与公司行动种子在同一个数据库事务里写入，中途失败不会留下部分更新的行情库或公司行动表；
- `seed_actions` 必须包含 `symbol`、`event_type`、`ex_date` 列，`cash_dividend` 需要正数 `cash_per_share`，`split` 需要正数 `ratio`，非法值返回 `DATA_INVALID`；
- 快照的 `bars.csv`、`actions.csv`、`meta.json` 使用临时文件加原子替换写入，`load_snapshot` 先校验 SHA-256 再解析文件；
- pytest 不发起真实网络请求；抓取结果的解析和公司行动检测使用 mock 测试覆盖。

## 真实环境 smoke

数据获取逻辑的自动化测试全部使用 mock；上线前建议手动跑一次小范围真实链路：

```bash
cp examples/actions/seed.example.csv data/actions/seed.csv
ivw data sync --account demo --start 2026-12-01 --end 2026-12-07
ivw data check --account demo --as-of 2026-12-07
ivw data snapshot --account demo --as-of 2026-12-07 --sessions 10
```

正常结果：

- 腾讯日 K 返回四个 ETF 的行情并写入 `data/market.db`；
- 东财校验不可用时只产生 `verify unavailable` 警告，不阻断同步；`--strict` 才会失败；
- 空公司行动模板会产生 `ACTIONS_SEED_EMPTY` 警告；
- 快照生成 `bars.csv`、`actions.csv`、`meta.json`，并记录 SHA-256。

部分代理环境会让东财的 HTTP/1.1 连接中断；可设置 `NO_PROXY=push2his.eastmoney.com`，或使用 `--no-verify` 明确跳过校验。腾讯主源不受影响。

**份额折算/拆分漏登门禁**：未复权 raw 收盘若出现单日 ±30% 以上、且没有公司行动映射到该交易日的跳变（典型是 ETF 拆分日停牌、次日复牌价格直接除以拆分比例），`ivw data check` 与 `ivw backtest`（db/snapshot 源）都会报 `PRICE_JUMP_UNCOVERED` 并阻断，不会把机械折算当成真实暴跌。检查覆盖全历史，不只最近 70 日。核对基金公告确认拆分比例后，把 `split` 行（带 `ratio` 列，如 `513100,split,2022-01-13,2022-01-12,,,5,manual`）补进 `data/actions/seed.csv`，再跑 `ivw data actions import --account demo --file data/actions/seed.csv` 与 `ivw data snapshot --account demo --as-of <日> --sessions 500 --allow-missing`；最近 70 日内较小幅度的可疑跌幅仍按 `ACTION_MISSING` WARN 提示。

## 本地生成物

所有真实数据和运行产物都在本地生成，并已被 `.gitignore` 排除：

- `data/market.db`：在线抓取的行情库；
- `data/actions/seed.csv`：人工核对后的公司行动；
- `data/snapshot/latest/bars.csv` 与 `meta.json`：可复现快照；
- `out/`：回测报告。

第三方行情的许可边界见根目录 `DATA-NOTICE.md`。

## 股债性价比宏观输入（新默认 `guard-4-515450-erp`）

默认策略的 ERP 叠加读取仓库内 `data/macro/cn_erp_inputs.csv`（由 `python scripts/update_macro_erp.py` 刷新）：

```csv
date,dividend_yield,cn10_yield,spread
2005-11-02,3.678365,2.98,0.698365
...
```

- `dividend_yield`：中证红利指数（000922）全收益指数 H00922 与价格指数日收益之差构造的滚动 252 日股息率代理（%）；
- `cn10_yield`：前一日中国 10 年期国债收益率（东方财富 `RPTA_WEB_TREASURYYIELD`）；
- `spread = dividend_yield − cn10_yield`（百分点），策略用其 1250 日滚动分位与 4 个月平滑。
- 该文件是策略信号输入而非 ETF 行情；每次刷新后它会改变后续信号日结果。`IVW_ERP_INPUTS` 可指定替代路径。中证指数与东方财富为公开网页接口，生产使用前请核对数据可用性；文件中不含任何未来日期的信息。
- **新鲜度**：信号日收盘后应先用 `python scripts/update_macro_erp.py` 把该文件刷到信号日。若文件最新日期早于信号日，`ivw signal` / `ivw plan`（以及 `ops`/`notify` 的消息）会在 `warnings` 里给出 `ERP_MACRO_STALE: ERP macro input ends <日>, before signal date <日>; refresh with ...`，权重仍按已有数据计算但已标明过期；`signal.json` 另记 `macro_asof` 与 `macro_hash`，刷新宏观后哈希变化会让旧信号缓存自动失效重建。
