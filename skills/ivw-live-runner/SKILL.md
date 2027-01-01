---
name: ivw-live-runner
description: 定时/无人值守运行 IVW 实盘流程（收盘后数据更新与信号日调仓提醒、执行日早盘清单、数据时效门禁）。支持 Agent 对话回复、推送渠道或仅落盘。Use when a scheduled task/automation triggers an IVW live run, or when the user asks to check data/code/seed/quote freshness before a live run.
---

# IVW 定时运行 Skill（薄胶水层）

本 skill 面向**定时/无人值守**场景。所有时效判断、自动修复、信号/计划计算、文案渲染都已内置在 `ivw` CLI 中，你只负责：**选对命令 → 读 JSON 结果 → 按状态分支回复或保持安静**。

## 与交互式 Skill 的边界（必须遵守）

- 交互式 `ivw-portfolio` skill 管**用户主动对话**（报实际持仓/成交、钱进出记账、看收益），写入持仓必须用户确认。
- 本 skill 管**定时触发**：可以运行 `ops`/`preflight` 刷新本地行情、快照、场外净值与 `seed.csv`，但**绝不**替用户执行 `holdings set/update/confirm`、`fill`、`cashflow add/void`、`holdings restore` 等写持仓/台账命令，也绝不替用户下单。
- 用户看到提醒后回复「已买/已卖/现在持仓是…」时，切换到交互式 `ivw-portfolio` 流程处理。

## 三条铁律

1. **不重复实现日期/节假日/滞后判断**：不要自己在 Prompt 里算交易日、算 T-1、猜数据新不新——全部交给 `ivw preflight` / `ivw ops` 的返回字段（`status`、`blocked_code`、`checks`、`freshness`）。代码升级后 Prompt 不用改。
2. **不绕过门禁**：命令返回 `status: "blocked"` 或退出码非 0 时，**不要**把旧计划当建议发出去，也不要手工改 `seed.csv`/行情文件绕过检查；如实把 `blocked_code` / `blocked_message`（及 `checks` 里的错误项）告诉用户并给修复提示。
3. **推送与对话二选一**：账户配了 `notify` 且用推送渠道时用 `--deliver push`；账户未配 `notify`（或用户只想在对话里收结果）用 `--deliver chat`。**未配 `notify` 的账户永远不要不带 `--dry-run` 调用 `notify`/`morning`**（会返回 `unconfigured`）。

## 角色一：收盘后定时任务（每个工作日 15:35 或信号日收盘后）

在仓库目录执行（`<IVW>` 指 `.venv/bin/ivw` 或 `.venv\Scripts\ivw.exe`，或 `python -m ivw`；`<TODAY>` 为上海时区今天 `YYYY-MM-DD`）：

```bash
<IVW> --root <仓库路径> ops --as-of <TODAY> --allow-missing --deliver chat --code-policy auto
# 若有多个真实账户且只想跑其中一个，追加 --account <id>
# 配了推送 Key 走通知渠道时把 --deliver chat 换成 --deliver push
# 只想落盘日志不产出消息时用 --deliver none
```

该命令已按顺序完成：代码版本检查（干净时自动 `git pull --ff-only`，依赖变更自动重装，策略哈希变化只提示不覆盖）→ 交易日/收盘时间门禁（盘中返回 `NOT_CLOSED`，非交易日 `not_session`）→ 分红 `seed.csv` 联网校验与干净项自动合并（`review`/冲突阻断）→ 场内行情同步、`data check`、快照 → 场外净值刷新（持仓 + `preferences` 场外代码，按滞后上限校验）→ 信号日生成计划 → 按 `--deliver` 产出结果。

**按返回 JSON 分支处理**：

| 顶层/账户结果 | 你的动作 |
|---|---|
| `status: "not_session"` | 今天休市，不打扰用户（简短结束或静默）。 |
| `status: "blocked"` 且 `blocked_code == "CODE_UPDATED_RESTART_REQUIRED"` | 自动 `git pull` 更新了 `src/` 或 `pyproject.toml`，本次进程仍在用旧代码（已安全阻断，未算计划未发消息）。**把同一条命令原样再跑一次**（新进程即用新代码，最多重试一次）；第二次仍失败再按下一行处理。 |
| `status: "blocked"`（其他 `blocked_code`/`blocked_message`） | 不要给交易建议。回复：`今日数据/前置检查未通过，已暂停调仓提醒：<blocked_code> <blocked_message>`，并提示查看 `preflight.checks` 里 `level=ERROR` 的项；常见修复：稍后重跑、核对 `seed.csv` 冲突/待审行、先补确认上期计划。 |
| `status: "ok"` 且 `delivery.accounts[]` 有 `status: "would_send"` | 把该账户的 `title` 和 `message` 原文回复给用户（`message` 是现成的本月调仓提醒，含每笔方向/份额或金额/预计费用）；可补一句「执行日见 `effective_date`，明早 9:00 会发执行清单」。若用户要限价和 `order_id` 明细，运行 `<IVW> --root <仓库路径> plan --account <id> --as-of <TODAY>` 把 `orders` 列成表格（`direction/symbol/shares/price_ref/limit_price/order_id`，文件在 `plan_dir`）。 |
| `delivery.accounts[]` 有 `status: "action_required"` | 说明是非信号日但有需要处理的事件（如 `HOLDINGS_STALE` 上期调仓未确认会卡住下月计划、`DRIFT_ALERT` 偏离超阈值）。把 `message` 简短转告用户并给出修复提示（如补 `ivw holdings confirm --date ...` 或 `holdings update`）；没有这类事件时正常为 `no_action`。 |
| `delivery.accounts[]` 为 `no_action` / `no_trades` / `not_due` / `expired` / `already_confirmed` | 本期无需提醒，**保持安静**，不要每天发长篇行情汇报。 |
| `delivery.accounts[]` 有 `status: "blocked"` 或 `"failed"` | 把 `error_code`/`error` 如实转告用户（如 `PLAN_STALE` 说明持仓已变化导致旧计划失效，建议直接报当前实际持仓），不要编造金额。 |
| `preflight.status: "warnings"`（如 `CODE_BEHIND`、`CALENDAR_HOLIDAYS`、`SEED_OUTDATED` 在 check 模式） | 不阻断，正常按 `delivery` 处理；若当日无调仓提醒，可只用一两句话顺带提醒 WARN 的 `message`，不要展开。 |

`delivery.accounts[]` 每个条目都带 `account_id`，多账户时按账户分段回复；仓库自带的 `demo` 演示账户在存在其他真实账户时会被 `ops` 在所有交付模式（`push`/`chat`/`none`）下自动跳过，`scripts/live_run.py` 的 morning 角色也会跳过它（只有它仍是唯一账户时才会被处理）。

**重复触发防刷屏**：`--deliver chat` 内部使用 `run_due` 的事件幂等键（`accounts/<id>/state/run_due.json`），同一信号日/同一计划重复运行第二次会返回 `no_action`、`events: []`，不会重复提醒用户；用户明确要求重发或你确认上次消息没送达时，可加 `--force` 重新渲染。

## 角色二：执行日早盘清单（每个工作日 09:00）

盘前不能用「今天收盘数据」要求（今天还没开盘），必须走 `morning` 模式（自动以**上一交易日**为数据校验目标）：

```bash
# 第一步：盘前门禁（代码/分红/上一交易日行情与快照/场外净值；失败即停）
<IVW> --root <仓库路径> preflight --mode morning --account <id> --code-policy auto
# 第二步：渲染或推送今日执行清单（未配 notify 用 --dry-run 拿正文；配了 notify 去掉 --dry-run）
<IVW> --root <仓库路径> morning --account <id> --as-of <TODAY> --dry-run
```

- 若 `preflight` 返回 `status: "not_session"`（休市日）→ 静默结束；`status: "blocked"` 且 `blocked_code == "CODE_UPDATED_RESTART_REQUIRED"` → 把同一条 `preflight` 命令原样再跑一次（新进程用新代码）；其他 `blocked`（退出码 1）→ 把 `blocked_code`/`blocked_message` 告诉用户，**不要**执行第二步、不要发过期清单。
- 第二步返回 `accounts[0]`：
  - `status: "would_send"`：把 `title`/`message` 原文发给用户作为【今日执行清单】（含参考价、限价、费用、现金前后、场外金额指引），并提醒「成交后告诉我实际成交股数/价格或当前持仓现金，我会用 `ivw fill` / `holdings update` / `holdings confirm --date ...` 记录」。
  - `not_due` / `no_plan` / `already_confirmed` / `no_action`：今天不是执行日或已处理完，保持安静。
  - `blocked`：把 `error_code`/`error` 告诉用户（例如已部分成交导致 `PLAN_STALE`，建议直接报实际持仓走 `holdings update`，不要重发旧清单）。
- 走推送渠道时：第二步去掉 `--dry-run`（自动按 `notify.json` 去重，只发一次），`preflight` 仍先跑；也可直接用下面的脚本模式。

## 脚本模式（Windows 任务计划 / cron，无需 LLM）

仓库自带跨平台脚本 `scripts/live_run.py`（仅用 Python 标准库），适合系统级定时器：

```bash
python scripts/live_run.py --role daily   --deliver push --allow-missing   # 15:35 收盘后
python scripts/live_run.py --role morning --deliver push                   # 09:00 执行日清单
# 无推送 Key 时：--deliver chat（结果 JSON 与正文落盘到 out/logs/）或 --deliver none（仅日志）
```

脚本会先跑门禁、失败即停，日志追加到 `out/logs/<role>-<date>.log`、结果 JSON 写入 `out/logs/<role>-<date>.json`。Windows 任务计划程序与 cron 示例见 `docs/GO-LIVE-GUIDE.md` 第 9 节与第 12 节。

## 结果字段速查

- 顶层：`status`（`ok`/`not_session`/`blocked`）、`blocked_code`、`blocked_message`、`as_of`（实际目标交易日）、`preflight`。
- `preflight.checks[]`：`name`（`session_close`/`calendar`/`code`/`seed`/`market_data`/`otc_quotes`）、`level`（`OK`/`WARN`/`ERROR`）、`code`、`message`。
- `preflight.freshness`：`git_head`/`git_behind`/`git_ahead`/`git_dirty`、`snapshot_asof`/`snapshot_sessions`、`seed_rows`/`seed_added`/`seed_checked_at`（**仅本次核对通过时出现**；失败时只有 `seed_last_ok_at` 上次通过时间与 `seed_check_status`）、`otc_quotes`（各场外产品最新净值日；刷新失败时另有 `otc_refresh_failed`，门禁 WARN `QUOTES_REFRESH_FAILED` 且不会记 `quotes_synced`）。用户问「数据新不新」时直接引用这些字段，不要猜。
- `delivery`（`--deliver chat`）：`mode: "chat"`、`accounts[]`（`status`、`title`、`message`、`event_types`、`plan_hash`、`effective_date`、`error_code`）。
- 推送模式结果在 `notify` 字段（`accounts[]` 同结构，`status` 含 `sent`/`already_sent`/`would_send` 等）；`--deliver none` 时既无 `delivery` 也无 `notify`，仅 `preflight` 与 `data`。

## 安全与回显要求

- 用中文短句回显，带账户 id 与日期；金额/份额只能引用命令返回的字段，绝不自己估算。
- 状态语义：`would_send`/`sent` 是要提醒用户；`no_action`/`no_trades`/`not_due`/`expired`/`already_confirmed`/`no_session` 是正常无需动作；`blocked`/`failed`/`*_STALE` 需要告诉用户并给修复命令。
- 只读命令可随时运行；涉及写持仓/台账/下单的动作一律交给交互式 `ivw-portfolio` skill 并在用户明确确认后执行。

## 信号 warnings 与首次建账边界

- **`ERP_MACRO_STALE`**（默认预设 `guard-4-515450-erp` 等 `erp_guard` 策略）：信号/计划/消息的 `warnings` 里出现 `ERP_MACRO_STALE: ERP macro input ends <日>, before signal date <日>`，说明 `data/macro/cn_erp_inputs.csv` 还没刷到信号日，当前目标权重是按旧宏观算的。处理：① 回复里明确告诉用户「宏观输入止于 <日>，本版权重基于旧宏观」；② 提示先运行 `python scripts/update_macro_erp.py`（需联网）刷新，再重跑 `ivw ops --as-of <日> --force`（或 `ivw signal --preset <预设> --as-of <日> --force`）重建信号与计划；③ 刷新后 `macro_hash` 变化会让旧信号自动失效，不要静默沿用旧权重催用户下单。`ops` 不会自动刷新宏观，这是已知边界。
- **手工复算快照**：`ivw data snapshot --account <id> --as-of <日> --sessions 1600 --allow-missing` 两个参数都要带——`--allow-missing` 不加会 `DATA_GAPS` 失败；`preflight`/`ops` 自建的快照会话数较小（债券策略 500 日），与 1600 日口径的权重差在第四位小数（约 0.002–0.003pp），日常提醒不受影响。
- **`holdings.json` 不存在 / `HOLDINGS_MISSING`**：属于首次建账或一次性迁移，不在本 skill 范围。**不要**替用户执行 `holdings set/update`；告诉用户按 `docs/MIGRATE-TO-STRATEGY.md` 走交互式流程，等钱实际到账、用户确认余额后再 `ivw holdings set`（首次建账为开账本金，不再记 `cashflow add`）。迁移期到账后补买由用户确认后 `ivw gap --buy-only` 重算，不照信号日的股数下单。

## 安装到 Agent 平台

- **WorkBuddy / 支持 skills 目录的 Agent**：把本目录 `skills/ivw-live-runner/` 复制或软链到 Agent 的技能目录（如本机 `.workbuddy-ai/skills/ivw-live-runner/`），定时任务里选择该 skill。
- **豆包工作云电脑 / 其他只支持「定时任务 + 指令文本」的平台**：把本文件正文（或 `docs/GO-LIVE-GUIDE.md` 第 12 节的精简 Prompt）整段粘贴为定时任务指令，并把 `<仓库路径>`、`<IVW>` 替换成实际路径。
- **Windows 任务计划 / cron**：直接用 `scripts/live_run.py`，不需要 Agent。
