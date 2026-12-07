"""Minimal repository scaffold for cash-flow tests."""

from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import yaml

from ivw.holdings import replace_holdings


def make_repo(
    tmp_path: Path,
    *,
    capital: float = 100_000.0,
    prices: dict[str, float] | None = None,
    start: str = "2026-01-05",
    periods: int = 5,
    vary: bool = False,
) -> Path:
    root = Path(tmp_path)
    (root / "config" / "presets").mkdir(parents=True)
    (root / "accounts" / "demo").mkdir(parents=True)
    (root / "examples" / "fixtures").mkdir(parents=True)

    index = pd.bdate_range(start, periods=periods)
    panel = pd.DataFrame({"date": index.strftime("%Y-%m-%d")})
    for offset, (symbol, price) in enumerate((prices or {"A": 10.0, "B": 10.0}).items()):
        if vary:
            panel[symbol] = [
                round(float(price) * (1.0 + 0.01 * math.sin((position + offset) / 2.0)), 4)
                for position in range(len(index))
            ]
        else:
            panel[symbol] = [float(price)] * len(index)
    panel.to_csv(root / "examples" / "fixtures" / "panel.csv", index=False)
    pd.DataFrame(
        columns=["symbol", "ex_date", "record_date", "pay_date", "type", "cash_per_share", "ratio", "source"]
    ).to_csv(root / "examples" / "fixtures" / "actions.csv", index=False)

    (root / "config" / "system.yaml").write_text(
        yaml.safe_dump({
            "schema_version": "2.0",
            "data": {
                "panel": "examples/fixtures/panel.csv",
                "actions": "examples/fixtures/actions.csv",
                "db": "data/market.db",
                "snapshot_dir": "data/snapshot/latest",
                "seed_actions": "data/actions/seed.csv",
            },
            "runtime": {"timezone": "Asia/Shanghai"},
        }),
        encoding="utf-8",
    )
    (root / "config" / "assets.yaml").write_text(
        yaml.safe_dump({
            "assets": {
                "A": {"name": "A", "exchange": "SH", "lot": 100},
                "B": {"name": "B", "exchange": "SH", "lot": 100},
            }
        }),
        encoding="utf-8",
    )
    (root / "config" / "presets" / "test.yaml").write_text(
        yaml.safe_dump({
            "preset_id": "test",
            "strategy": {
                "type": "inverse_vol",
                "lookback": 20,
                "max_weight": 0.60,
                "cap_basis": "invested",
                "target_cash_weight": 0.10,
                "min_cash_ratio": 0.10,
                "execution_buffer": 0.002,
            },
            "schedule": {"every": 1, "unit": "month", "anchor": "last", "execute": "next_open"},
            "execution": {"lot": 100, "min_trade": 0.005, "max_order_pct": None},
            "fees": {"bps": 5, "min": 5},
            "alerts": {"drift": 0.0001},
        }),
        encoding="utf-8",
    )
    (root / "accounts" / "demo" / "account.yaml").write_text(
        yaml.safe_dump({
            "id": "demo",
            "label": "演示账户",
            "role": "primary",
            "preset": "test",
            "data_source": "fixture",
            "universe": ["A", "B"],
        }),
        encoding="utf-8",
    )
    replace_holdings(
        root / "accounts" / "demo" / "holdings.json",
        as_of="2026-01-05",
        cash=capital,
        positions={},
    )
    return root
