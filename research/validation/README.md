# 外部检验脚本（版本控制）

`docs/EXTERNAL-VALIDATION.md` 引用的三个检验在这里，不再是 `out/research/` 里的临时文件：

| 入口 | 作用 | 产物摘要 |
|---|---|---|
| `_pbo_dsr.py` | CSCV PBO + Deflated Sharpe | `results/pbo_dsr.log` |
| `_increment_bootstrap.py` | 候选相对 `guard-cash-4` 的月度增量块自举 | `results/increment_bootstrap.log` |
| `_cross_market.py` | 美股 ETF 池跨市场检验 | `results/cross_market_v2_v3.log` |
| `_history_2005_2014.py` | A 股 2005–2014 代理历史 | `results/history_2005_2014_v2_v3.log` |
| `window2019/_v4_external.py` | 按当前 v4 口径重算跨市场与代理历史 | `results/v4_external.log` |
| `_erp_external.py` | 全风险资产 ERP 口径（2026-12-28 曾用默认，现研究候选）的跨市场外部检验 | `results/erp_external.log`、`results/erp_external.json` |

其余 `_lab.py`、`_gc_robust.py`、`_frontier*.py` 等是这些入口的本地依赖，随入口一起提交，保证新克隆能按文件追溯实现。

数据仍按本地运行产物处理：脚本在 `out/research/` 读写缓存（Yahoo JSON、`_pbo_returns_*.csv` 等），该目录被 `.gitignore` 忽略；结果摘要日志提交在本目录的 `results/`，与 `docs/EXTERNAL-VALIDATION.md` 的表格对应。历史日志中的 v2/v3 是当时的评分口径，不能与当前 v4 分数直接比较。v2/v3 已从生产评分中移除，脚本现在用 v4，`v2`/`v3` 键只为兼容旧调用点保留为 v4 的别名。

在仓库根目录运行（先安装 `pip install -e ".[research]"` 以获取 scipy / scikit-learn）：

```bash
PYTHONPATH=src python research/validation/_pbo_dsr.py
PYTHONPATH=src python research/validation/_increment_bootstrap.py
PYTHONPATH=src python research/validation/_cross_market.py
PYTHONPATH=src python research/validation/_history_2005_2014.py
PYTHONPATH=src python research/validation/window2019/_v4_external.py
PYTHONPATH=src python research/validation/_erp_external.py
```

`_pbo_dsr.py` 先生成 `_pbo_returns_{current,early}.csv`，`_increment_bootstrap.py` 再读取它们。跨市场与代理历史脚本会按需从公开源下载数据到 `out/research/`，首次运行需要网络。

离线冒烟（不需要网络或本地行情，CI 会跑）：

```bash
python research/validation/smoke.py
```

`pbo.py` 只依赖 numpy/pandas，保存 CSCV 的纯计算部分，`_pbo_dsr.py` 与冒烟脚本共用同一份实现。
