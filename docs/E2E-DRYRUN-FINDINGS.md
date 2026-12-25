# 实盘全流程 mock 演练：发现的问题与实测结论

演练日期 2026-12-25，全部在隔离工作区 `.e2e-sandbox/`（`ivw --root .e2e-sandbox`）完成，未改动主仓库账户与行情数据。两个 mock 账户与隔离目录已在演练后删除。

**修复状态（2026-12-25 第二轮回归）**：问题 1 已修复并补回归测试；问题 2 保留既有日期语义、在 `cashflow void` 提醒中补上日期不回退提示；问题 3–6 已在 `docs/GO-LIVE-GUIDE.md` 修订。修复后全量测试 398 passed、覆盖率 87.90%、ruff 通过，并在隔离目录重跑完整周期验证（实际命令与输出见 `docs/E2E-EXAMPLES.md`）。

## 演练设置

行情用 2020-01-01 ~ 2026-12-24 的真实日 K（腾讯主源，东财交叉校验不可达降级为 warning），mock 的是两位上班族的账户状态、成交与资金流水，时间轴落在三个真实月度循环上，所有日期均早于今天从而不受「不得未来日期」校验限制：

| 账户 | 画像 | 09-29 建账 |
|---|---|---|
| `mock-a` | 30 岁，卖掉 20 万旧理财后到账；已有 3000 份 518880 不想卖再买 | 现金 240,000 + 518880 3000 份（期初权益 265,557） |
| `mock-b` | 27 岁，赎回 12 万短债理财全现金起步；10 月中要取 2 万交房租 | 现金 120,000（期初权益 120,000） |

走完的完整链路：`pip install -e .` → `data sync/check/snapshot` → `doctor` → `init`/`holdings update` → `signal` → `plan` → `notify`（dry-run + 内存渠道桩真实投递与去重）→ `morning` → `fill` 分多次部分成交 → `gap --cash-change`/`--buy-only` → `cashflow add`/`void`/幂等重放 → `holdings confirm` → `performance --json` + HTML → 三个信号日（09-30、10-30、11-30）与三个执行日（10-08、11-02、12-01）。

## 实测通过的关键结果

- `ivw fill` 支持同一计划分多天累计部分成交：mock-a 首月 3 批、mock-b 2 批，自动算份额/现金/佣金、累计 `fee`、状态 `partial → executed`。
- 现金流闭环：`cashflow add --also-cash` 同步快照现金并刷新 `performance.html`；同 `request-id` 重试返回 `duplicate: true`；`cashflow void` 自动反向调整快照现金（10,044.30 → 7,044.30）。
- 通知去重：`notify` 用 `PLAN_DUE:<执行日>:<plan_hash>`、`morning` 用 `MORNING_DUE:<执行日>:<plan_hash>` 两套独立键；同一计划重复投递返回 `already_sent`；无交易差额返回 `no_trades`（不发），无调仓的 `morning` 返回 `no_action`。
- 未确认计划暂缓机制生效：故意不确认 10-30 计划 → `doctor` 报 `WARN PLAN_UNCONFIRMED` → `run-due --as-of 2026-11-30` 只返回 `HOLDINGS_STALE` 不生成新计划 → 补 `holdings confirm` 后 `PLAN_DUE` 恢复。
- `performance --as-of 2026-12-24` 两个账户对账差异均为 `0.0`，理论净值叠加可用（各 3 个本地信号、11 / 10 笔回放成交）：mock-a 期末权益 283,603.90、累计收益 +46.90、TWRR +0.023%、MWRR 年化 +0.071%；mock-b 期末权益 112,339.99、累计收益 +339.99、TWRR +0.233%、MWRR 年化 +1.266%；HTML 报告 1.06 MB、内嵌 ECharts 无 CDN。

## 发现的问题

### 1. [真 bug · 已修复] 执行日清单把纯场内订单重复列为「场外/金额指引」

位置：`src/ivw/notify.py:418-420`，`_morning_notice`。

```python
guidance = (plan.get("guidance") or {}).get("rows") or []
if plan.get("mode") == "mixed":
    guidance = [row for row in guidance if row.get("order_sequence") is None]
```

纯 `lots` 计划也带全量 `guidance.rows`，且每行都有 `order_sequence`（`channel=exchange`）。过滤只在 `mode == "mixed"` 时生效，导致 `ivw morning` 把同一笔场内订单先列成「卖出 900 份…（O-20260930-001）」，紧接着又列成「减约 7,769.70 元（场外/金额指引）」，四笔全重复一遍。用户照单操作会有重复下单风险。

已修复：`src/ivw/notify.py` 改为无条件过滤 `order_sequence is None and channel != "exchange"`，并新增 `tests/test_morning.py::test_morning_does_not_duplicate_exchange_orders_as_guidance`；`render_morning_card` 复用同一份 `actions` 一并生效。第二轮实测 `morning` 清单不再出现「场外/金额指引」。

### 2. [边界隐患 · 已加提示，代码语义保留] 现金流冲正不回退快照日期，误记偏晚流水会卡住后续成交报数

位置：`src/ivw/cashflow.py:274-303`（`_prepare_void_cash_update` 用 `old_day` 作快照日期）与 `:257`（`_prepare_cash_update` 把快照日期推到流水日）。

演练中先误记了一笔 10-21 的流水并 `--also-cash`，冲正后快照 `as_of` 仍停在 10-21，随后按真实成交日 10-20 报余额被拒：`HOLDINGS_INVALID: partial updates must not predate the current snapshot`，最后只能从 `history/` 恢复 10-15 快照再继续。真实使用中未来日期已被 `CASHFLOW_INVALID: flow date cannot be in the future` 拦截，只要按日期顺序记账即可规避；改动 `void` 的日期语义会影响收益时间线重建，收益低于风险，因此保留代码语义，改为在 `src/ivw/cli.py:cmd_cashflow_void` 的 `reminder` 中明确提示「快照日期不会随冲正回退，若需补报更早日期的成交请先 holdings restore 恢复对应快照」，并写入 `docs/GO-LIVE-GUIDE.md`。

### 3. [指南偏差，已修订] 真实行情下 `data snapshot` 与 `ops` 必须带 `--allow-missing`

实测 `ivw data snapshot --account mock-a --as-of 2026-12-24 --sessions 500` 与 `ivw ops --as-of 2026-12-24 --skip-notify` 均报 `DATA_GAPS: universe has missing bars on 36 sessions`（515450 等标的上市晚于 2020-01-01）。`GO-LIVE-GUIDE.md` 第 2.2、5.1、9、10 节已补 `--allow-missing` 及解释。

### 4. [指南偏差，已修订] `holdings confirm` 省略 `--date` 会把快照日期跳到真实今天

演练中补确认 10-30 计划时未带 `--date`，命令取今天 2026-12-25 作为快照日期，随后 `run-due --as-of 2026-11-30` 报 `HOLDINGS_INVALID: HOLDINGS_AFTER_SIGNAL`，`performance --as-of 2026-12-24` 也提示「已有晚于截止日的持仓快照」。事后补确认上月计划必须显式传实际执行日。`GO-LIVE-GUIDE.md` 第 6.2 节已加醒目提醒。

### 5. [运维边界，已写入指南] 执行日成交后无法补发 `morning` 清单

`ivw morning` 在用户用 `fill` 成交后再调用会被 `validate_execution_plan` 拦为 `blocked(PLAN_STALE: 持仓快照已变化)`（同理已确认的计划返回 `already_confirmed`）。这是合理的安全门，但意味着执行日 09:00 清单只在成交前可补发；一旦错过且已成交，只能按实际余额报数。已加入指南第 10 节速查表。

### 6. [非阻断观察] 数据与健康检查告警

- `data check` 报 `ACTION_MISSING`（511270 在 2026-12-17 单日 -2.50% 无分红记录）；`doctor` 报 `ACTIONS_SEED_MISSING`、`ACTIONS_DIVIDEND_MISSING`；`signal`/`plan` 带 `ACTIONS_MISSING` 警告。均为 WARN，不阻断计划和推送，但长期实盘若要精确算收益，应按 README 流程核对并补录 `data/actions/seed.csv`。
- `holdings history/` 文件名前缀是写入时间戳而非业务日期，恢复特定日期快照需逐个用 `holdings show --snapshot` 核对；已写入指南第 11 节。
- `gap`/`report` 省略 `--as-of` 取真实今天，交易日白天会因日 K 截至昨日出现 `DATA_STALE: 滞后 1 个交易日`，属口径设计；已写入指南第 7.1 节。
- `ivw observe` / `ops --observe` 要求 `--as-of == 上海时间今天` 且月末 15:00 后，无法在历史回溯演练中验证，只能实盘 12-31 当天实测。
