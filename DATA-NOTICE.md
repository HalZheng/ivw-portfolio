# 数据声明

本仓库的 MIT License 只适用于项目源代码和项目原创文档，**不适用于任何第三方行情、公司行动或公告数据**。

## 仓库不包含真实数据

`examples/fixtures/` 是合成测试数据，仅用于自动测试和离线演示；`examples/actions/seed.example.csv` 是只有表头的空模板，不含真实公司行动记录。仓库不提供 `bars.csv`、真实行情快照或已核验的公司行动清单。

真实数据由使用者在本地生成：

```bash
cp examples/actions/seed.example.csv data/actions/seed.csv
ivw data sync --account demo --start 2020-01-01 --end 2026-12-07
ivw data check --account demo --as-of 2026-12-07
ivw data snapshot --account demo --as-of 2026-12-07 --sessions 1600 --allow-missing
```

生成的 `data/market.db`、`data/actions/`、`data/snapshot/` 均被 `.gitignore` 排除，不会被提交或随项目分发。

## 使用者的责任

- 腾讯日 K 是默认主源，东财是可选校验源；使用前请确认相应服务条款和许可范围；
- 公司行动检测结果必须人工核对基金管理人公告和上交所披露，再写入本地 `data/actions/seed.csv`；
- 不要将第三方数据当作项目代码的一部分再分发；
- 回测结果仅对应你本地获取的数据和参数，不代表未来收益。

本声明不是法律意见。
