# 默认预设准入规则：地板 + 挑战者，没有例外

**2026-12-23 起默认预设是 `guard-4 + 512890`（地板）。** 规则只有一条：默认由地板承担，挑战者要取代它必须同时通过外部门槛；没有「例外」条款。判定记录在 [`default-preset.json`](default-preset.json)，由 `tests/test_default_preset.py` 校验。

## 规则

1. **默认 = 地板 `guard-4`（512890 红利腿）。** 地板是四资产、单层高波动防守的最简规则：不使用样本外没有历史的标的，不额外做现金择时。它是默认，不是因为它分数最高，而是因为它是其余一切比较的基准，不需要任何前瞻证据就能承担默认。
2. **挑战者要成为默认，必须同时满足四项**（`rule.promotion_requires`）：
   - `external_not_worse_on_all_checks`：三项外部检验（美股 TLT 池、美股 IEF 池、A 股 2005–2014 代理）的 v4 分数都不低于同口径地板；
   - `prospective_observations_min`：前瞻观察满 756 个交易日，且只判**实现保真**与**回撤边界**，不判收益显著性（见下）；
   - `independent_pre_window_sessions_min`：至少 756 个交易日的独立历史垫在决策窗口之前、未被用于选择（515450 的全部历史都落在 2020 年以来的样本内，不满足）；
   - `neighbour_parameters_keep_sign`：相邻参数（如波动比阈值 1.15/1.2/1.25、回看 50/60/70 日）不改变全部增量方向。
3. **没有例外。** `rule.exceptions_allowed` 为 `false`，JSON 里不存在 `exception` 字段；任何预设都不得在外部检验差于地板时担任默认。想换默认，只能由一条满足四项要求的 `promotion` 记录取代本文件的 `role: floor`。

## 为什么撤回例外（2026-12-23）

2026-12-21 曾按 v4 把默认改成 `guard-cash-4 + 515450`，并以「显式例外」放行——三项外部检验全部差于 `guard-4`（−1.57 / −3.14 / −2.37），早期 CSCV PBO 0.557，增量自举置信区间全部跨 0，例外仍被授予。问题有三层：

- **例外会自动续期。** 原条件 `prospective_observation_started` 在 0 条记录时也为真，CI 只断言该布尔为真，不把它绑到「至少一条 record」。`docs/forward-manifest.json` 的 `records` 至今为空，例外却一直成立。
- **v4 与默认同一天决定。** 评分卡在看过 2021–2026 结果后把年化权重提到 40、夏普提到 15，样本内排名因此自带选择偏差；「样本内两个窗口第一」不能作为放行依据。
- **收益差异撑不起裁决。** `guard-cash-4` 相对 `guard-4` 的年化差约 0.89 个百分点，随访误差远大于该值（见下节），因此规则不再让样本内分数或短预算前瞻决定收益优劣。

## 前瞻观察判什么、不判什么

- **判**：实现保真（信号、月末、整手、费用、无漏单）与回撤是否超出承诺边界。这类问题 756 个交易日足够暴露。
- **不判**：相对地板的收益显著性。0.89pp/年 的差异，即使按配对差把差序列波动压到 2–3pp，要 t=2 也需 20–44 年；把它写进判据等于规定一个永远得不出结论的复核。规则因此写明 `forward_verdict: [implementation_fidelity, drawdown_bound]`、`forward_never_decides: return_significance`。

**定时采集**：已创建月末定时任务「ivw 月末前瞻观察」，每月 24–31 日 15:40（北京时间）触发；只有当天是 XSHG 本月最后一个交易日才真正执行 `ops --as-of <今天> --skip-notify --observe`，其余日子空操作。执行后同步 `evidence.prospective_observations` 与 `docs/forward-manifest.json` 的条数并提交这两份文件。

## 已驳回的挑战者

| 挑战者 | 样本内 v4（2021 / 2020-09） | 外部检验相对地板（TLT / IEF / 2005–2014） | 失败项 |
|---|---|---|---|
| `guard-cash-4 + 515450` | 84.41 / 79.82 | −1.57 / −3.14 / −2.37 | 外部三项、独立样本前历史 |

`guard-cash-4` 保留为研究候选（`config/presets/guard-cash-4.yaml`），继续由 `ivw observe` 独立记录；它不再影响默认。

## 证据如何校验

`tests/test_default_preset.py` 把 `default-preset.json` 绑定到已提交材料，而不是只校验 JSON 自洽：

- JSON 文本里不得出现 `exception`，`exceptions_allowed` 为 `false`，`default_preset` 等于 `rule.floor_preset`，且不存在未经四项验收的 `promotion`；
- 地板的两个窗口 v4 / 压力 / 5 万分数必须等于 `docs/CANDIDATES.md` 与 [`docs/ASSET-ALTERNATIVES.md`](ASSET-ALTERNATIVES.md) 4.4 节表格，且与 `docs/preset-results.json` 一致；
- 被驳回挑战者的外部差值由 `research/validation/results/external_validation.json` 现算比对，任一差值为负就必须出现在 `failed_requirements`；样本内分数必须等于 4.4 节表格；
- 前瞻计数必须等于 `docs/forward-manifest.json` 中该预设的条数；本地 `out/forward` 存在时另校验条数与 `record.json` 哈希。前瞻只允许用于保真与回撤边界判定。
