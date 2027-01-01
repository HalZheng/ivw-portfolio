# 推送通知

**只推个人调仓差额，不广播公共信号。** 信号日收盘、行情齐备并生成个人计划后，`ivw notify` 把「下一交易日要做的差额」发到本人私有渠道。无交易、合成行情、计划过期或失效时都不发。

## 1. 在账户里绑定接收渠道

编辑 `accounts/<id>/account.yaml`（不要写进 `config/presets/`）：

```yaml
notify:
  channel: serverchan
  key_env: IVW_SERVERCHAN_KEY
```

或飞书机器人（Webhook 与应用模式二选一）：

```yaml
# Webhook 模式：自定义机器人
notify:
  channel: feishu
  webhook_env: IVW_FEISHU_WEBHOOK
  secret_env: IVW_FEISHU_SECRET   # 可选；机器人开启签名校验时填写

# App 模式：应用机器人，发送卡片模板消息
notify:
  channel: feishu
  app_id_env: IVW_FEISHU_APP_ID
  app_secret_env: IVW_FEISHU_APP_SECRET
  receive_id_env: IVW_FEISHU_RECEIVE_ID
  receive_id_type: chat_id   # 可选，默认 chat_id
```

- `key_env` / `webhook_env` / `secret_env` / `app_id_env` / `app_secret_env` / `receive_id_env` 填的是**环境变量名**，不是密钥本身；真实值只放在运行环境里。
- Server 酱按 SendKey 前缀自动选择入口：`SCT…` 用 Turbo，`sctp<uid>t…` 用 Server 酱³，`scx-<uid>-…` 用 Max。
- 飞书两种模式都发送卡片 JSON 2.0 模板消息（标题、副标题、买卖动作彩色富文本、灰色页脚、聊天列表摘要）；Webhook 模式用 `card` 字段，App 模式先取 `tenant_access_token` 再调用 `im/v1/messages`。卡片被飞书业务拒绝时自动降级为文本消息。
- 渠道配置不参与 `strategy_hash`、`execution_hash`、`config_hash` 和 `plan_hash`，换渠道不会让已有计划失效。
- `ivw doctor --account <id>` 会检查该账户渠道所需的环境变量是否在进程环境或 `.env.local` 中齐全，只输出渠道名与变量名（绝不输出值）；未配置 `notify` 的账户显示 `OK notify env: skipped`。
- 可选 `failure_alert`：主渠道投递失败时，另发一条简短失败告警（见第 5 节）。

```yaml
# 可选：主渠道失败时通过备用渠道告警（不配则不发，避免打扰）
notify:
  channel: serverchan
  key_env: IVW_SERVERCHAN_KEY
  failure_alert:
    channel: feishu
    webhook_env: IVW_OPS_FEISHU_WEBHOOK
```

## 2. 设置环境变量

bash / cron：

```bash
export IVW_SERVERCHAN_KEY='SCT...'
# 或飞书 Webhook 模式
export IVW_FEISHU_WEBHOOK='https://open.feishu.cn/open-apis/bot/v2/hook/...'
export IVW_FEISHU_SECRET='...'
# 或飞书 App 模式
export IVW_FEISHU_APP_ID='cli_...'
export IVW_FEISHU_APP_SECRET='...'
export IVW_FEISHU_RECEIVE_ID='oc_...'
```

PowerShell：

```powershell
$env:IVW_SERVERCHAN_KEY = 'SCT...'
```

Windows 计划任务/系统环境变量同样按变量名配置。不要把密钥写进 `account.yaml`、仓库、日志或聊天记录。

## 3. 先试通，再挂调度

```bash
# 只渲染将发送的内容，不联网、不写 notify 回执（仍会生成本地计划）
ivw notify --account demo --as-of 2026-11-30 --dry-run
# 发一条测试消息，检查渠道业务回执
ivw notify --account demo --test
# 正式检查并投递（内部会先跑 run-due 生成本地计划）
ivw notify --account demo --as-of 2026-11-30
# 所有账户
ivw notify --all --as-of 2026-11-30
```

`--dry-run` **不要求账户配置 `notify`**：`account.yaml` 里没写 `notify` 块时，`notify --dry-run` 与 `morning --dry-run` 仍会走完相同安全门并返回 `status=would_send`（`channel: null`）及 `message` 正文，且不联网、不写 `notify.json` 回执账本——适合由 Agent 定时触发后在对话里直接回复的「无推送 Key 托管模式」（完整搭建步骤与定时 Prompt 见 `docs/GO-LIVE-GUIDE.md` 第 12 节）。正式投递（不带 `--dry-run`）未配置 `notify` 仍返回 `unconfigured`；`notify --test --dry-run` 未配置 `notify` 也返回 `unconfigured`。

`--source fixture` 只能用于演练：合成行情的计划会被标记 `blocked`，不会真的发出买卖指引。示例里的 `demo` 正式投递前需先按第 1 节加上 `notify` 配置；真实账户换成自己的 id。如果当天 `ivw plan` 用命令行 `--source` 临时覆盖过策略默认数据源，`notify`/`run-due` 复核时也需要传相同的 `--source`，否则会按数据源不一致返回 `PLAN_STALE`。

## 4. 发什么、什么时候发

- 只处理最新的个人计划：计划未确认、执行日未过、确有买卖差额，且不是合成行情、计划未失效。
- 消息包含：信号日收盘更新、下一交易日（或当日）执行、每个方向约多少元或多少份（场内整手）、其余不动、完成后请更新实际余额和持仓。飞书发送卡片模板消息（卖出红、买入绿），Server 酱发送 Markdown。
- 无交易（计划没有差额）→ `no_trades`，不发。
- 合成行情 → `blocked` / `SYNTHETIC_DATA`；行情缺失或过期、计划失效 → `blocked`（`DATA_MISSING`、`DATA_STALE`、`PLAN_STALE` 等），不输出真实买卖指引。
- 已确认或执行日已过 → `already_confirmed` / `expired`，不补发旧计划。
- 执行日当天或之前仍可重试补发（例如信号日晚网络失败，周末或执行日早再跑一次 `notify` 仍会发）；执行日过后不再发。

### 执行日 09:00 今日执行清单（`ivw morning`）

与信号日 `notify` 分开的另一条幂等消息，只在**执行日当天**发当天要做的清单：

```bash
ivw morning --account demo --as-of <执行日> --dry-run   # 预览，不联网
ivw morning --account demo --as-of <执行日>             # 正式推送
ivw morning --all --as-of <执行日>                      # 所有账户
```

触发条件：`--as-of` 正好等于最近计划的 `effective_date`、未确认且确有调仓差额，并通过数据源/持仓/计划新鲜度校验；否则返回 `not_due` / `no_action` / `already_confirmed` / `blocked`（`SYNTHETIC_DATA` / `PLAN_STALE` / `DATA_MISSING` / `DATA_STALE` 等），不发送。推送内容包含账户名称、执行日、`plan_hash`、每笔调仓的「名称（代码）」、方向、份额/金额、参考价与限价、预计费用、现金前后、混合计划的场外金额指引和重要提示。内置预设自 2027-01-01 起按执行日收盘价成交，清单在当天早上推送，无需开盘立即下单；尾盘（场外 15:00 前）完成即可。独立去重键为 `MORNING_DUE:<执行日>:<plan_hash>`，与信号日 `PLAN_DUE` 不冲突，同一账户同一执行日同计划只发一次。

## 5. 回执、去重与重试

- `run-due` 的 `state/run_due.json` 只表示「本地事件已生成」，不是渠道回执。
- `notify` 使用独立账本 `accounts/<id>/state/notify.json`，键为 `PLAN_DUE:<执行日>:<plan_hash>`（账户由文件路径隔离）。
- 只有渠道返回业务成功（Server 酱 `code == 0`，飞书 `code == 0`）才记为 `sent`；失败记为 `failed` 并保留错误码和已脱敏的错误信息，下次运行会重试。
- 同一计划版本成功一次后不再重发；计划版本变了（`plan_hash` 变化）才算新消息。发送语义是「至少一次」：极端情况下渠道已收到但回执丢失，重试可能重复，请以 `--dry-run` 和消息内容核对。
- 并发运行同一账户会返回 `NOTIFY_BUSY`（锁文件 `state/.notify.lock`）。
- **投递失败告警（可选）**：在 `notify.failure_alert` 配置备用渠道后，主渠道投递失败（网络、业务拒绝、重试耗尽或环境变量缺失）时发一条脱敏的简短失败告警，结果挂在 `failure_alert` 字段。按 `FAILURE_ALERT:<事件类型>:<日期>:<错误码>:<主渠道>` 去重，同一账户同一天同错误只发一次；失败告警自身投递失败仅记录 `status=failed` 与 `recursion_guarded=true`，**绝不再次触发失败告警**。`--dry-run` 不真实投递，`NOTIFY_BUSY` 和阻断类通知不触发该告警；阻断类通知仍走原有 `ALERT:<错误码>:<日期>` 路径。

## 6. 外部调度

调度留在外部，项目不内置常驻进程。以 `Asia/Shanghai` 交易日期为准，一个账户只在一个运行环境负责推送。

**推荐：用统一入口（前置门禁 + 自动修复 + 推送），不再需要自己拼 `data sync`/`notify`**：

```bash
# 收盘后（工作日 15:35）：preflight（代码/收盘/seed/场内/场外）-> 同步/快照 -> 信号日计划 -> 推送
python scripts/live_run.py --role daily --deliver push --allow-missing
# 执行日早 09:00：preflight --mode morning（上一交易日数据）-> 执行日清单推送
python scripts/live_run.py --role morning --deliver push
```

`scripts/live_run.py` 仅用标准库，日志与结果 JSON 写入 `out/logs/<role>-<date>.log|json`；门禁失败即停并返回非零退出码。也可直接调用 `ivw ops --as-of <日期> --allow-missing --deliver push|chat|none`（`chat` 不推送，只返回渲染好的 `title`/`message` 并按 `run-due` 事件键去重，供无推送 Key 的 Agent 定时任务在对话里回复；`none` 仅落盘数据）与 `ivw preflight --mode morning`。交易日 15:00 前对真实数据源执行 `ops`/`sync`/`snapshot` 会返回 `NOT_CLOSED`（退出码 1）。

传统直接调 `notify` / `morning` 的方式仍可用（手动或自定义调度）：

```cron
# cron 示例（工作日收盘后；只有信号日才真正有内容）
35 15 * * 1-5 cd /path/to/ivw-portfolio && .venv/bin/python scripts/live_run.py --role daily --deliver push --allow-missing >> out/cron.log 2>&1
# 或者手动/自定义：先更新数据再通知
10 15 * * 1-5 cd /path/to/ivw-portfolio && .venv/bin/ivw ops --as-of "$(date +\%F)" --allow-missing >> out/notify.log 2>&1
# 交易日 09:00 执行清单（执行日当天才有内容，其余日期返回 not_due）
0 9 * * 1-5 cd /path/to/ivw-portfolio && .venv/bin/python scripts/live_run.py --role morning --deliver push >> out/cron.log 2>&1
```

Windows 任务计划程序：按 `docs/GO-LIVE-GUIDE.md` 第 9 节建两条任务（`live_run.py --role daily/morning --deliver push`），起始目录设为仓库根目录。非交易日返回 `not_session`、退出码 0；非执行日 `morning` 返回 `not_due`、退出码 0。不要在多台机器对同一账户重复推送（回执按账户文件去重，但并发跨机需自行避免）；无推送 Key 的 Agent 托管模式见 `docs/GO-LIVE-GUIDE.md` 第 12 节与 `skills/ivw-live-runner/SKILL.md`。

## 7. 输出状态速查

| status | 含义 |
|---|---|
| `sent` | 本次渠道确认成功并写入回执 |
| `already_sent` | 该计划版本已有成功回执，不重发 |
| `would_send` | `--dry-run` 预览，未联网、不写回执账本（未配 `notify` 时也可用，`channel` 为 `null`） |
| `no_plan` / `not_due` / `expired` | 没有可发送的计划或不在时间窗 |
| `no_trades` | 计划无交易差额，按约定省略 |
| `already_confirmed` | 持仓已确认该计划 |
| `blocked` | 安全门拦截（`error_code` 给出 `SYNTHETIC_DATA` / `PLAN_STALE` / `DATA_STALE` / `DATA_MISSING` 等） |
| `unconfigured` | 正式投递（或 `--test`）时账户未配置 `notify`（`--all` 跳过；显式 `--account` 返回非零）；`notify --dry-run` 不受此限 |
| `failed` | 环境变量缺失或渠道投递失败，可修复后重试 |

常见错误码：`NOTIFY_SECRET_MISSING`、`NOTIFY_DELIVERY_FAILED`、`NOTIFY_BUSY`、`NOTIFY_CONFIG_INVALID`、`NOTIFY_STATE_ERROR`。
