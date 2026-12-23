# 默认预设的准入规则

默认预设不能只由样本内评分决定。v4 本身是在看过历史结果后调整的评分规则，而 `examples/validate_research.py` 的历史实验显示，每年追逐最高分反而落后于固定规则。因此把默认预设的判定写成两条可检查的条件，并记录在 [`default-preset.json`](default-preset.json)。

## 正常准入

同时满足才算通过：

1. `guard-cash-4` 在三项外部检验（美股 TLT 池、美股 IEF 池、A 股 2005–2014 代理）上的 v4 分数都不低于同口径的 `guard-4`；
2. 前瞻观察累计满 756 个交易日，且不依赖代理资产的推断。

三项外部检验的分数与方向写在 [`research/validation/results/external_validation.json`](../research/validation/results/external_validation.json)，脚本和原始日志见[外部检验](../research/validation/README.md)。

## 例外

当前默认 `guard-cash-4 + 515450` 三项外部检验**全部差于** `guard-4`，于是走例外。例外只有在 JSON 里四个布尔条件全部为真时才成立，并由 CI 校验：

- `in_sample_rank_first_all_windows`：两个样本内窗口的 v4 都是第一；
- `stress_and_small_account_rank_first`：10 万压力场景和 5 万小资金场景也第一；
- `external_direction_recorded`：三项外部检验的方向和差值已写入结果文件，不因为不利就省略；
- `prospective_observation_started`：默认预设已在 `ivw observe` 候选里，开始独立记录前瞻数据。

例外不是永久豁免：前瞻观察满 756 期后必须复核，或任一外部检验方向转为支持默认预设时重新评估。改默认预设时要同时更新 `docs/default-preset.json` 和本说明，不能只改 README 里的推荐语。

## 证据如何校验

CI 的 `tests/test_default_preset.py` 把 `default-preset.json` 的数值与已提交材料绑定，而不是只校验 JSON 自洽：

- 样本内两个窗口、压力场景和 5 万小资金场景的分数必须分别等于 `docs/CANDIDATES.md`、[`docs/ASSET-ALTERNATIVES.md`](ASSET-ALTERNATIVES.md) 4.4 节对应表格中的值，且 2021 窗口分数与 `docs/preset-results.json`、README 预设表一致；
- `rank_first` 由两个窗口的分数直接比较得出，不再信任手写布尔；
- 前瞻观察计数分两层。`rule.prospective_ledger` 指向本地账本（`out/forward/guard-cash-4`，被 `.gitignore` 忽略）：账本存在时 `prospective_observations` 必须等于实际 `record.json` 条数，账本不存在（CI 的全新克隆）时这条断言跳过，所以本地积累观察不会把 CI 弄红，但本地仍必须同步该字段。另一条不依赖账本的断言始终生效：记录里声称的观察数达到 756 且外部检验仍差于基线时，例外必须已经撤销。
