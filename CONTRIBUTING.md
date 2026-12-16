# 贡献指南

## 开发环境

```bash
python -m venv .venv
python -m pip install -e ".[dev]"
python -m pytest -q --cov=ivw --cov-report=term
python -m ruff check src tests
```

测试必须离线运行，不应依赖腾讯、东财或任何在线服务。

## 变更原则

- 保持架构扁平，不为单一功能引入新框架；
- 策略和执行规则优先写成纯函数；
- 回测与实盘整手计划必须共用 `ivw.execution`；
- 数据缺失默认 fail-closed；
- 未实现配置必须在加载时拒绝；
- 任何金融口径变化都要更新 `docs/BACKTEST.md` 和测试；
- 不提交真实持仓、账户、密码、券商对账单或通知密钥。

## 提交前检查

```bash
python -m pytest -q --cov=ivw --cov-report=term
python -m ruff check src tests
python -m build
ivw backtest --config config/backtest.example.yaml
ivw doctor --account demo
ivw plan --account demo --as-of 2026-10-30 --source fixture
```

默认 `config/backtest.yaml` 需要使用者先生成本地行情快照，CI 不运行它。如果修改了策略或执行口径，必须同步更新 `docs/BACKTEST.md` 和可复现测试样例。

## Pull Request

请说明：

1. 变更目的；
2. 行为变化；
3. 兼容性和迁移影响；
4. 测试证据；
5. 数据来源或金融口径变化。

涉及公司行动、收益、费用、交易日历或订单执行的改动，应附可复现样例。
