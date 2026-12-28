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
from ivw.holdings import holdings_path, make_holdings, replace_holdings, save_holdings
from ivw.service import account_gap, build_account_plan, build_strategy_signal
from ivw.signal import load_signal, verify_signal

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
    on_or_before = frame[frame["date"] <= SIGNAL].index[-1]
    frame.loc[on_or_before, "A"] = float(frame.loc[on_or_before, "A"]) * 1.05
    frame.to_csv(panel_path, index=False)

    third = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert third.signal.data_hash != first.signal.data_hash
    assert third.signal.signal_hash != first.signal.signal_hash


def test_signal_fingerprint_ignores_rows_after_signal_date(tmp_path):
    root = _repo(tmp_path)
    first = build_strategy_signal(root, "test", SIGNAL, source="fixture")

    panel_path = root / "examples" / "fixtures" / "panel.csv"
    frame = pd.read_csv(panel_path)
    next_row = frame.iloc[[-1]].copy()
    next_row["date"] = (pd.Timestamp(frame["date"].iloc[-1]) + pd.offsets.BDay(1)).strftime("%Y-%m-%d")
    next_row["A"] = float(next_row["A"].iloc[0]) * 1.10
    pd.concat([frame, next_row], ignore_index=True).to_csv(panel_path, index=False)

    second = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert second.signal.data_hash == first.signal.data_hash
    assert second.signal.signal_hash == first.signal.signal_hash
    assert (second.signal_dir / "signal.json").read_bytes() == (first.signal_dir / "signal.json").read_bytes()


def test_signal_fingerprint_ignores_actions_after_signal_date(tmp_path):
    root = _repo(tmp_path)
    first = build_strategy_signal(root, "test", SIGNAL, source="fixture")

    actions_path = root / "examples" / "fixtures" / "actions.csv"
    row = {
        "symbol": "A", "ex_date": "2026-02-02", "record_date": "", "pay_date": "",
        "type": "cash_dividend", "cash_per_share": 0.1, "ratio": "", "source": "test",
    }
    pd.DataFrame([row]).to_csv(actions_path, index=False)

    second = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert second.signal.data_hash == first.signal.data_hash

    pd.DataFrame([{**row, "ex_date": "2026-01-29"}]).to_csv(actions_path, index=False)
    third = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert third.signal.data_hash != first.signal.data_hash


def test_tampered_signal_is_rejected_and_rebuilt_from_inputs(tmp_path):
    root = _repo(tmp_path)
    first = build_account_plan(root, "demo", SIGNAL, source="fixture")
    original_targets = dict(first.signal.targets)

    signal_file = first.signal_dir / "signal.json"
    raw = json.loads(signal_file.read_text(encoding="utf-8"))
    raw["targets"] = {"A": 0.0, "B": 0.0, "CASH": 1.0}
    signal_file.write_text(json.dumps(raw), encoding="utf-8")

    tampered = load_signal(first.signal_dir)
    with pytest.raises(InvVolError) as error:
        verify_signal(tampered)
    assert error.value.code == "SIGNAL_INVALID"

    healed = build_account_plan(root, "demo", SIGNAL, source="fixture")
    assert healed.signal.targets == original_targets
    stored = json.loads(signal_file.read_text(encoding="utf-8"))
    assert stored["targets"] == pytest.approx(original_targets)

    signal_file.unlink()
    partial = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert signal_file.exists()
    assert partial.signal.targets == original_targets


def test_signal_algorithm_version_rebuilds_cached_signal(tmp_path):
    from ivw.signal import STRATEGY_ALGORITHM_VERSION

    root = _repo(tmp_path)
    first = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    original_targets = dict(first.signal.targets)
    signal_file = first.signal_dir / "signal.json"
    raw = json.loads(signal_file.read_text(encoding="utf-8"))
    raw.pop("algorithm_version")
    raw["targets"] = {"A": 0.0, "B": 0.0, "CASH": 1.0}
    signal_file.write_text(json.dumps(raw), encoding="utf-8")

    second = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert second.signal.targets == original_targets
    assert second.signal.algorithm_version == STRATEGY_ALGORITHM_VERSION
    stored = json.loads(signal_file.read_text(encoding="utf-8"))
    assert stored["algorithm_version"] == STRATEGY_ALGORITHM_VERSION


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


def test_account_target_cash_override_derives_its_own_signal(tmp_path):
    root = _repo(tmp_path)
    raw = _account_yaml(root)
    _write_account_yaml(root, {**raw, "strategy": {"target_cash_weight": 0.0}})

    variant = build_account_plan(root, "demo", SIGNAL, source="fixture")
    published = build_strategy_signal(root, "test", SIGNAL, source="fixture")

    assert "CASH" not in variant.signal.targets
    assert sum(variant.signal.targets.values()) == pytest.approx(1.0)
    assert published.signal.targets["CASH"] == pytest.approx(0.10)
    assert variant.signal.strategy_hash != published.signal.strategy_hash
    assert variant.signal.signal_hash != published.signal.signal_hash
    assert variant.signal_dir != published.signal_dir
    assert variant.plan["strategy_hash"] == variant.signal.strategy_hash
    assert variant.plan["targets"]["CASH"] == pytest.approx(0.0)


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


def _switch_repo(tmp_path: Path) -> Path:
    root = _repo(tmp_path)
    panel_path = root / "examples" / "fixtures" / "panel.csv"
    frame = pd.read_csv(panel_path)
    frame["C"] = frame["B"] * 1.2
    frame.to_csv(panel_path, index=False)
    assets_path = root / "config" / "assets.yaml"
    assets = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    assets["assets"]["C"] = {"name": "C", "exchange": "SH"}
    assets_path.write_text(yaml.safe_dump(assets), encoding="utf-8")
    preset = yaml.safe_load((root / "config" / "presets" / "test.yaml").read_text(encoding="utf-8"))
    preset.update(preset_id="next", universe=["B", "C"])
    (root / "config" / "presets" / "next.yaml").write_text(yaml.safe_dump(preset), encoding="utf-8")
    raw = _account_yaml(root)
    _write_account_yaml(root, {**raw, "preset": "next"})
    replace_holdings(
        holdings_path(root, "demo"),
        as_of="2026-01-05",
        cash=100_000,
        positions={"A": 5_000, "B": 1_000},
    )
    return root


def test_switching_preset_sells_holdings_outside_new_universe(tmp_path):
    root = _switch_repo(tmp_path)

    plan = build_account_plan(root, "demo", SIGNAL, source="fixture").plan

    assert plan["outside"] == ["A"]
    assert plan["targets"]["A"] == 0.0
    order = next(item for item in plan["orders"] if item["symbol"] == "A")
    assert order["side"] == "SELL" and order["shares"] == 5_000
    assert plan["achieved_weights"]["A"] == 0.0
    assert set(plan["achieved_weights"]) == set(plan["targets"])
    assert any("资产池外持仓" in warning for warning in plan["warnings"])
    row = next(item for item in plan["guidance"]["rows"] if item["asset"] == "A")
    assert row["adjustment"] < 0


def test_gap_shows_exit_guidance_after_switch(tmp_path):
    root = _switch_repo(tmp_path)

    result = account_gap(root, "demo", "2026-02-10")

    row = next(item for item in result["rows"] if item["asset"] == "A")
    assert row["target_weight"] == 0.0
    assert row["adjustment"] == pytest.approx(-row["current"])
    assert result["valuation"]["outside"] == ["A"]


def test_report_marks_outside_holdings(tmp_path, capsys):
    root = _switch_repo(tmp_path)

    assert main(["--root", str(root), "report", "--account", "demo",
                 "--as-of", "2026-02-10", "--source", "fixture"]) == 0
    output = capsys.readouterr().out
    assert "A（资产池外）" in output
    assert "资产池外持仓" in output


def test_execution_day_rechecks_plan_with_outside_exit(tmp_path):
    from ivw.run_due import run_due

    root = _switch_repo(tmp_path)
    first = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "PLAN_DUE" in [item["event_type"] for item in first["accounts"][0]["events"]]
    second = run_due(root, ["demo"], "2026-02-02", source="fixture")
    assert "EXECUTION_DUE" in [item["event_type"] for item in second["accounts"][0]["events"]]


def test_account_snapshot_includes_held_symbols_outside_preset(tmp_path, capsys):
    from helpers_db import database

    from ivw.market import create_schema

    root = _switch_repo(tmp_path)
    db_path = root / "data" / "market.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    create_schema(db_path)
    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    with database(db_path) as connection:
        for symbol in ("A", "B", "C"):
            for offset, day in enumerate(days):
                price = 10.0 + offset
                connection.execute(
                    "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (symbol, day, price, price, price, price, 1000, 1000, "test", "now"),
                )
    assert main(["--root", str(root), "data", "snapshot", "--account", "demo",
                 "--as-of", "2026-01-07", "--sessions", "3"]) == 0
    capsys.readouterr()
    meta = json.loads((root / "data" / "snapshot" / "latest" / "meta.json").read_text(encoding="utf-8"))
    assert meta["symbols"] == ["B", "C", "A"]
    assert meta["sessions"] == 3


def test_holdings_update_can_remove_outside_mapped_product(tmp_path, capsys):
    root = _switch_repo(tmp_path)
    holdings = make_holdings(
        "2026-01-05", 100_000.0, {},
        products={"etf": {"asset": "A", "kind": "exchange", "as_of": "2026-01-05", "amount": 100}},
    )
    save_holdings(holdings_path(root, "demo"), holdings)

    assert main(["--root", str(root), "holdings", "update", "--account", "demo",
                 "--date", "2026-02-02", "--exchange", "etf:A=0"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["products"] == {}


def test_signal_warns_when_universe_has_no_corporate_actions(tmp_path):
    from ivw.errors import ACTIONS_MISSING_WARNING

    root = _repo(tmp_path)
    bundle = build_strategy_signal(root, "test", SIGNAL, source="fixture")
    assert ACTIONS_MISSING_WARNING in bundle.signal.warnings
    plan = build_account_plan(root, "demo", SIGNAL).plan
    assert ACTIONS_MISSING_WARNING in plan["warnings"]

    actions_path = root / "examples" / "fixtures" / "actions.csv"
    pd.DataFrame([{
        "symbol": "A", "ex_date": "2026-01-06", "record_date": None, "pay_date": None,
        "type": "cash_dividend", "cash_per_share": 0.1, "ratio": None, "source": "seed",
    }]).to_csv(actions_path, index=False)
    rebuilt = build_strategy_signal(root, "test", SIGNAL, source="fixture", force=True)
    assert ACTIONS_MISSING_WARNING not in rebuilt.signal.warnings


def test_lots_plan_keeps_preference_warning(tmp_path):
    root = _repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = _account_yaml(root)
    raw["preferences"] = {"A": {"buy": "000001"}}
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    plan = build_account_plan(root, "demo", SIGNAL).plan
    assert plan["mode"] == "lots"
    assert any("首选产品 000001 未持有或不足" in item for item in plan["warnings"])


def test_confirm_uses_the_plan_covering_the_requested_date(tmp_path, capsys):
    root = make_repo(tmp_path, capital=1_000_000, start="2025-12-01", periods=90, vary=True)
    build_account_plan(root, "demo", SIGNAL)
    build_account_plan(root, "demo", "2026-02-27")
    assert (root / "accounts/demo/plans/2026-02-27/plan.json").exists()
    capsys.readouterr()
    assert main([
        "--root", str(root), "holdings", "confirm", "--account", "demo",
        "--date", "2026-02-02", "--status", "skipped",
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["confirmation"]["status"] == "skipped"


