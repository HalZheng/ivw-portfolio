"""One-step plan fill entry: positions, cash, fees and partial-fill confirmations."""

from __future__ import annotations

import json

import pytest
from helpers_repo import make_repo

from ivw.cli import main
from ivw.config import load_account
from ivw.holdings import holdings_path, load_holdings, make_holdings, save_holdings
from ivw.service import build_account_plan

SIGNAL = "2026-01-30"
EXEC = "2026-02-02"


def command(root, capsys, *args):
    assert main(["--root", str(root), *args, "--account", "demo"]) == 0
    return json.loads(capsys.readouterr().out)


def _repo(tmp_path, capital=100_000.0):
    return make_repo(tmp_path, capital=capital, start="2025-12-01", periods=85, vary=True)


def test_fill_records_partial_and_incremental_buys_with_cash_and_fee(tmp_path, capsys):
    root = _repo(tmp_path)
    bundle = build_account_plan(root, "demo", SIGNAL)
    plan = bundle.plan
    assert plan["mode"] == "lots"
    buys = [order for order in plan["orders"] if order["side"] == "BUY"]
    assert len(buys) >= 2
    first, second = buys[0], buys[1]
    before = load_holdings(holdings_path(root, "demo"))
    partial = max(1, second["shares"] // 2)
    price = round(float(first["price_ref"]) + 0.05, 3)

    payload = command(
        root, capsys, "fill", "--date", EXEC,
        "--fill", f"{first['order_id']}=all@{price}",
        "--fill", f"{second['sequence']}={partial}",
        "--fee", "7.5",
    )
    first_amount = round(first["shares"] * price, 2)
    second_amount = round(partial * float(second["price_ref"]), 2)
    assert payload["status"] == "partial"
    assert payload["confirmation"]["status"] == "partial"
    assert payload["fee"] == 7.5 and payload["fee_source"] == "manual"
    assert payload["cash_before"] == before.cash
    assert payload["cash"] == pytest.approx(before.cash - first_amount - second_amount - 7.5)
    assert payload["positions"][first["symbol"]] == first["shares"]
    assert payload["positions"][second["symbol"]] == partial
    assert payload["fills"][0]["price_defaulted"] is False
    assert payload["fills"][1]["price_defaulted"] is True
    assert any("部分成交" in warning for warning in payload["warnings"])
    assert any("按计划参考价" in warning for warning in payload["warnings"])
    assert payload["holdings_hash"]
    saved = load_holdings(holdings_path(root, "demo"))
    assert saved.cash == pytest.approx(payload["cash"])
    assert len(saved.confirmation["fills"]) == 2

    remaining = [item for item in payload["orders"] if item["remaining_shares"] > 0]
    args: list[str] = ["fill", "--date", "2026-02-03"]
    for item in remaining:
        args.extend(["--fill", f"{item['order_id']}={item['remaining_shares']}"])
    done = command(root, capsys, *args)
    assert done["status"] == "executed"
    assert done["confirmation"]["status"] == "executed"
    assert done["fee_source"] == "estimated"
    assert done["fee"] > 0
    assert done["confirmation"]["fee"] == pytest.approx(7.5 + done["fee"])
    assert all(item["remaining_shares"] == 0 for item in done["orders"])
    assert len(done["confirmation"]["fills"]) == 2 + len(remaining)
    assert any("未提供 --fee" in warning for warning in done["warnings"])
    assert done["cash"] == pytest.approx(payload["cash"] - done["gross_buy"] - done["fee"])
    assert load_holdings(holdings_path(root, "demo")).confirmation["status"] == "executed"


def test_fill_handles_sell_and_only_touches_filled_orders(tmp_path, capsys):
    root = _repo(tmp_path)
    save_holdings(
        holdings_path(root, "demo"),
        make_holdings("2026-01-05", 100_000.0, {"A": 90_000}),
    )
    bundle = build_account_plan(root, "demo", SIGNAL)
    plan = bundle.plan
    sell = next(order for order in plan["orders"] if order["side"] == "SELL" and order["asset"] == "A")
    assert any(order["side"] == "BUY" for order in plan["orders"])
    before = load_holdings(holdings_path(root, "demo"))
    filled = min(1_000, sell["shares"])
    price = round(float(sell["price_ref"]) - 0.1, 3)

    payload = command(
        root, capsys, "fill", "--date", EXEC,
        "--fill", f"{sell['order_id']}={filled}@{price}",
    )

    assert payload["status"] == "partial"
    assert payload["positions"]["A"] == 90_000 - filled
    assert payload["cash"] == pytest.approx(
        before.cash + round(filled * price, 2) - payload["fee"]
    )
    assert payload["gross_sell"] == pytest.approx(round(filled * price, 2))
    assert payload["gross_buy"] == 0.0
    sell_status = next(item for item in payload["orders"] if item["order_id"] == sell["order_id"])
    assert sell_status["filled_shares"] == filled
    assert sell_status["remaining_shares"] == max(0, sell["shares"] - filled)


def test_fill_updates_mapped_product_and_flags_guidance_pending(tmp_path, capsys):
    root = _repo(tmp_path)
    account = load_account(root, "demo")[0]
    save_holdings(
        holdings_path(root, "demo"),
        make_holdings(
            "2026-01-05", 10_000.0, {},
            products={"alt": {"asset": "A", "kind": "exchange", "amount": 1000,
                              "as_of": "2026-01-05"}},
        ),
    )
    plan_dir = root / "accounts" / "demo" / "plans" / SIGNAL
    plan_dir.mkdir(parents=True)
    plan = {
        "signal_date": SIGNAL,
        "effective_date": EXEC,
        "strategy_hash": account.spec.strategy_hash,
        "plan_hash": "manual-plan",
        "orders": [{
            "order_id": "O-20260130-001", "sequence": 1, "side": "SELL",
            "symbol": "alt", "asset": "A", "shares": 400,
            "price_ref": 5.0, "amount": 2000.0, "fee": 5.0,
        }],
        "guidance": {"rows": [
            {"asset": "A", "adjustment": -2000.0, "order_sequence": 1},
            {"asset": "B", "adjustment": 123.45, "order_sequence": None, "product": "fund"},
        ]},
    }
    (plan_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    payload = command(
        root, capsys, "fill", "--date", EXEC,
        "--fill", "O-20260130-001=200@5.2",
        "--plan-hash", "manual-plan",
    )
    assert payload["products"]["alt"]["amount"] == 800
    assert payload["products"]["alt"]["as_of"] == EXEC
    assert payload["cash"] == pytest.approx(10_000.0 + 1040.0 - payload["fee"])
    assert payload["status"] == "partial"
    assert payload["guidance_pending"] is True
    assert any("场外或金额指引" in warning for warning in payload["warnings"])

    final = command(root, capsys, "fill", "--date", EXEC, "--fill", "1=200")
    assert final["products"]["alt"]["amount"] == 600
    assert final["cash"] == pytest.approx(payload["cash"] + 1000.0 - final["fee"])


def test_fill_rejects_bad_inputs(tmp_path, capsys):
    root = _repo(tmp_path)
    save_holdings(
        holdings_path(root, "demo"),
        make_holdings("2026-01-05", 10_000.0, {"A": 1000}),
    )
    account = load_account(root, "demo")[0]
    plan_dir = root / "accounts" / "demo" / "plans" / SIGNAL
    plan_dir.mkdir(parents=True)
    plan = {
        "signal_date": SIGNAL,
        "effective_date": EXEC,
        "strategy_hash": account.spec.strategy_hash,
        "plan_hash": "manual-plan",
        "orders": [{
            "order_id": "O-20260130-001", "sequence": 1, "side": "SELL",
            "symbol": "A", "asset": "A", "shares": 1000,
            "price_ref": 10.0, "amount": 10000.0, "fee": 5.0,
        }],
        "guidance": {"rows": []},
    }
    (plan_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def run(*extra):
        return main(["--root", str(root), "fill", "--account", "demo", *extra])

    assert run("--date", EXEC, "--fill", "missing=100") == 1
    assert "HOLDINGS_INVALID" in capsys.readouterr().err
    assert run("--date", EXEC, "--fill", "O-20260130-001=1001") == 1
    assert "HOLDINGS_INVALID" in capsys.readouterr().err
    assert run("--date", "2026-01-31", "--fill", "O-20260130-001=100") == 1
    assert "PLAN_STALE" in capsys.readouterr().err
    assert run(
        "--date", EXEC, "--fill", "O-20260130-001=100", "--plan-hash", "wrong"
    ) == 1
    assert "PLAN_STALE" in capsys.readouterr().err
    assert run("--date", EXEC, "--fill", "O-20260130-001=100", "--fee", "-1") == 1
    assert "HOLDINGS_INVALID" in capsys.readouterr().err
