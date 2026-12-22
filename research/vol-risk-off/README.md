# 波动风控否证研究脚本（版本控制）

`docs/VOL-RISK-OFF.md` 引用的探索脚本，随仓库提交以便读者核对试验口径：

| 文件 | 作用 |
|---|---|
| `_sweep1.py` / `_sweep2.py` / `_sweep3.py` | 网格试验，输出 `out/research/_sweep*.csv` |
| `_alt.py` | 层次风险平价、下行波动/expected shortfall、GARCH 等替代配权 |
| `_band.py` | 目标平滑、换手缓冲、目标死区 |
| `_lab.py` / `_core.py` | 上述脚本共用的数据加载与目标权重辅助 |

脚本从 `out/research/` 读取缓存行情（被 `.gitignore` 忽略），从 `examples/` 导入研究样本辅助函数。这些试探全部看过同一批历史，结果不能当作独立发现。
