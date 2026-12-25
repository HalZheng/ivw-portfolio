# 实盘全流程实际输出示例

本文件是修复 bug 后重跑一轮回归时**实际执行命令与真实输出**的摘录。行情为 2020-01-01 ~ 2026-12-24 真实日 K，两个 mock 上班族账户在隔离 `--root` 工作区中运行，测试后已删除。背景与问题清单见 `docs/E2E-DRYRUN-FINDINGS.md`，操作口径见 `docs/GO-LIVE-GUIDE.md`。

- `mock-a`：30 岁，卖旧理财到账 24 万 + 原有 518880 共 3000 份，10 月工资入金 18,000
- `mock-b`：27 岁，赎回短债理财 12 万全现金起步，10 月工资 12,000、取房租 20,000
- 所有命令在仓库根目录执行，省略 `--root`；通知投递用内存渠道桩，未向外部渠道发消息

---

## 一、不同时间点的通知实际例子

### 1. 信号日 09-30：`notify --dry-run`（发什么、发给谁）

```bash
ivw notify --all --as-of 2026-09-30 --dry-run
```

`mock-a` 的实际消息（状态 `would_send`，去重键 `PLAN_DUE:2026-10-08:6cb2f87ed9901b07`）：

```text
9 月 30 日收盘更新 · 下一交易日 10 月 8 日

- 黄金ETF（518880）：卖出 900 份，约 7,800 元
- 10年地方债ETF（511270）：买入 900 份，约 109,400 元
- 标普A股大盘红利低波50ETF（515450）：买入 60,400 份，约 85,200 元
- 纳指100ETF（513100）：买入 9,200 份，约 21,600 元

注意：ACTIONS_MISSING: no corporate actions for this universe; dividends and splits are ignored, so ex-dividend drops may distort weights

等资金可用再买。完成后请更新实际余额和持仓，部分成交也按实际填。
```

`mock-b` 同日收到的是全现金起步的四笔买入（511270 400 份、515450 27,200 份、513100 4,100 份、518880 900 份），去重键 `PLAN_DUE:2026-10-08:0c9e7790d1cbb6ca`。两个账户按 `plan_hash` 独立。

### 2. 信号日真实投递与重复运行（去重）

```bash
ivw notify --all --as-of 2026-09-30      # 第一次
ivw notify --all --as-of 2026-09-30      # 第二次
```

```text
第一次：mock-a sent, mock-b sent
第二次：mock-a already_sent, mock-b already_sent
```

回执落在 `accounts/<id>/state/notify.json`，只有渠道业务成功才记 `sent`。

### 3. 渠道测试消息：`notify --test`

```bash
ivw notify --account mock-a --test
```

```text
status: sent
title: 模拟上班族甲 · ivw 通知测试
这是一条来自 ivw 的测试消息，用于确认推送渠道可用。
账户：mock-a
时间：2026-12-25 09:39:06 +0800
```

若 SendKey 填错，实际返回 `NOTIFY_DELIVERY_FAILED: HTTP 400: [AUTH]错误的Key`，不会记 `sent` 回执，修好凭证后重跑即可。

### 4. 执行日 10-08 09:00：`morning` 今日执行清单（修复后）

```bash
ivw morning --all --as-of 2026-10-08 --dry-run
```

`mock-a` 的实际清单（去重键 `MORNING_DUE:2026-10-08:6cb2f87ed9901b07`）：

```text
**模拟上班族甲（mock-a）· 2026-10-08 今日执行清单**
plan_hash：`6cb2f87ed9901b07`｜现金 240,000.00 → 计划后 31,461.00 元

【今日调仓】
- 黄金ETF（518880）：卖出 900 份，参考价 8.633 / 限价 8.547，约 7,769.70 元，预计费用 5.00 元（O-20260930-001）
- 10年地方债ETF（511270）：买入 900 份，参考价 121.548 / 限价 122.763，约 109,393.20 元，预计费用 54.70 元（O-20260930-002）
- 标普A股大盘红利低波50ETF（515450）：买入 60,400 份，参考价 1.410 / 限价 1.424，约 85,164.00 元，预计费用 42.58 元（O-20260930-003）
- 纳指100ETF（513100）：买入 9,200 份，参考价 2.352 / 限价 2.376，约 21,638.40 元，预计费用 10.82 元（O-20260930-004）

【重要提示】
- ACTIONS_MISSING: no corporate actions for this universe; dividends and splits are ignored, so ex-dividend drops may distort weights

按限价挂单并核对实际成交；完成后用 `ivw fill` 或 `ivw holdings confirm` 更新实际余额和持仓。
```

对比修复前：原本每笔订单后面还会多出一行「补约 109,393.20 元（场外/金额指引）」等 4 行重复内容；现在 `含场外/金额指引 = False`，`预计费用` 出现次数 = 订单数 4。飞书卡片与文本共用同一份 `actions`，一并修复。

成交后再跑同一条命令：

```text
mock-a already_confirmed (holdings already confirm this plan)
mock-b already_confirmed (holdings already confirm this plan)
```

### 5. 10-30 信号日：无交易差额不发消息

```bash
ivw notify --all --as-of 2026-10-30 --dry-run
```

```text
mock-a  no_trades   plan has no trade adjustments
mock-b  would_send  模拟上班族乙 · 11 月 2 日调仓提醒
                    PLAN_DUE:2026-11-02:bf9ed198209afe69
```

`mock-b` 的消息正文：

```text
10 月 30 日收盘更新 · 下一交易日 11 月 2 日

- 纳指100ETF（513100）：卖出 300 份，约 671.70 元
- 标普A股大盘红利低波50ETF（515450）：买入 1,300 份，约 1,900 元
- 黄金ETF（518880）：买入 300 份，约 2,400 元

其余不动。
...
```

### 6. 11-02 执行日：`no_action` 与清单

```bash
ivw morning --all --as-of 2026-11-02 --dry-run
```

```text
mock-a  no_action    plan has no trade adjustments
mock-b  would_send   MORNING_DUE:2026-11-02:bf9ed198209afe69
```

`mock-b` 清单（含现金前后、参考价/限价、预计费用、订单号）：

```text
**模拟上班族乙（mock-b）· 2026-11-02 今日执行清单**
plan_hash：`bf9ed198209afe69`｜现金 22,744.19 → 计划后 19,050.19 元

【今日调仓】
- 纳指100ETF（513100）：卖出 300 份，参考价 2.239 / 限价 2.217，约 671.70 元，预计费用 5.00 元（O-20261030-001）
- 标普A股大盘红利低波50ETF（515450）：买入 1,300 份，参考价 1.474 / 限价 1.489，约 1,916.20 元，预计费用 5.00 元（O-20261030-002）
- 黄金ETF（518880）：买入 300 份，参考价 8.115 / 限价 8.196，约 2,434.50 元，预计费用 5.00 元（O-20261030-003）
...
```

### 7. 故意不确认 10-30 计划：下月通知被卡住再恢复

```bash
ivw doctor --account mock-a --as-of 2026-11-30
# WARN PLAN_UNCONFIRMED: 计划 2026-10-30（执行日 2026-11-02，plan_hash 9117373566f336fb）已过执行日但未确认；
#   请用 `ivw fill --account mock-a --date 2026-11-02 ...` 或 `ivw holdings confirm --account mock-a --status executed|partial|skipped` 确认实际结果

ivw run-due --account mock-a --as-of 2026-11-30
# [('HOLDINGS_STALE', '请确认 2026-11-02 调仓结果，或完整更新现金和持仓。局部更新不代表已执行。')]

ivw holdings confirm --account mock-a --date 2026-11-02 --status executed

ivw run-due --account mock-a --as-of 2026-11-30
# [('PLAN_DUE', '个人调仓计划：2026-11-30 → 2026-12-01（信号 6003c5d4f10eb467）')]
```

补确认后 11-30 通知恢复，两个账户各收到一条：`PLAN_DUE:2026-12-01:76e368db888e03c1` 与 `PLAN_DUE:2026-12-01:fef7feba498d9035`。

### 通知状态速查（本轮实际出现的全部状态）

| 时间点 | 命令 | 状态 | 是否真发 |
|---|---|---|---|
| 09-30 信号日 | `notify --dry-run` | `would_send` | 否 |
| 09-30 信号日 | `notify` 第一次 / 第二次 | `sent` / `already_sent` | 是 / 否 |
| 任意日 | `notify --test` | `sent`（凭证错为 `failed`） | 是 |
| 10-08 执行日 | `morning --dry-run` | `would_send` | 否 |
| 10-08 成交后 | `morning` | `already_confirmed` | 否 |
| 10-30 信号日 | `notify --all` | `no_trades` / `would_send` | 否 / 是 |
| 11-02 执行日 | `morning --all` | `no_action` / `would_send` | 否 / 是 |
| 未确认计划 | `run-due` | `HOLDINGS_STALE`（暂缓） | — |
| 补确认后 | `run-due` | `PLAN_DUE`（恢复） | — |

---

## 二、用户加仓与减仓的实际例子

### 1. 加仓：10 月工资 18,000 元到账（四步）

**第一步，钱还没到账时只读预览：**

```bash
ivw gap --account mock-a --as-of 2026-10-15 --cash-change +18000 --json
```

```text
mode=buy
orders=[('515450','BUY',2400), ('513100','BUY',700), ('518880','BUY',200)]
shortfalls=[]
```

**第二步，实际到账后拿 `ledger_hash` 并记账，同步快照现金：**

```bash
ivw cashflow list --account mock-a        # ledger_hash: 5795377d9a75de10
ivw cashflow add --account mock-a --date 2026-10-15 --amount 18000 \
  --note "10月工资" --also-cash --request-id "mocka-20261015-salary" \
  --source agent --if-hash 5795377d9a75de10
```

```text
entry.id = cf-20261015-0166fc84, cash_applied = true
holdings.as_of = 2026-10-15, cash = 47,646.00（原 29,646.00 + 18,000）
performance.refreshed = true → accounts/mock-a/reports/performance.html
```

同 `request-id` 重放返回 `duplicate: true`、原 `entry.id` 不变。

**第三步，现金已写回，只看补低配买什么（不要再加一次 18,000）：**

```bash
ivw gap --account mock-a --as-of 2026-10-15 --buy-only --json
# [('515450',2400,3472.8), ('513100',700,1624.7), ('518880',200,1694.4)]
```

**第四步，按实际成交报最终余额（`--position` 是绝对值）：**

```bash
ivw holdings update --account mock-a --date 2026-10-15 --cash 28766.6 \
  --position 515450=67000 --position 518880=3200 --if-hash <holdings_hash>
```

### 2. 减仓：10 月取 20,000 元交房租

**第一步，只读预览卖多少（只卖够取款缺口，不卖其他高配补低配）：**

```bash
ivw gap --account mock-b --as-of 2026-10-20 --cash-change -20000 --json
```

```text
mode=sell
orders=[('511270','SELL',100,12219.0), ('515450','SELL',2400,3492.0)]
shortfalls=[{'symbol':'513100','side':'SELL','desired_shares':200,'planned_shares':0,'reason':'MIN_TRADE'}]
```

**第二步，10-20 卖出成交，报实际现金与剩余份额：**

```bash
ivw holdings update --account mock-b --date 2026-10-20 --cash 42744.19 \
  --position 511270=300 --position 515450=24800 --if-hash <holdings_hash>
# 27,044.30 + 12,219.00 + 3,492.00 - 11.11 佣金 = 42,744.19
```

**第三步，10-21 银证转出实际到账/划出日才记外部现金流：**

```bash
ivw cashflow add --account mock-b --date 2026-10-21 --amount -20000 \
  --note "房租/开销（卖出后次日转出）" --also-cash \
  --request-id "mockb-20261021-rent" --source agent
# entry.id = cf-20261021-3e6548bf, cash = 22,744.19, as_of = 2026-10-21
```

> 本轮实测踩到的顺序坑：如果先 `holdings update --date 2026-10-20` 报了卖出后现金，再想在同一天 `cashflow add --date 2026-10-20 --amount -20000 --also-cash`，会被拒：`CASHFLOW_INVALID: flow date 2026-10-20 is on or before the latest holdings snapshot (2026-10-20) ... pass --already-in-cash instead of --also-cash`。真实场景里卖出与银证转出通常本来就隔一天，把取款记在实际划出日即可；若确为同日且快照现金已含该笔，改用 `--already-in-cash`。

### 3. 记错流水：追加冲正，不删改历史

```bash
ivw cashflow add --account mock-b --date 2026-10-22 --amount 3000 --note "误记" --also-cash
# cash 22,744.19 → 25,744.19

ivw cashflow void --account mock-b --id cf-20261022-... --note "记错金额"
```

```text
cash_reversed = true, cash = 22,744.19
reminder = 已把冲正金额反向计入持仓快照现金，请核对实际可用现金；
           快照日期不会随冲正回退，若需补报更早日期的成交请先 holdings restore 恢复对应快照
```

---

## 三、用户不同阶段查询收益的实际例子

命令统一为 `ivw performance --account <id> --as-of <日期> --json`（加 `--open` 打开 `accounts/<id>/reports/performance.html`）。以下全部为 `reconcile.difference = 0.0` 的真实结果。

### 阶段 1：刚建账、还没成交（09-30）

```text
opening.source = auto, opening.date = 2026-09-29, opening_equity = 265,557.00
ending_equity = 265,899.00, net_invested = 265,557.00, cumulative_pnl = +342.00
twrr.cumulative_return = 0.1288%, twrr.annualized = 60.01% (days = 1)
mwrr.short_period = true, warning = 统计区间不足 30 天，年化 MWRR 仅作参考
notes = 持仓快照最新为 2026-09-29；其后按该快照份额与行情估算
```

此时只有原有 518880 的市值浮动，一天年化 60% 没有意义——`short_period` 就是提醒别看年化。

### 阶段 2：首月分批建仓完成（10-12）

```text
opening_equity = 265,557.00, net_invested = 265,557.00
ending_equity = 266,299.30, cumulative_pnl = +742.30
twrr.cumulative_return = 0.2795%
mwrr.annualized = 8.1584% (short_period = true, 13 天)
theoretical.status = ok, tracking_difference = -0.006928
```

`theoretical` 已经能回放本地保存的 3 个月末信号，给出策略理论净值、跟踪偏离与费用/滑点。

### 阶段 3：工资入金并补仓后（10-15，mock-a）

```text
opening_equity = 265,557.00, tracked_net_flow = +18,000.00
net_invested = 283,557.00, ending_equity = 283,809.10, cumulative_pnl = +252.10
twrr.cumulative_return = 0.0949%
mwrr.annualized = 2.1897% (short_period = true, 16 天)
```

关键对比：入金 18,000 后期末权益比阶段 2 多了 17,509.80，但**累计收益从 +742.30 降到 +252.10**，因为 `net_invested` 同步加了 18,000；TWRR 只反映策略本身，不因入金跳变。

### 阶段 4：取房租并冲正后（10-22，mock-b）

```text
opening_equity = 120,000.00, tracked_net_flow = +12,000 - 20,000 = -8,000.00
net_invested = 112,000.00, ending_equity = 111,667.89, cumulative_pnl = -332.11
twrr.cumulative_return = -0.2767%
mwrr.annualized = -4.2100% (short_period = true, 23 天)
```

取走 20,000 元不是亏损：累计收益只按 `期末权益 − 净投入` 算，本阶段实际亏损为 -332.11。

### 阶段 5：跨三个月末调仓后的多点回看

| 账户 | 查询日 | 期末权益 | 净投入 | 累计收益金额 | TWRR 累计 | MWRR 年化 | 理论跟踪偏离 |
|---|---|---:|---:|---:|---:|---:|---:|
| mock-a | 2026-10-12 | 266,299.30 | 265,557.00 | +742.30 | 0.280% | 8.158%（短） | -0.6928% |
| mock-a | 2026-11-30 | 282,327.00 | 283,557.00 | -1,230.00 | -0.428% | -2.570% | -0.8083% |
| mock-a | 2026-12-24 | 283,603.90 | 283,557.00 | +46.90 | 0.023% | 0.071% | -0.8949% |
| mock-b | 2026-10-12 | 120,476.40 | 120,000.00 | +476.40 | 0.397% | 11.775%（短） | -0.5631% |
| mock-b | 2026-11-30 | 111,805.39 | 112,000.00 | -194.61 | -0.154% | -0.984% | -0.5795% |
| mock-b | 2026-12-24 | 112,339.99 | 112,000.00 | +339.99 | 0.324% | 1.263% | -0.6673% |

三点回看能清楚看到三件事：期中入金/取款只改 `net_invested` 不改净值曲线；超过 30 天后 `short_period` 消失、MWRR 年化开始可读；分批成交带来的跟踪偏离（约 -0.6% ~ -0.9%）在理论净值叠加里被量化出来。

如果某天想看图表，直接 `ivw performance --account mock-a --as-of 2026-12-24 --open`，会打开自包含的 `accounts/mock-a/reports/performance.html`（内嵌 ECharts，约 1.06 MB，无 CDN 依赖）。
