"""Strategy signal layer and the personal execution layer built on it."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw.cli import main
from ivw.config import load_account
from ivw.errors import InvVolError
from ivw.holdings import holdings_path, replace_holdings
from ivw.service import build_account_plan, build_strategy_signal
from ivw.signal import load_signal

SIGNAL = "2026-01-30"


def _repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path, capital=1_000_000, start="2025-12-01", periods=60, vary=True)


def _add_account(root: Path, account_id: str, cash: float, positions: dict[str, int]) -> None:
    directory = root / "accounts" / account_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "account.yaml").write_text(
        yaml.safe_dump({
            "id": account_id,
            "label": account_id,
            "role": "primary",
            "preset": "test",
            "data_source": "fixture",
        }),
        encoding="utf-8",
    )
    replace_holdings(
        directory / "holdings.json",
        as_of="2026-01-05",
        cash=cash,
        positions=positions,
    )


def _account_yaml(root: Path) -> dict:
    path = root / "accounts" / "demo" / "account.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _write_account_yaml(root: Path, data: dict) -> None:
    path = root / "accounts" / "demo" / "account.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_signal_needs_no_holdings(tmp_path):
    root = _repo(tmp_path)
    holdings_path(root, "demo").unlink()

    bundle = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    signal = bundle.signal

    assert (bundle.signal_dir / "signal.json").exists()
    assert (bundle.signal_dir / "targets.csv").exists()
    assert (bundle.signal_dir / "signal.md").exists()
    assert sum(signal.targets.values()) == pytest.approx(1.0, abs=1e-6)
    assert set(signal.prices) == {"A", "B"}
    assert load_signal(bundle.signal_dir).signal_hash == signal.signal_hash


def test_signal_cli(tmp_path, capsys):
    root = _repo(tmp_path)
    assert main([
        "--root", str(root), "signal", "--preset", "test",
        "--as-of", SIGNAL, "--source", "fixture",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["signal_hash"]
    assert payload["targets"]["CASH"] > 0
    assert Path(payload["signal_dir"]).exists()


def test_signal_cli_rejects_non_signal_date(tmp_path, capsys):
    root = _repo(tmp_path)
    assert main(["--root", str(root), "signal", "--preset", "test", "--as-of", "2026-02-10"]) == 1
    assert "NOT_SIGNAL_DATE" in capsys.readouterr().err


def test_signal_is_reused_until_data_changes(tmp_path):
    root = _repo(tmp_path)
    first = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    second = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert first.signal.signal_hash == second.signal.signal_hash
    assert first.signal_dir == second.signal_dir

    panel_path = root / "examples" / "fixtures" / "panel.csv"
    frame = pd.read_csv(panel_path)
    frame.loc[frame.index[-1], "A"] = float(frame.loc[frame.index[-1], "A"]) * 1.05
    frame.to_csv(panel_path, index=False)

    third = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert third.signal.data_hash != first.signal.data_hash
    assert third.signal.signal_hash != first.signal.signal_hash


def test_one_signal_drives_different_account_plans(tmp_path):
    root = _repo(tmp_path)
    _add_account(root, "other", 300_000, {"A": 5_000})

    first = build_account_plan(root, "demo", SIGNAL, source="fixture")
    second = build_account_plan(root, "other", SIGNAL, source="fixture")

    assert first.signal.signal_hash == second.signal.signal_hash
    assert first.signal_dir == second.signal_dir
    assert first.plan["targets"] == second.plan["targets"]
    assert first.plan["orders"] != second.plan["orders"]
    assert first.plan["equity"] != second.plan["equity"]


def test_strategy_hash_ignores_personal_parameters(tmp_path):
    root = _repo(tmp_path)
    account, _, _ = load_account(root, "demo")
    strategy_hash = account.spec.strategy_hash
    execution_hash = account.execution_hash

    raw = _account_yaml(root)
    _write_account_yaml(root, {**raw, "fees": {"bps": 8, "min": 5}})
    personal, _, _ = load_account(root, "demo")
    assert personal.spec.strategy_hash == strategy_hash
    assert personal.execution_hash != execution_hash

    _write_account_yaml(root, {**raw, "strategy": {"min_cash_ratio": 0.05}})
    cash, _, _ = load_account(root, "demo")
    assert cash.spec.strategy_hash == strategy_hash
    assert cash.execution_hash != execution_hash

    _write_account_yaml(root, {**raw, "strategy": {"lookback": 30}})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"


def test_plan_uses_the_strategy_source_not_the_account_source(tmp_path):
    root = _repo(tmp_path)
    raw = _account_yaml(root)
    _write_account_yaml(root, {**raw, "data_source": "snapshot"})

    bundle = build_account_plan(root, "demo", SIGNAL)
    published = build_strategy_signal(root, "test", SIGNAL)

    assert bundle.signal.signal_hash == published.signal.signal_hash
    assert bundle.signal_dir == published.signal_dir
    assert bundle.plan["source"] == "fixture"


def test_plan_reports_achieved_weights_and_order_cap_shortfall(tmp_path):
    root = _repo(tmp_path)
    raw = _account_yaml(root)
    _write_account_yaml(
        root,
        {**raw, "execution": {"lot": 100, "min_trade": 0.005, "max_order_pct": 0.10}},
    )

    plan = build_account_plan(root, "demo", SIGNAL, source="fixture").plan

    assert set(plan["achieved_weights"]) == set(plan["targets"])
    assert plan["max_abs_drift"] > 0
    assert any(item["reason"] == "ORDER_CAP" for item in plan["shortfalls"])
    assert plan["achieved_weights"]["CASH"] >= plan["min_cash_ratio"] - 1e-6
    for symbol, drift in plan["residual_drift"].items():
        assert abs(drift - (plan["achieved_weights"][symbol] - plan["targets"][symbol])) < 1e-5
