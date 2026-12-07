# 持仓快照说明

## 定位

`holdings.json` 是**最新持仓快照**，不是严格会计账本。

它只保存生成下一次调仓所需的最小信息：

- 快照日期；
- 最新现金；
- 各 ETF 最新份额。

中间成交、平均成本、已实现盈亏、资金流水和券商成交编号都可以省略。

## 文件位置

```text
accounts/<account_id>/holdings.json
```

真实账户的该文件默认被 `.gitignore` 排除；仓库只保留演示文件：

```text
accounts/demo/holdings.json
```

新建账户时用 `ivw init --account <id> --capital <金额> --date <日期>` 生成初始快照（全部现金）；`--date` 省略时填今天。

## JSON 格式

```json
{
  "schema_version": "1.0",
  "as_of": "2026-11-02",
  "cash": 111234.24,
  "positions": {
    "511270": 3600,
    "515100": 151900,
    "518880": 14500,
    "513100": 49700
  },
  "updated_at": "2026-12-04T14:45:00+08:00",
  "notes": ""
}
```

| 字段 | 必需 | 说明 |
|---|---|---|
| `schema_version` | 是 | 当前为 `1.0` |
| `as_of` | 是 | 最新持仓对应的日期 |
| `cash` | 是 | 非负现金余额 |
| `positions` | 是 | 代码到份额的映射；零份额可省略 |
| `updated_at` | 否 | 写入时间，不参与持仓哈希 |
| `notes` | 否 | 人工备注，不参与持仓哈希 |

## 查看

```bash
ivw holdings show --account demo
```

## 完整覆盖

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

`holdings set` 不是增量修改，而是完整覆盖：

- 必须提供最新现金；
- 必须提供全部非零持仓；
- 全部清仓时使用 `--empty`；
- CLI 持仓代码必须是 6 位数字；
- 份额必须是非负整数；
- 现金必须有限且非负。

写入使用临时文件加原子替换，避免留下半写入 JSON。

## 与计划的关系

`ivw plan` 读取：

1. 策略信号（目标权重、信号日收盘价、指纹）；
2. 最新持仓快照；
3. 共享执行规则。

信号由策略层生成，不依赖任何持仓；信号不存在时 `plan` 会按策略层自动计算并落盘。信号用哪套行情由策略配置的 `data_source` 决定，账户自己的 `data_source` 只影响 `report` 和偏离提醒，不会改变计划里的目标比例和订单。

计划会记录：

- `holdings_as_of`；
- `holdings_hash`；
- `signal_hash` 和 `strategy_hash`；
- 当前份额；
- 计划后现金；
- 订单、目标权重、执行后权重、残差和未达标原因。

持仓快照日期晚于信号日时返回 `HOLDINGS_AFTER_SIGNAL`，避免把信号日之后的交易带入本次计划。

## 计划过期

同一信号日已有计划时，只有以下三项都未变化才直接复用：

- 持仓哈希；
- 信号哈希（策略或行情变化会改变它）；
- 个人执行参数哈希。

任一变化都会返回 `PLAN_STALE`。确认覆盖旧计划后使用：

```bash
ivw plan --account demo --as-of 2026-10-30 --force
```

## 与提醒的关系

`ivw run-due` 先跑策略层，再跑个人层。策略层的 `SIGNAL_DUE` 不需要持仓；个人层只判断快照是否已更新：

- 信号日已生成个人计划：`PLAN_DUE`；
- 执行日快照仍早于执行日：`EXECUTION_DUE`；
- 执行日已过但快照未更新：`HOLDINGS_STALE`；
- 快照已更新但实际权重偏离目标：`DRIFT_ALERT`；
- 文件缺失：`HOLDINGS_MISSING`；
- JSON 或字段非法：`HOLDINGS_INVALID`。

## 资产池外持仓

如果快照中存在配置资产池之外的非零持仓，`plan` 和 `report` 会返回 `UNIVERSE_HOLDING`。

处理方式：

1. 若该持仓仍在账户中，把它加入绑定策略配置的 `universe` 并准备对应行情；或
2. 若已卖出，用最新快照将其移除。

工具不会静默忽略资产池外持仓，也不会自动清仓。
