# 默认策略场外费率与 QDII 替代研究脚本（版本控制）

`docs/OFFMARKET-FEES.md` 引用的临时研究脚本，随仓库提交以便读者核对费用口径和计算步骤：

| 脚本 | 作用 |
|---|---|
| `_default_otc_fees.py` | `guard-cash-4 + 515450` 映射到支付宝场外基金的 A/C 费用差额与评分 |
| `_default_otc_nav_replay.py` | 用场外基金真实净值重放信号与净值曲线 |
| `_etf_signal_otc_exec.py` | ETF 公共信号 + 场外基金执行 |
| `_qdii_alt_score.py` | QDII 替代候选筛选打分 |
| `_sub_006555.py` | 006555 替代候选对照 |

脚本仍在 `out/research/` 读写本地缓存（行情、净值、申购状态快照、输出 JSON），该目录被 `.gitignore` 忽略。脚本里的费率与申购状态核验日期见各文件注释及 `docs/OFFMARKET-FEES.md`；未提交生产代码或预设。
