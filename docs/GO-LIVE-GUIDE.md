# 实盘上手指南：从卖出旧理财到收到下个月调仓通知

适用对象：**两位使用者、两个独立实盘账户**（下称账户 `alpha` 与 `beta`）。如果你的实际情况是两人共用一个账户，把文中所有「两个账户」步骤合并成一个即可，其余流程不变。

时间基准：2026-12-24。按上交所日历核对过的关键日期：

- **2026-12-31（周四）**：12 月最后一个交易日 = 本月信号日
- **2027-01-04（周一）**：本月计划执行日
- **2027-01-29（周五）**：1 月最后一个交易日 = 下月信号日
- **2027-02-01（周一）**：下月计划执行日

命令统一写作 `ivw`。在 Windows 上若未激活虚拟环境，请替换成仓库根目录下的 `.venv\Scripts\ivw.exe`（Git Bash 写作 `.venv/Scripts/ivw.exe`）；本文所有命令都在**仓库根目录**执行。

---

## 0. 先回答「这个项目不欠缺什么」

### 0.1 功能上已经齐备的部分

| 能力 | 状态 | 对应命令 |
|---|---|---|
| 多账户互不干扰（独立持仓、计划、通知回执、现金流台账） | 已有 | `accounts/<id>/` + `--account <id>` |
| 两个账户批量跑信号日 / 执行日推送 | 已有 | `ivw ops`、`ivw notify --all`、`ivw morning --all` |
| Server 酱、飞书 Webhook、飞书应用机器人三种推送渠道 | 已有 | 账户 `notify` 块 + `.env.local` |
| 信号日「要买卖什么」+ 执行日 09:00「今日执行清单」 | 已有 | `ivw notify` / `ivw morning` |
| 分批成交、部分成交、多次补录、自动算现金与佣金 | 已有 | `ivw fill`（支持同一计划多次调用） |
| 场外联接、其他场内同方向产品、金额估值、申赎在途 | 已有 | `--otc` / `--exchange` / `--value` / `--pending-*` / `--settle` |
| 现金流台账与实盘收益（TWRR / MWRR / 理论净值叠加） | 已有 | `ivw cashflow` / `ivw performance` |
| 月中资金进出试算 | 已有 | `ivw gap --cash-change ±N` |
| 2027 年上交所节假日表 | 已有 | `src/ivw/calendar.py` 覆盖至 2027-12-31 |
| 前瞻观察记录（月末当天首次运行，不可补填） | 已有 | `ivw observe` / `ivw ops --observe` |

### 0.2 上线前 6 项准备清单与本机进度（截至 2026-12-25）

| # | 事项 | 本机现状（2026-12-25） | 还需做什么 |
|---|---|---|---|
| 1 | 安装 `ivw` 命令 | ✅ 已完成：`.venv` 内 `ivw 0.1.0` 可用 | 换电脑时需在新机的 `.venv` 里重装（见下） |
| 2 | 同步真实行情与分红表 | ✅ 本机已完成：`data/` 已同步 2020-01-01 至 **2026-12-24**（最近已收盘交易日）并生成 500 日快照；本地 `data/actions/seed.csv` 已录入 35 笔核对过的分红（**不进 git**） | 后续在收盘后（15:30）滚动跑 `ops` 更新到最新交易日即可；新电脑需按第 11 节补齐 |
| 3 | 清理测试目录、建两个真实账户 | 测试通知账户已清出：`accounts/` 下只剩 `demo`（原 `feishu`、`serverchan` 已移到本机 `.workbuddy-ai/notify-test-accounts/`，未删除）；**两个真实账户尚未创建** | 按第 4 节新建两个真实账户；`demo` 有一条本地未确认演示计划（`WARN PLAN_UNCONFIRMED`），不影响退出码与真实账户 |
| 4 | 两套通知凭证 | 未完成：`.env.local` 里仍只有一套 Server 酱与飞书变量 | 两人各自收通知须配置**不同的环境变量名**，见 4.1 |
| 5 | 外部定时器 | 未完成：项目不内置常驻进程 | 按第 9 节配置 Windows 任务计划程序（已支持非交易日自动跳过 `ops`） |
| 6 | 私有备份 | 未安排：真实账户、`data/`、`out/`、`.env.local` 均不进 git | 按第 11 节把账户目录、`seed.csv`、行情与信号产物备份到仓库外私有位置 |

> **两个账户部署时最容易踩的坑**：`ivw notify --all` / `ivw morning --all` / `ivw ops`（不带 `--account`）会扫描 `accounts/` 下**所有含 `account.yaml` 的目录**。任何「配了 `notify` 但没有 `holdings.json`」的测试目录留在 `accounts/` 里，跑 `--all` 时都会返回 `blocked(HOLDINGS_MISSING)`、触发告警并返回退出码 1。本机两个测试目录已移走；其他机器若在本地自建过测试账户，上线前同样要移出 `accounts/` 或删掉其 `notify` 块。

**隐私提醒**：`notify` 推送的是本人持仓与调仓明细。两人应各自绑定私有接收渠道；若共用一个飞书群或同一 chat_id，双方都会看到彼此的金额和份额，与项目「不向公共群披露个人持仓」的设计相悖。

### 0.3 六条硬规则（写操作前必守）

1. **只用 `ivw` 命令读写**，绝不手工改 `holdings.json`、`cashflows.json`、`quotes.json`。
2. **先读后写**：写 `holdings` 前先 `ivw holdings show --account <id>` 拿 `holdings_hash` 并传 `--if-hash`；写 `cashflow` 前先 `ivw cashflow list --account <id>` 拿 `ledger_hash` 并传 `--if-hash`。报 `*_STALE` 就重读、重算、重新确认。
3. **写入前需要你明确说「确认」**（Agent 协助时）；命令本身不替你下单，只改本地快照与台账。绝不自动改仓。
4. **现金变化 ≠ 现金流**。只有钱跨越「银行/外部账户 ↔ 证券/基金账户」边界才记 `cashflow add`；买卖、申赎、在途、分红、手续费、零股都不记。
5. **日期填实际发生日**：调仓填成交日，现金流填实际到账/划出日；未来日期会被拒绝，也不要倒填日期去套上月计划。
6. **`--position CODE=N` 是设为 N 份的绝对值**，不是加 N 份；`--cash N` 是绝对值，`--cash-change ±N` 才是增减。

---

## 1. 全流程时间轴（先看全貌）

| 日期 | 阶段 | 你做什么 | 系统侧动作 |
|---|---|---|---|
| 12-24 ~ 12-30 | 卖出旧理财 | 核对赎回费/持有期，陆续赎回；钱到账证券/基金账户 | 不动账，未到账不录入 |
| 12-30 | 建账 | 两个账户各跑一次 `ivw init`（初始全现金快照） | 生成 `holdings.json`；初始本金不记现金流 |
| 12-31 15:00 后 | 12 月信号日 | 跑 `ivw ops --as-of 2026-12-31 --observe` | 同步行情→校验→快照→记录前瞻观察→两个账户各推一条调仓通知 |
| 12-31 晚 / 01-04 盘前 | 看计划 | `ivw plan --account <id> --as-of 2026-12-31` 或看 `plans/2026-12-31/plan.md` | 生成正式整手订单与场外金额指引 |
| 01-04 09:00 | 执行日 | 跑 `ivw morning --all --as-of 2027-01-04` | 两个账户各推一条「今日执行清单」 |
| 01-04 ~ 01-06 | **分批建仓** | 按清单分几天买入；每天用 `ivw fill` 报实际成交 | 同一次计划内累计部分成交，自动更新份额/现金/佣金 |
| 01-06 收盘后 | 确认首月计划 | `ivw holdings show` / `report` / `gap` 核对 | 全部成交后 `confirmation.status=executed` |
| 01 月内 | 工资入金/收益跟踪 | `gap --cash-change` → `cashflow add --also-cash` → `gap --buy-only` → 买入 → `holdings update`；`performance --open` | 现金流台账与收益报告自动刷新 |
| 01-29 15:00 后 | **下月调仓通知** | 跑 `ivw ops --as-of 2027-01-29` | 先确认 1 月计划已确认，再生成 2 月计划并推送 |
| 02-01 09:00 | 下月执行日 | 跑 `ivw morning --all --as-of 2027-02-01` | 推送 2 月执行清单 |

---

## 2. 环境准备（两个账户共用一次）

### 2.1 安装 CLI 并体检

```bash
.venv/Scripts/python.exe -m pip install -e .
.venv/Scripts/ivw.exe --help
```

### 2.2 同步真实历史行情（一次即可，供两个账户共享）

默认预设 `guard-4-515450-erp`（与基础版 `guard-4-515450` 同一批标的）的资金池是 `511270`（10 年地方债 ETF）、`515450`（标普 A 股大盘红利低波 50 ETF）、`518880`（黄金 ETF 华安）、`513100`（纳指 ETF 国泰）。含债仓策略需要至少 500 个交易日做预热与限速回放，所以历史从 2020 年开始拉：

```bash
# start 取 system.yaml 的 2020-01-01；end 取月末信号日
ivw data sync --account alpha --start 2020-01-01 --end 2026-12-31
ivw data check --account alpha --as-of 2026-12-31
ivw data snapshot --account alpha --as-of 2026-12-31 --sessions 500 --allow-missing
```

**盘中同步与收盘门禁**：交易日 15:00（`Asia/Shanghai`）前对真实数据源跑 `data sync` / `data snapshot` / `ops` / 生成信号计划会直接返回 `NOT_CLOSED`（退出码 1），不会把未完结的当日日 K 写进 `market.db` 或算进信号；盘中如需手工同步，请把 `--end` / `--as-of` 填**最近一个已收盘交易日**（例如 12-25 盘中填 `2026-12-24`）。收盘后（15:30 起）跑 `ops` 不带日期或带当天 `--as-of` 即可自动补刷当天收盘数据。

**`--allow-missing` 不能省**：实测真实行情下 515450 等标的上市晚于 2020-01-01，500 日窗口内有 36 个交易日缺条，`data snapshot` 与 `ops` 不带该参数会直接 `DATA_GAPS` 失败。东财交叉校验在部分网络下不可达会降级为 warning，不阻断；`data check` 与 `doctor` 还可能给出 `ACTIONS_SEED_MISSING`、`ACTIONS_DIVIDEND_MISSING`、`ACTION_MISSING` 警告——它们**不阻断计划（非 ERROR），但缺分红会直接扭曲信号**：511270 在 2026-12-17 除息 3.1246 元/份（未复权收盘 -2.50%），漏录 `seed.csv` 时策略会把这次除息当成暴跌，实测截至 12-24 的 60 日年化波动率从正确的 **2.30%** 虚增到 **5.66%**，`multi_cap` 目标权重里 511270 被算成 **26.06%**（正确为 **37.11%**）、515450 被推高约 **7.8 个百分点**。所以分红表必须在信号日前配好。

`data/` 下的 `market.db` 与 `data/snapshot/latest/` 是两个账户共享的，行情只需同步一次（除非 `beta` 绑定了不同预设或持有池外标的，那时再用 `ivw data sync --account beta` 补标的并重新生成快照）。

**公司行动（`seed.csv` 属本地文件，不进 git；用命令一键生成/更新，免手改 CSV）**：按 `DATA-NOTICE.md` 约定，公共仓库不分发第三方公司行动清单，因此 `.gitignore` 忽略整个 `data/actions/`（包括核对好的 `seed.csv`）。`data sync` 和 `data snapshot` 每次都会自动把本地 `seed.csv` 导入数据库与快照。

**一键初始化 / 更新 `seed.csv`（推荐，Agent 也能直接跑）**：

```bash
# 先预览（不碰任何文件）：看会新增多少、多少无变化、有没有冲突或 review 行
ivw data actions seed --preset guard-4-515450-erp --dry-run
# 确认摘要后正式写入本地 data/actions/seed.csv（也可把 --preset 换成 --account <id>）
ivw data actions seed --preset guard-4-515450-erp
# 写完让分红进入行情库与快照
ivw data sync --preset guard-4-515450-erp --end <最近已收盘交易日>
ivw data snapshot --preset guard-4-515450-erp --as-of <最近已收盘交易日> --sessions 500 --allow-missing
```

`data actions seed` 的合并与安全规则（默认起止取 `history_start` 至今天）：
- 自动从东财基金 F10 拉取分红送配，把干净的现金分红与拆分（`cash_dividend` / `split`）按 `(symbol, event_type, ex_date)` 幂等合并进 `seed.csv`（新行标 `source: manual`）。对 `guard-4-515450` 池 2020 年以来的分红实测正好生成 **35 笔**（511270 25 笔 + 515450 10 笔），`review_skipped` 与 `conflict_details` 均为空——**新电脑无需从旧电脑拷文件，自己跑这条命令即可重建同一份分红表**。
- **不覆盖人工修正、不删已有行**：已有 `seed.csv` 中的键若数值与 F10 不一致，保留已有值并列入 `conflict_details`（数量在 `conflicts`），由人核对后决定是否手动改；`added == 0` 时不重写文件（字节不变）。
- **不混入待审项**：`review` 行（非人民币分红、份额折算比例待确认、同除息日重复公告数值冲突）绝不写入 `seed.csv`，列入 `review_skipped` 交给人工确认；若已有 `seed.csv` 本身还含未核对草稿/`review` 行，命令直接报错（`ACTION_REVIEW_REQUIRED`）拒绝覆盖。每次写入前都会先用 `read_action_seed` 校验，全部通过才原子替换。
- 后续遇到除息跳水（`ACTION_MISSING`）或有新分红公告时：先重跑一次 `ivw data actions seed` 看 `added` / `conflict_details` / `review_skipped`；对 `review_skipped` 或 `conflict_details` 里的条目，对照基金公告原文人工处理后手动合并，再重新 `data sync` + `data snapshot`。
- `ivw data actions detect` 只生成价格候选，绝不要整份导入；`actions dividends` 只写待审草稿 `dividends_draft.csv`（不会自动合并，适合逐条人工核对场景）。`data actions import` 只写数据库不更新 `seed.csv`，后续 `sync`/`snapshot` 以 `seed.csv` 为准，因此日常维护请用 `data actions seed` 改 `seed.csv`，不要绕开它。

**月末更省事的做法**：直接跑 `ivw ops --as-of 2026-12-31 --observe`，它会自动对全部账户标的（加 `--observe` 时还并入全部观察候选标的）做 sync → check → snapshot → observe → notify，见第 9 节。注意 `--observe` 要求 `--as-of` 必须是上海时间当天且 15:00 后，不可补填历史日期。

### 2.3 日历与节假日

`src/ivw/calendar.py` 已内置上交所 2027 年休市安排，官方覆盖到 **2027-12-31**（`calendar_status()` 显示无警告）。2028 年官方安排公布后，需要把新的休市区间追加到 `SUPPLEMENTAL_CLOSURES` 并更新 `SUPPLEMENTAL_HOLIDAYS_THROUGH`。

---

## 3. 从卖出现有理财产品开始

### 3.1 先划清「哪些钱交给策略」

参考 `docs/INVESTOR.md` 的原则：**只录入打算交给策略的那部分**。生活费、备用金、自己玩的股票、打算留着的卫星仓全部留在外面；同一家券商账户里也可以只把一部分 ETF 份额算进策略。

| 你手里的东西 | 是否在策略内 | 卖出/到账时怎么处理 |
|---|---|---|
| 银行理财、债券基金、混合基金、定期 | 通常**不在** | 赎回是外部资金变动；**实际到账并转入证券/基金账户那天**，才作为初始本金或后续入金进入策略 |
| 已经持有的 511270 / 515450 / 518880 / 513100 | **在** | 不必先卖再买，按实际份额直接录入；如果与策略比例不符，下月计划会调 |
| 旧理财若要等到费率更低再赎回 | 不在 | 自行决定时机，系统不催；钱没到账前一律不录 |
| 已扣款待确认的申购 / 赎回在途 | 视作在途 | 用 `--pending-buy` / `--pending-sell`，确认后 `--settle`，**不记现金流** |

### 3.2 卖出前核对四件事

1. **持有期与赎回费**：不少理财/债基未满 7 天或 30 天有惩罚性费率，别为了赶 12-31 的信号日硬赎。
2. **到账日**：场外 T+1 ~ T+7、QDII 更久。钱未到证券/基金账户，就不是可用现金。
3. **到账金额**：实际到账常与赎回申请金额有零头差异，以 App 的可用现金为准。
4. **两个账户分别算**：`alpha` 的钱和 `beta` 的钱各自归各自的账户，不要合并记。

### 3.3 三种「开始」的选法

- **全到齐再开始**：12-30 前所有旧理财到账，两个账户各用实际可用现金 `ivw init`，12-31 直接产出完整的首次调仓计划。**最推荐**。
- **先到多少先开始多少**：12-30 只到一部分，先用这部分 `init` 并参与 12-31 信号；后续到账再按第 7.1 节记 `cashflow add --also-cash`，用 `gap --buy-only` 补仓，不倒填日期。
- **已有目标 ETF**：连同可用现金一起在 `init` 之后用 `holdings update --position` 录入实际份额（不要为了「统一现金起步」把已有 ETF 卖掉再买回）。

> **最重要的一条**：`ivw init` 生成的初始现金就是**期初本金（opening equity）**，**不要**再为这笔初始资金跑 `ivw cashflow add`。否则 `performance` 会把同一笔钱既算作期初权益、又算作期初后的外部流入，导致权益和净投入虚增一倍。只有**建账之后**新发生的工资入金、取款才记现金流。同理，收益统计起点默认自动取最早一份持仓快照，首次使用**不需要**跑 `ivw cashflow opening`；只有想人为指定更晚的起点时才用。

---

## 4. 建立两个实盘账户（12-30 或资金到账日）

### 4.1 账户目录与配置

目录名即账户 id（3–20 位小写字母/数字/连字符，字母开头）。分别创建：

```text
accounts/alpha/account.yaml
accounts/beta/account.yaml
```

`accounts/alpha/account.yaml`：

```yaml
id: alpha
label: 甲账户
role: primary
preset: guard-4-515450-erp
notify:
  channel: serverchan
  key_env: IVW_ALPHA_SERVERCHAN_KEY
```

`accounts/beta/account.yaml`（飞书应用机器人示例）：

```yaml
id: beta
label: 乙账户
role: primary
preset: guard-4-515450-erp
notify:
  channel: feishu
  app_id_env: IVW_BETA_FEISHU_APP_ID
  app_secret_env: IVW_BETA_FEISHU_APP_SECRET
  receive_id_env: IVW_BETA_FEISHU_RECEIVE_ID
  receive_id_type: chat_id
```

也可都用 Server 酱、各自一个 SendKey（`IVW_ALPHA_SERVERCHAN_KEY`、`IVW_BETA_SERVERCHAN_KEY`），或都用飞书 Webhook 各自一个 `webhook_env`。关键是**变量名必须不同**，密钥本身只放 `.env.local` 或系统环境变量，绝不写进 `account.yaml`、仓库、日志或聊天记录。

在 `.env.local` 补上对应真实值后，逐个试通：

```bash
ivw doctor --account alpha
ivw notify --account alpha --test
ivw doctor --account beta
ivw notify --account beta --test
```

`doctor` 只输出渠道名和变量名，不会打印密钥；`notify --test` 会真发一条测试消息，检查两人手机上是否分别收到。

### 4.2 生成初始全现金快照

假设 12-30 两人资金都到账，`alpha` 实际可用现金 300,000 元，`beta` 为 180,000 元：

```bash
ivw init --account alpha --capital 300000 --date 2026-12-30
ivw init --account beta  --capital 180000 --date 2026-12-30
ivw holdings show --account alpha
ivw holdings show --account beta
```

`init` 在快照已存在时不会覆盖（直接返回原路径）；要重录真实余额请用 `holdings set`（首次录入/全量替换）或 `holdings update`。若已有目标 ETF，例如 `alpha` 已持有 511270 共 500 份、现金 250,000 元：

```bash
ivw holdings set --account alpha --date 2026-12-30 --cash 250000 --position 511270=500
```

> `holdings set` 是完整覆盖：没动的持仓也要全部填，漏掉的会消失；清仓用 `--position CODE=0` 或 `--empty`。日常修正余额优先用 `holdings update`。

---

## 5. 月末信号日 2026-12-31（15:00 后）

### 5.1 一条命令跑完

```bash
ivw ops --as-of 2026-12-31 --observe --allow-missing
```

它会依次做：同步全部账户标的及观察候选标的行情 → `data check`（有 ERROR 就停止）→ 生成共享快照 → 为 12 个候选预设记录首次前瞻观察 → 对全部账户推送信号日调仓通知。

如果不想一次拉全部候选标的，可分步操作：

```bash
ivw data sync --account alpha --end 2026-12-31
ivw data check --account alpha --as-of 2026-12-31
ivw data snapshot --account alpha --as-of 2026-12-31 --sessions 500 --allow-missing
ivw observe --preset guard-4-515450-erp
ivw notify --all --as-of 2026-12-31 --dry-run   # 先预览，不联网
ivw notify --all --as-of 2026-12-31             # 正式投递
```

**为什么必须 15:00 后**：日 K 与净值要等收盘后才完整；数据缺失或过期时 `notify` 会被安全门 `blocked`，不会发假指引。

**为什么 12-31 别漏掉 `observe`**：首次必须在月末最后一个交易日、上海时间 15:00 后运行，不接受补填历史日期；漏掉这个月末不会补记，只会记录一次 gap 并从 1 月末开新链重新积累。

### 5.2 读懂推送消息与正式计划

每个账户会各自收到一条私人消息，含：信号日收盘更新、下一交易日（2027-01-04）执行、每个方向约多少元或多少份（场内整手）、其余不动、完成后请更新实际余额和持仓。若某账户本期无交易差额，返回 `no_trades` 不发消息，属正常。

查看完整计划文件：

```bash
ivw plan --account alpha --as-of 2026-12-31
ivw plan --account beta  --as-of 2026-12-31
```

产物在 `accounts/<id>/plans/2026-12-31/`：`plan.md`（人读）、`planned.csv`（订单表）、`plan.json`（含 `order_id`、`plan_hash`、`effective_date`、目标权重、预计费用、计划后现金、未达标原因）。如果因为改了持仓或参数需要重建，加 `--force`。

**发出的消息只是建议，不是成交**。下面才进入真正的建仓。

---

## 6. 第一个月分批建仓（2027-01-04 起）

### 6.1 执行日早上：今日执行清单

```bash
ivw morning --all --as-of 2027-01-04 --dry-run
ivw morning --all --as-of 2027-01-04
```

与信号日消息分开，只在执行日当天推送完整清单：账户名称、执行日、`plan_hash`、每笔的「名称（代码）」、方向、份额/金额、参考价/限价、预计费用、现金前后、场外金额指引与提示。非执行日返回 `not_due`，不会打扰。内置预设自 2027-01-01 起按执行日收盘价成交，早上收到清单后不必赶开盘，在当日收盘前完成即可（场内尾盘下单；场外基金 15:00 前提交按当日净值确认）。

### 6.2 两条分批建仓路线

#### 路线 A：`ivw fill` 按计划订单报实际成交（纯场内、推荐）

适合只按计划做场内四只 ETF 的情况。同一份计划可以**分多天、多次**调用 `ivw fill`，系统会在同一个持仓锁里累计部分成交，自动更新份额、现金、佣金并生成历史备份。

假设 `alpha` 的 2026-12-31 计划里有 3 笔买入订单（示意编号 `O-20261231-001` 债、`-002` 红利、`-003` 黄金），你打算分三天建仓：

```bash
# 1 月 4 日：先成交债和红利的一半，实际佣金 10 元
ivw fill --account alpha --date 2027-01-04 \
  --fill O-20261231-001=500@113.200 \
  --fill O-20261231-002=1000@1.350 \
  --fee 10

# 1 月 5 日：补齐债和红利的剩余，加买黄金，实际佣金 12 元
ivw fill --account alpha --date 2027-01-05 \
  --fill O-20261231-001=500@113.400 \
  --fill O-20261231-002=1000@1.342 \
  --fill O-20261231-003=200@10.120 \
  --fee 12

# 若还有订单没买完，1 月 6 日继续按同样方式补录
```

要点：

- `--fill ORDER[=SHARES][@PRICE]`：`ORDER` 可写 `order_id`、序号（如 `1`）或唯一匹配的代码；`=all` 或省略股数表示全量成交；省略 `@PRICE` 用计划参考价。累计成交不能超过计划股数。
- `--fee` 填本次实际佣金/税费总额；省略时按账户费率估算。**佣金已经在 `fill` 里扣过了，不要再记 `cashflow add`。**
- 日期不能早于计划执行日（2027-01-04），也不能早于当前快照；不能倒填到执行日前成交。
- 所有场内订单足额成交且计划不含场外/金额指引时，状态自动记为 `executed`；仍有未成交或含场外指引时记为 `partial`。**已确认 `executed` 的计划不能再继续 `fill`**，后续修正用 `holdings update`。
- `beta` 按同样方式用自己的账户与订单独立操作，不要串号。

#### 路线 B：`holdings update` 按 App 真实余额逐日报（场外/自由分批/行情变化大时）

买入当天收盘后，看券商/基金 App 的实际可用现金与份额，只报有变化的项：

```bash
# 1 月 4 日：买了 500 份 511270、1000 份 515450，实际现金 248,000 元
ivw holdings update --account alpha --date 2027-01-04 \
  --cash 248000 --position 511270=500 --position 515450=1000 \
  --if-hash <从 holdings show 读取的 holdings_hash>

# 1 月 5 日：又买了 500 份 511270、1000 份 515450、200 份 518880，实际现金 245,000 元
ivw holdings update --account alpha --date 2027-01-05 \
  --cash 245000 --position 511270=1000 --position 515450=2000 --position 518880=200 \
  --if-hash <新的 holdings_hash>
```

注意：`--position` 是**最终绝对份额**，不是当日增量；`--cash` 是**实际可用现金绝对值**（手续费和成交价已经体现在里面，不要重复扣费）。

买完后显式确认本月计划，绑定最新 `plan_hash`：

```bash
ivw holdings confirm --account alpha --date 2027-01-06 --status executed \
  --cash <最终实际现金> --position 511270=<份额> ... \
  --if-hash <从 holdings show 读取的 holdings_hash>
```

`status` 三选一：`executed`（已执行）、`partial`（只成交一部分）、`skipped`（已核对但主动跳过）。**三者任何之一都算「已确认」**；`skipped` 不改现金和份额的确认日期。若本期计划本来就没有买卖差额，可以直接 `ivw holdings confirm --account alpha --date <实际执行日> --status executed` 不带余额。

> **补确认必须显式带 `--date <实际执行日>`**：省略 `--date` 时命令取真实今天作为快照日期。事后补确认上月计划会把快照日期跳到今天，之后重跑信号日 `plan` 或 `run-due` 会报 `HOLDINGS_AFTER_SIGNAL`，`performance` 也会提示「已有晚于截止日的快照」。实测踩过这个坑。

> **必须在 1 月末信号日之前确认 1 月计划。** `run_due` 的逻辑是：上期计划已过执行日、仍未确认时，会暂缓为同一策略生成新计划，直到你补确认；`ivw doctor --as-of <日期>` 会给出 `WARN PLAN_UNCONFIRMED` 提醒。别让第一个月就卡住第二个月的调仓通知。

### 6.3 如果你用场外联接 / 混合渠道（可选）

把场外基金映射到策略方向，同一方向的多只产品加总计算，不要重复配置：

```bash
# 黄金联接 000216 映射到 518880 方向，持有 1632.65 份
ivw holdings update --account alpha --otc 000216:518880=1632.65
ivw quotes sync --account alpha
ivw report --account alpha
```

计划会进入 `mode=mixed`：场内标的照常给整手 `orders`，场外/金额估算产品给 `guidance.rows` 金额指引，两者共用同一预算与现金底线。执行时场内用 `fill`，场外按金额指引申赎，再用 `holdings confirm --status partial|executed` 收尾。

申购待确认、赎回未到账：

```bash
# 申购扣款后：现金 28000，申购 2000 元待确认，份额尚未增加
ivw holdings update --account alpha --date 2027-01-05 --cash 28000 --pending-buy p1:518880=2000
# 份额确认后：总份额 13300.25，结清 p1
ivw holdings update --account alpha --date 2027-01-07 --otc 000216:518880=13300.25 --settle p1
```

赎回方向对称用 `--pending-sell` / `--settle`。在途期间该方向冻结不调整；**在途与申赎都不是外部现金流**。

### 6.4 建仓完成的核对

```bash
ivw holdings show --account alpha
ivw report --account alpha
ivw gap --account alpha --json
ivw performance --account alpha --json
```

`report` 看资产现值、每项确认日期；`gap` 看按最新信号还差多少（`shortfalls` 会说明整手/最小交易额/现金底线导致的未调到位原因）；`performance` 此时刚开始跟踪，天数太短时 MWRR 会标 `short_period`，属正常，看累计收益金额和 TWRR 即可。

---

## 7. 1 月内的钱进出与收益跟踪

### 7.1 工资入金 / 追加资金（标准四步）

```bash
# 1. 钱还没到：只读预览，看这笔钱会买什么
ivw gap --account alpha --cash-change +10000 --json

# 2. 钱已实际到账：先拿 ledger_hash
ivw cashflow list --account alpha

# 3. 记账并同步快照现金（日期须严格晚于当前快照日）
ivw cashflow add --account alpha --date 2027-01-15 --amount 10000 \
  --note "工资" --also-cash \
  --request-id "alpha-20270115-salary" \
  --source agent --if-hash <ledger_hash>

# 4. 现金已写回，只看「补低配买什么」，不要再把 10000 加一次
ivw gap --account alpha --buy-only
```

- `--request-id` 保证幂等，同 id 重试返回 `duplicate: true`；金额/日期变了要换新 id，并先用 `cashflow void` 冲正原条目。
- 若你在报实际余额时**已经把这笔记进了快照现金**，用 `--already-in-cash`（与 `--also-cash` 互斥），不要重复加。
- 记错流水：`ivw cashflow void --account alpha --id <流水id> --note "记错" --if-hash <ledger_hash>`；当初带 `cash_applied` 的条目冲正时会自动反向调整快照现金。但冲正**不会把快照日期回退**，若误记了一笔日期偏晚的流水并已同步现金，冲正后需用 `holdings restore` 回到正确快照再按真实日期补报成交。
- `gap` / `report` 省略 `--as-of` 时取真实今天；交易日白天日 K 只更新到昨日，会出现 `DATA_STALE: 滞后 1 个交易日` 警告，属正常口径（收盘后或显式传 `--as-of <上一交易日>` 即消失）。

### 7.2 取钱 / 大额开销

```bash
ivw gap --account alpha --cash-change -20000 --json
```

负数只卖出够取款缺口的金额（先用超目标现金，再按高配减仓补足目标现金），不会卖其他高配方向去补低配。钱实际转出到银行卡那天再记：

```bash
ivw cashflow add --account alpha --date 2027-01-20 --amount -20000 \
  --note "装修" --also-cash --request-id "alpha-20270120-out" --if-hash <ledger_hash>
```

赎回在途未到账前**不记现金流**；钱到银行卡再记负数。

### 7.3 看收益（只读）

```bash
ivw performance --account alpha --json
ivw performance --account alpha --open
```

报告输出 `accounts/alpha/reports/performance.html`（自包含、内嵌 ECharts、无 CDN），首页是累计收益金额，净值曲线上出入金只打点不改曲线，TWRR / MWRR 可切，并叠加策略理论净值（依赖本地已保存的月度 `signal.json`），附年度成绩、流水与对账诊断。余额或现金流写入后，若台账或报告已存在会自动 best-effort 刷新。

口径速记：**TWRR** = 策略本身好不好（不受你何时入金影响）；**MWRR / 累计收益金额** = 你自己的钱赚了多少；累计收益金额 = 期末权益 −（期初权益 + 期间净流入）。和 App 收益对不上时，先 `ivw cashflow list` 查漏记的出入金。

数据缺失/过期时可经确认后运行 `ivw data sync --account alpha`、`ivw quotes sync --account alpha` 再重跑 `performance`。

---

## 8. 等待并接收下个月底的调仓通知（2027-01-29）

1. **月末前检查**：两个账户的 1 月计划都已确认（`holdings show` 里的 `confirmation` 对应 2026-12-31 计划），`ivw doctor --account <id> --as-of 2027-01-29` 无 ERROR，行情与场外报价在有效期内。
2. **2027-01-29 收盘后（15:00 后）**：定时任务是 `ivw ops --as-of 2027-01-29`，或手动跑同一条。它生成 2 月计划并给两个账户各推一条调仓消息。
3. **2027-02-01 09:00**：`ivw morning --all --as-of 2027-02-01` 推执行清单，按第 6 节执行并确认。
4. 此后的每个月循环一致：**月末信号日收消息 → 次一交易日收盘执行 → 月中只在有钱进出或实际持仓变化时更新 → 下个信号日前确认计划**。

---

## 9. 外部调度：Windows 任务计划程序 / cron

项目不内置常驻进程。一个账户只在一个运行环境负责推送，不要在两台机器对同一账户重复跑。

推荐直接用仓库自带的跨平台脚本 `scripts/live_run.py`（仅用 Python 标准库）：它先跑前置门禁（代码版本、收盘状态、分红 `seed.csv`、场内行情/快照、场外净值），门禁通过才继续；结果与日志写入 `out/logs/<role>-<日期>.log|json`，门禁失败即停并以非零退出码结束。

新建任务，「起始目录（Start in）」设为仓库根目录 `D:\Code\WorkSpace\ivw-portfolio`：

| 任务 | 触发时间 | 操作（PowerShell） |
|---|---|---|
| 每日收盘后数据 + 月末调仓提醒 | 每个工作日 15:35 | `& '.\.venv\Scripts\python.exe' scripts\live_run.py --role daily --deliver push --allow-missing` |
| 执行日清单 | 每个工作日 09:00 | `& '.\.venv\Scripts\python.exe' scripts\live_run.py --role morning --deliver push` |
| 月末前瞻观察（可选） | 每月最后交易日 15:50 | `& '.\.venv\Scripts\ivw.exe' ops --as-of (Get-Date -Format yyyy-MM-dd) --observe --allow-missing` |

说明：

- `--deliver push` 走账户 `notify` 推送渠道；没配推送 Key 可改 `--deliver chat`（消息正文与 JSON 落盘到 `out/logs/`，供 Agent 或人工查看）或 `--deliver none`（仅落盘日志）。
- 非交易日（周末与上交所休市日，含元旦/春节/国庆等休市的周一至周五）`ops` / `preflight` 直接返回 `status: "not_session"`、退出码 0，不拉行情、不写快照也不推送；交易日里的非信号日只更新数据/快照、不发消息；非执行日 `morning` 返回 `not_due`、退出码 0。消息按账户+执行日+`plan_hash` 去重，重复运行不会刷屏。
- **盘中会被拦截**：交易日 15:00 前对真实数据源跑 `ops`、`data sync`、`data snapshot` 或生成信号/计划会返回 `NOT_CLOSED`（退出码 1），不会把半截日 K 写进库或算进信号；所以收盘任务定在 15:35。
- `ops` 内置前置门禁：代码落后且工作区干净时自动 `git pull --ff-only`（`pyproject.toml` 变更自动重装依赖；策略哈希变化只提示不覆盖已出计划）；**若自动更新改到了 `src/` 或 `pyproject.toml`，本次会以 `CODE_UPDATED_RESTART_REQUIRED` 阻断（避免旧进程用旧代码写数据/出计划却报新版本），`scripts/live_run.py` 会自动用新进程重跑一次**；`seed.csv` 有新公告干净分红自动合并；场外净值（持仓 + `preferences` 场外代码）自动刷新并按滞后上限校验（刷新接口失败但旧净值仍在允许滞后内时给 WARN `QUOTES_REFRESH_FAILED` 且不记 `quotes_synced`；超滞后仍 ERROR 阻断）；多账户时自动跳过 `demo`（`push`/`chat`/`none` 一致）。若仍报 `DATA_STALE` / `DATA_MISSING`，可稍后重跑，或先 `ivw preflight --mode signal --account <id> --repair` 看具体哪一项。
- Linux/macOS cron 等价示例：`35 15 * * 1-5 cd /path/to/ivw-portfolio && .venv/bin/python scripts/live_run.py --role daily --deliver push --allow-missing`；`0 9 * * 1-5 ... --role morning --deliver push`。
- 月末当天 `--role daily` 与 `--observe` 已错峰（15:35 与 15:50）；更简单的做法是月末当天只手动跑一次带 `--observe` 的 `ops`。`--observe` 只能当天运行，不接受补填，`--as-of` 必须是上海时间今天。
- 若两个账户绑定了不同预设或池外标的，`ops` 不带 `--account` 会取所有账户标的并集；只跑单个账户时加 `--account <id>`（`live_run.py` 同样支持）。
- 手机端也可以由 WorkBuddy / 豆包 Agent 在对应日期直接调同样的命令；无推送 Key 的 Agent 托管模式见第 12 节，定时 Skill 见 `skills/ivw-live-runner/SKILL.md`。

---

## 10. 报错与状态速查

| 代码 / 状态 | 含义 | 怎么破 |
|---|---|---|
| `NOT_SIGNAL_DATE` / `NOT_SESSION` | `plan`/`signal` 的 `--as-of` 不是月末最后一个交易日 / 不是交易日 | 用报错提示的正确信号日；不确定就跑 `run-due` |
| `DATA_MISSING` / `DATA_STALE` | 行情或场外报价缺/过期 | `ivw data sync --account <id>`、`ivw data snapshot --account <id> --as-of <日> --sessions 500 --allow-missing`、`ivw quotes sync --account <id>`，再重跑；交易日白天出现「滞后 1 个交易日」属正常 |
| `DATA_GAPS` | 500 日窗口内部分标的上市较晚导致缺条 | `data snapshot` 与 `ops` 都加 `--allow-missing` 显式排除，不要手工补造行情 |
| `HOLDINGS_MISSING` | 该账户还没有 `holdings.json` | 先 `ivw init --account <id> --capital <金额> --date <日>` |
| `HOLDINGS_AFTER_SIGNAL` | 快照日期晚于信号日 | 不要用未来/信号日后快照去套当月计划；按真实日期走 `gap` 或等下个信号日 |
| `HOLDINGS_STALE` / `CASHFLOW_STALE` | 期间文件被改过 | 重新 `holdings show` / `cashflow list`，重算新值并再次确认后带新 hash 写入 |
| `PLAN_STALE` | 持仓、信号、报价或个人参数变了，旧计划失效 | 看清变化后 `ivw plan --account <id> --as-of <信号日> --force`（或按新余额走 `holdings update`） |
| `HOLDINGS_INVALID: partial updates must not predate...` | 局部更新日期早于当前快照 | 用真实发生日，或先 `holdings update --cash <实际现金>` 校正 |
| `CASHFLOW_INVALID: ... pass --already-in-cash` | 流水日期不晚于当前快照 | 快照现金已含这笔用 `--already-in-cash`；否则先 `holdings update --cash` 再核对 |
| `NOTIFY_SECRET_MISSING` / `NOTIFY_DELIVERY_FAILED` | 渠道凭证缺失或投递失败 | 检查 `.env.local` 变量名与值；`ivw notify --account <id> --test` 重试 |
| `NOTIFY_BUSY` | 同账户并发推送 | 等上一轮结束，避免多机同时跑 |
| `ACTION_REVIEW_REQUIRED` | 导入了未人工核对的分红草稿 | 核对基金公告后把 `source` 改为 `manual` 再合并进 `seed.csv` |
| `PERFORMANCE_INVALID: no holdings snapshot on or before...` | `as-of` 早于首份快照或建账日 | 把 `--as-of` 调到首份快照当天或之后 |
| `WARN PLAN_UNCONFIRMED` / `HOLDINGS_STALE` | 上期计划执行日已过仍未确认，`run-due` 暂缓新计划 | 显式带日期 `ivw holdings confirm --account <id> --date <实际执行日> --status executed/partial/skipped`，补确认后下月 `PLAN_DUE` 恢复 |
| `blocked(PLAN_STALE: 持仓快照已变化)` | 执行日成交后再补发 `morning` 清单 | 清单只在成交前可发；成交后清单已失效，按实际余额报数即可 |
| `blocked(SYNTHETIC_DATA)` | 用了 `--source fixture` 合成行情 | 正式实盘不要带 `fixture`，更新真实行情后重跑 |

---

## 11. 备份与长期维护

- 除 `accounts/demo/` 外，真实 `accounts/*/`、`data/`（含 `data/actions/seed.csv`）、`out/`（含 `out/forward/`、`out/signals/`）和 `.env.local` 都被 `.gitignore` 排除，**不会随 git 同步或提交**（`seed.csv` 不进库是 `DATA-NOTICE.md` 的分发约定，不是漏配）。
- 两位使用者各自备份自己的 `accounts/<id>/`（含 `holdings.json`、`history/`、`plans/`、`state/`、`reports/`、`quotes.json`）；公共部分另备份 `config/`、`data/market.db`、`data/snapshot/latest/`、`data/actions/seed.csv`、`out/forward/`、`out/signals/`、`.env.local`。其中 `data/actions/seed.csv` 是人工核对好的分红表（几 KB，重录最费劲，**优先私有备份**）；`out/signals/` 存了各月 `signal.json`（`ivw performance` 理论净值叠加的输入）与策略级 `run-due` 去重状态 `state.json`，漏备份会让恢复后的收益报告缺理论曲线依据。
- 恢复演练见 `docs/HOLDINGS.md#备份账户和演练恢复`：在独立目录按原路径还原，用同一 `--as-of` 与 `--source` 比对 `holdings_hash`、权益与报价日期。注意 `history/` 文件名前缀是**写入时间戳**（如 `20261225-090443-xxxx.json`）而非快照业务日期，找某一天的备份要用 `ivw holdings show --account <id> --snapshot <文件名>` 逐个核对。
- 每年上交所官方节假日安排发布后，更新 `src/ivw/calendar.py` 的 `SUPPLEMENTAL_CLOSURES` 与 `SUPPLEMENTAL_HOLIDAYS_THROUGH`（当前覆盖至 2027-12-31；`calendar_status()` 会在截止前 60 天开始给出 warning，逾期后退化为「周一至周五」假设）。

### 11.1 换电脑 / 别的电脑拉项目（`git clone` / `git pull`）怎么接

`git pull` 只会带来代码、文档、`config/`、`accounts/demo/` 和本节的说明，**不会**带来行情库、分红表、真实持仓或通知密钥。新电脑按下面分类补齐即可：

| 内容 | git 里有没有 | 在新电脑上怎么获得 |
|---|---|---|
| 代码（含 `ops` 节假日短路、`plan.md` 推荐 `fill`）、`config/`、`accounts/demo/`、文档 | ✅ 有 | `git clone` 或 `git pull` 自动拿到 |
| `data/actions/seed.csv`（已核对分红表） | ❌ 无（`DATA-NOTICE.md` 约定） | **首选：新机一条命令自建，无需拷文件**：`ivw data actions seed --preset guard-4-515450-erp`（自动从公开 F10 拉取并幂等写入同一份 35 笔分红）。若你在旧机手工改过分红数值，或返回里 `conflict_details`/`review_skipped` 非空，则从旧机私下拷贝 `seed.csv` 或按公告核对后合并 |
| `data/market.db`、`data/snapshot/`（行情库与快照） | ❌ 无（公开行情） | 新机本地拉取重建（见下方命令），不用从旧电脑拷大文件 |
| `.env.local`（Server 酱 / 飞书密钥） | ❌ 无（密钥安全） | 每台电脑各自配置，绝不提交 git；Agent 托管模式（第 12 节）根本不需要它 |
| 真实 `accounts/<id>/`（持仓、计划、现金流台账 `state/cashflows.json`） | ❌ 无（个人隐私） | **全新起步**：在新机按第 4 节 `ivw init` 各自建账。**换主力机接管已有账户**：见下方迁移顺序 |

**场景 A：新电脑从零建自己的账户（两人各管各电脑 / 云电脑全新部署，最常见）**
1. 装依赖并安装本机包：`python -m venv .venv` 后 `.venv/Scripts/python.exe -m pip install -e .`（Windows）/ `.venv/bin/python -m pip install -e .`（macOS/Linux）。
2. 一条命令生成 `seed.csv`（无需拷文件、无需手改 CSV）：
   ```bash
   ivw data actions seed --preset guard-4-515450-erp
   ```
   返回 JSON 中 `conflict_details` 或 `review_skipped` 若不为空，先按 2.2 节人工核对处理再继续（`guard-4-515450` 默认范围实测两者均为空）。
3. 拉公开行情、导入分红并生成快照（`<最近已收盘交易日>` 盘中取上一交易日、收盘后取当天）：
   ```bash
   ivw data sync --preset guard-4-515450-erp --start 2020-01-01 --end <最近已收盘交易日>
   ivw data check --preset guard-4-515450-erp --as-of <最近已收盘交易日>
   ivw data snapshot --preset guard-4-515450-erp --as-of <最近已收盘交易日> --sessions 500 --allow-missing
   ```
4. 配 `.env.local`（两人各用自己的环境变量名），按第 4 节建自己的 `accounts/<id>/`、跑 `doctor` 与 `notify --test`。**若走无推送 Key 的 Agent 托管模式，第 4 步改成按第 12 节写不含 `notify` 的 `account.yaml` 并 `ivw init` 即可，不需要 `.env.local`。**

**场景 B：换主力电脑接管已经在跑的真实账户（不是另起炉灶）**
1. **先在旧电脑停用相关定时任务**（`ops`、`notify`、`morning` 或 Agent 定时任务），避免两台同时写同一账户或重复推送。
2. 从旧电脑私下拷贝以下目录/文件到新电脑的**相同相对路径**：
   - `accounts/<真实id>/` 整个目录（含 `account.yaml`、`holdings.json`、`history/`、`plans/`、`state/`、`quotes.json`；`state/cashflows.json` 是收益现金流台账，漏了收益就断档）；
   - `data/actions/seed.csv`（也可以在新机跑 `ivw data actions seed` 重建，但若旧机有人工改过的分红值则以拷文件为准）；
   - `out/signals/`（理论净值曲线的历史 `signal.json` 与策略提醒去重 `state.json`）；若新机还要接着记录前瞻观察，再带上 `out/forward/`（观察链不可事后补造，不带就等于从新机重新开始新序列）。
3. 行情库 `market.db` 和 `data/snapshot/` 可以一并拷过去，也可以在新机按场景 A 第 3 步重拉（重拉公开行情即可，分红由 `seed.csv` 自动导入）。
4. 配好通知（`.env.local` 或第 12 节无密钥 Agent 模式），跑 `ivw doctor --account <id>` 和 `ivw performance --account <id>` 核对持仓与净值无误后，再在新机启用定时任务。

**两条纪律**：
- **同一个真实账户只在一台电脑上跑定时任务**（与第 9 节一致）。两台同时跑 `ops`/`notify` 会造成重复推送、`PLAN_STALE` 或状态分叉。
- 本次把 `accounts/feishu`、`accounts/serverchan` 移到 `.workbuddy-ai/notify-test-accounts/` 只动了**本机本地目录**（它们本来就不在 git 里）。新电脑 `git clone` 本来就没有这两个目录；若另一台电脑以前手动建过同名测试目录，需在那台电脑本地同样移出 `accounts/`。

---

## 12. 无推送 Key 的 Agent 托管模式（豆包工作云电脑 / 云主机 + Agent 自带定时）

**适用场景**：项目部署在云电脑（如豆包工作云电脑）或云服务器上，由平台上的 AI Agent（豆包、WorkBuddy 或任何支持「定时任务 / 自动化」的 Agent）托管。
- **不配 Server 酱 / 飞书推送 Key，不装 Windows 任务计划程序或 crontab**，也不需要 `.env.local`。
- 用 **Agent 平台自带的定时功能**在固定时间唤醒 Agent；Agent 只做「薄胶水」：跑一条统一的 `ivw` 命令，按返回 JSON 的 `status` 分支把 `message` 原文转述给你（或保持安静）。所有时效门禁、自动修复与计算都在 CLI 内完成，**规则升级只需 `git pull` 代码，云电脑上的定时 Prompt 不用改**。
- 完整的薄胶水角色规范见 git 跟踪的 **`skills/ivw-live-runner/SKILL.md`**（可复制/软链到 Agent 技能目录）；下面给出可直接粘贴到豆包/WorkBuddy 定时任务的最简 Prompt 模板。
- 与第 9 节（推送/系统定时模式）互斥二选一：同一账户不要两边同时定时跑。

### 12.1 账户怎么配：不写 `notify` 块即可

`accounts/<id>/account.yaml` 最小只要 4 个字段（**故意不写 `notify`**）：

```yaml
id: alpha
label: 甲账户
role: primary
preset: guard-4-515450-erp
```

- `doctor` 会显示 `OK notify env: skipped (notify is not configured)`，`doctor` 退出码只取决于真实 ERROR。
- 初次建仓仍用 `ivw init --account alpha --capital <金额> --date <资金到账日>`（初始本金不记现金流）。`account.yaml` 由 Agent 用文本写好即可（只有持仓 `holdings.json`、现金流台账等运行状态禁止手改，必须走 `ivw` 命令）。
- **Agent 模式必须知道的状态语义**：
  - `ivw notify ...` 和 `ivw morning ...` **不带 `--dry-run`** 时会真实投递推送：没配 `notify` 时返回 `unconfigured`（显式 `--account` 时退出码 1）。所以在本模式下**永远不要不带 `--dry-run` 调 `notify` / `morning`**。
  - **`notify --dry-run` / `morning --dry-run` 现在无需 `notify` 配置也能渲染正文**（本次新增能力）：它们会走完与正式推送完全一致的安全门（数据有效性、计划是否失效 `PLAN_STALE`、持仓是否已变化、是否已确认等），把准备好的消息放进返回 JSON 的 **`message`** 字段（`title` 是标题），状态为 `status: "would_send"`、`channel: null`。
  - 预览**不发任何网络请求、不写推送去重账本**（`state/notify.json` 不会生成），所以同一期重复预览不会消耗「已发送」资格，随时可重看。若触发安全门返回 `status: "blocked"`（退出码 1），说明计划已过期或数据有问题，Agent 应把 `error_code` 如实告诉你，而不是把旧计划当建议发出来。

### 12.2 云电脑首次搭建（傻瓜四步，无需拷 `seed.csv`、无需 `.env.local`）

把下面这段直接交给云电脑上的 Agent，让它在你的仓库目录执行（`<仓库路径>` 换成实际目录）：

1. 安装环境：`python3 -m venv .venv`（Windows 为 `python -m venv .venv`）+ `.venv/bin/python -m pip install -e .`（Windows 为 `.venv\Scripts\python.exe -m pip install -e .`）。以下用 `ivw` 指代虚拟环境里的可执行文件（Linux 为 `.venv/bin/ivw`，Windows 为 `.venv\Scripts\ivw.exe`）。
2. 一条命令完成 `seed.csv` 生成 + 行情同步 + 数据校验 + 快照（`<最近已收盘交易日>`：15:00 前不含今天，收盘后含今天）：
   ```bash
   ivw --root <仓库路径> preflight --preset guard-4-515450-erp --as-of <最近已收盘交易日> --repair --allow-missing --code-policy check
   ```
   它内部依次执行 `data actions seed` 合并干净分红（正常得到 35 笔）、`data sync`、`data check`、`data snapshot`（500 日）并复核；返回 `status: "ok"` 即数据层就绪。若 `blocked`，按 `blocked_code` 处理：`SEED_REVIEW_REQUIRED` / `SEED_CONFLICT` 把 `review_skipped` / `conflict_details` 列给用户人工确认（不要自行编数）；`DATA_GAPS` 检查是否漏传 `--allow-missing`。也可以分步手动跑 `data actions seed` → `data sync` → `data snapshot`（见 2.2 节）。
3. 按 12.1 写好你的 `accounts/<你的id>/account.yaml`（不含 `notify`），然后建仓并体检：
   ```bash
   ivw --root <仓库路径> init --account <你的id> --capital <初始现金> --date <实际到账日>
   ivw --root <仓库路径> doctor --account <你的id>
   ```
   `doctor` 无 ERROR 即完成。仓库自带的 `accounts/demo/` 演示账户在存在其他真实账户时会被 `ops`（所有交付模式）与 `scripts/live_run.py` 的 morning 角色自动跳过，不用管它。

### 12.3 在 Agent 平台建两条定时任务（可直接复制 Prompt）

在豆包工作 / WorkBuddy 等平台的「定时任务 / 自动化」里新建下面两条任务。把 `<仓库路径>`、`<你的id>`（有两个账户就写 `<你的id1>, <你的id2>` 并在模板里循环）替换成实际值后**整段作为任务指令粘贴**。

#### 任务一：收盘后数据更新 + 信号日调仓提醒（每个工作日 15:35 触发）

定时规则：每周一至周五 **15:35**（非交易日命令返回 `not_session` 自动静默）。Prompt 模板（薄胶水：所有规则在 CLI 里）：

```text
你是 IVW 实盘账户的定时助手。仓库根目录为 <仓库路径>，下文中的 ivw 均指可执行文件绝对路径 <ivw可执行文件绝对路径>（例如 <仓库路径>/.venv/bin/ivw）。你只负责运行命令并按 JSON 结果分支回复，不要自己判断交易日/数据新旧，也不要修改持仓或替用户下单。

1. 取今天日期 TODAY（YYYY-MM-DD，上海时间）。运行：
   ivw --root <仓库路径> ops --as-of TODAY --allow-missing --deliver chat --code-policy auto
   （把 TODAY 替换为实际日期字符串；多个真实账户会全部处理并自动跳过 demo，无需 --account）
2. 解读返回 JSON（stdout）与退出码：
   - 顶层 status == "not_session"：今天休市，不打扰用户，简短结束（平台支持静默则静默）。
   - 顶层 status == "blocked" 且 blocked_code == "CODE_UPDATED_RESTART_REQUIRED"：自动更新了程序本身（src/ 或 pyproject.toml），本次已安全阻断；把同一条命令原样再跑一次（新进程会用新代码，最多重试一次）。
   - 顶层 status == "blocked"（其他）：不要给任何买卖建议。回复用户「今日前置检查未通过，已暂停调仓提醒：<blocked_code> <blocked_message>」，并列出 preflight.checks 中 level=="ERROR" 的项；若提到 SEED_REVIEW_REQUIRED / SEED_CONFLICT 请把 review_skipped / conflict_details 摘要附上请用户核对。
   - 退出码非 0 且非上面情况：把 stderr / blocked_message 告诉用户并建议稍后重跑，不要编造调仓内容。
   - 顶层 status == "ok"（或 preflight.status == "warnings"）：遍历 delivery.accounts[]：
     · status == "would_send"：今天是信号日且有调仓计划。把 title 和 message 原文发给用户作为本月调仓提醒，并补一句「执行日见 effective_date，明早 9:00 会发执行清单」。若用户要限价和 order_id 明细，运行 ivw --root <仓库路径> plan --account <该账户id> --as-of TODAY，把 orders 列成表格（direction、symbol、shares、price_ref、limit_price、order_id）。
     · status == "action_required"：非信号日但有待处理事件（如 HOLDINGS_STALE 上期调仓未确认会卡住下月计划、DRIFT_ALERT 偏离超阈值）。把 message 简短转告用户并给修复提示（如补确认上期计划或报当前实际持仓）。
     · status == "blocked" 或 "failed"：把 error_code / error 告诉用户并给修复建议，不要编造金额。
     · status 为 no_action / no_trades / not_due / expired / already_confirmed：本期无需提醒，保持安静，不要每天发行情汇报。
   - 如果 preflight.checks 里有 WARN（例如 CODE_BEHIND 代码落后、CALENDAR_HOLIDAYS 休市表将过期）且今天没有 would_send，只用一句话顺带提醒该 WARN 的 message，不要展开。
3. 重复触发不会刷屏：ops --deliver chat 已按事件键去重，同一期第二次运行会返回 no_action；用户要求重发时才加 --force 重跑。

安全底线：绝不运行不带 --dry-run 的 notify / morning（除非账户已配置 notify 且明确使用 --deliver push 模式）；绝不运行 holdings set/update/confirm、fill、cashflow 写命令（除非用户在对话里另行明确确认）；绝不把 fixture 合成数据当实盘建议。
```

> 备注：`ops --deliver chat` 已内置完整前置门禁（代码 auto 更新、收盘 `NOT_CLOSED` 拦截、`seed.csv` 联网校验与干净分红自动合并、场内同步/校验/快照、场外净值刷新）与信号日计划生成（内部 `run_due`），并在 `accounts/<id>/plans/<信号日>/plan.json|plan.md` 落盘，无需 Agent 再手工跑 `data sync` / `notify --dry-run` / `doctor`。想走推送渠道时把 `--deliver chat` 换成 `--deliver push`（需配 `notify`）；想静默只落盘用 `--deliver none`。

#### 任务二：执行日早上「今日执行清单」（每个工作日 09:00 触发）

定时规则：每周一至周五 **09:00**。Prompt 模板：

```text
你是 IVW 实盘账户的早盘助手。仓库根目录为 <仓库路径>，下文中的 ivw 均指可执行文件绝对路径 <ivw可执行文件绝对路径>（例如 <仓库路径>/.venv/bin/ivw）。管理的真实账户：<你的id>（多个就逐个处理）。你只读取并回复消息，绝不修改持仓或投递推送。

1. 取今天日期 TODAY（YYYY-MM-DD，上海时间）。
2. 先跑盘前门禁（不要传 --as-of；它自动以上一交易日为数据校验目标，检查代码/分红/行情快照/场外净值）：
   ivw --root <仓库路径> preflight --mode morning --code-policy auto
   读取返回 JSON 的 status：
   - "not_session"：今天休市，静默结束。
   - "blocked" 且 blocked_code == "CODE_UPDATED_RESTART_REQUIRED"：把同一条 preflight 命令原样再跑一次（新进程用新代码），最多重试一次。
   - 其他 "blocked"：把 blocked_code 与 blocked_message 告诉用户（并简述 preflight.checks 中 ERROR 项），停止，不要发执行清单。
3. 对每个真实账户运行（把 TODAY 替换为实际日期）：
   ivw --root <仓库路径> morning --account <你的id> --as-of TODAY --dry-run
   读取 accounts[0]：
   - status == "would_send"：今天正是执行日且计划尚未确认！把 message 原文发给用户作为【今日执行清单】，并追加提醒：「内置预设按执行日收盘价成交，不必赶开盘，尾盘前（场外 15:00 前）完成即可。下单请自行在券商 App 按限价/市价判断（注意 QDII 溢价、涨跌停与停牌）。成交后回来告诉我每笔实际成交股数和价格，或告诉我当前持仓份额与可用现金，我会帮你记录。」
   - status 为 not_due / no_plan / already_confirmed / no_action：今天不是执行日或已处理完，保持安静（平台支持静默则不输出）。
   - status == "blocked"：把 error_code 与 error 告诉用户并说明为什么不能发旧清单（例如部分成交后持仓变化导致 PLAN_STALE），建议直接报 App 实际持仓更新，不要重发过期订单表。

安全底线：绝不运行不带 --dry-run 的 morning / notify（账户已配 notify 且走推送模式除外）；绝不执行 holdings 写入命令。
```

> 配了推送 Key 走渠道时，系统级定时器直接跑 `scripts/live_run.py --role morning --deliver push`（内部先 `preflight --mode morning`，通过才发 `morning`）；无 Key 的 Agent 托管按上面模板用 `--dry-run` 拿正文回复。

### 12.4 日常对话配合（钱进出、报成交、看收益）

在这个模式下，你跟 Agent 的普通对话完全沿用原有场景，**不需要任何推送配置**：
- **报成交 / 报实际持仓**：告诉 Agent「我买了多少、花了多少现金」，Agent 按项目 skill 先 `holdings show` 拿 `--if-hash`、给你看新旧对照、你确认后再执行 `ivw fill` 或 `ivw holdings confirm --date <实际执行日> --status ...`。全部确认后，早盘 `morning --dry-run` 会自动变成 `already_confirmed` 不再提醒你。
- **工资入金 / 取钱**：沿用 `gap --cash-change` 预览 → 实际到账后 `cashflow add --also-cash --request-id ...` 记账 → `gap --buy-only` 给买入建议（详见第 7 节）。
- **看收益**：让 Agent 跑 `ivw performance --account <id> --json`（或生成 HTML 后给你文件路径；**云电脑无桌面浏览器时不要加 `--open`**，让 Agent 直接读 `--json` 汇报累计收益金额、TWRR、MWRR 和跟踪偏离）。
- **唯一需要跨机留意的东西**：`ops --deliver chat` 的对话去重记录在 `accounts/<id>/state/run_due.json`（同一台机器/同一个 `accounts/` 目录才生效）。**不要在两台云电脑/两台机器上对同一个账户同时开启这两组 Agent 定时任务**，否则同一个信号你会收到两遍对话提醒；换主力机时按 11.1 节整体迁移 `accounts/<id>/`（含 `state/`）。

- 项目仅用于量化研究与技术学习，不构成投资建议；历史回测不预示未来收益，调仓订单全部由本人人工执行。
