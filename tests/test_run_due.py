"""run-due scheduling, dedupe and the two-layer event split."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml
from helpers_repo import make_repo

from ivw.holdings import holdings_path, load_holdings, replace_holdings
from ivw.planner import load_plan
from ivw.run_due import run_due

SIGNAL = "2026-01-30"
EFFECTIVE = "2026-02-02"


def _repo(tmp_path: Path) -> Path:
    return make_repo(
        tmp_path,
        capital=1_000_000,
        start="2025-12-01",
        periods=60,
        vary=True,
    )


def _types(result: dict) -> list[str]:
    return [event["event_type"] for event in result["accounts"][0]["events"]]


def _signal_types(result: dict) -> list[str]:
    return [event["event_type"] for event in result["signals"][0]["events"]]


def _signal_event(result: dict) -> dict:
    return next(item for item in result["signals"][0]["events"] if item["event_type"] == "SIGNAL_DUE")


def _plan_dir(result: dict) -> Path:
    event = next(item for item in result["accounts"][0]["events"] if item["event_type"] == "PLAN_DUE")
    return Path(event["payload"]["plan_dir"])


def _apply_plan_to_holdings(root: Path, plan: dict) -> None:
    current = load_holdings(holdings_path(root, "demo"))
    positions = dict(current.positions)
    for order in plan["orders"]:
        symbol = order["symbol"]
        sign = 1 if order["side"] == "BUY" else -1
        positions[symbol] = positions.get(symbol, 0) + sign * int(order["shares"])
    replace_holdings(
        holdings_path(root, "demo"),
        as_of=plan["effective_date"],
        cash=plan["cash_after"],
        positions={symbol: shares for symbol, shares in positions.items() if shares},
    )


def _add_account(root: Path, account_id: str, *, data_source: str) -> None:
    directory = root / "accounts" / account_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "account.yaml").write_text(
        yaml.safe_dump({
            "id": account_id,
            "label": account_id,
            "role": "primary",
            "preset": "test",
            "data_source": data_source,
        }),
        encoding="utf-8",
    )
    replace_holdings(
        directory / "holdings.json",
        as_of="2026-01-05",
        cash=300_000,
        positions={},
    )


def test_non_session_returns_not_session(tmp_path):
    result = run_due(_repo(tmp_path), ["demo"], "2026-01-31", source="fixture")
    assert result["status"] == "not_session"
    assert result["accounts"] == []
    assert result["signals"] == []


def test_signal_day_emits_signal_and_plan_then_dedupes(tmp_path):
    root = _repo(tmp_path)
    first = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "SIGNAL_DUE" in _signal_types(first)
    assert "PLAN_DUE" in _types(first)
    assert "SIGNAL_DUE" not in _types(first)

    signal_event = _signal_event(first)
    signal_dir = Path(signal_event["payload"]["signal_dir"])
    assert (signal_dir / "signal.json").exists()
    assert (signal_dir / "targets.csv").exists()
    assert "orders" not in signal_event["payload"]
    assert signal_event["payload"]["targets"]

    plan_dir = _plan_dir(first)
    assert (plan_dir / "plan.json").exists()
    assert (plan_dir / "planned.csv").exists()
    assert not (plan_dir / "actual.csv").exists()

    second = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert second["accounts"][0]["events"] == []
    assert second["signals"][0]["events"] == []

    forced = run_due(root, ["demo"], SIGNAL, source="fixture", force=True)
    assert "SIGNAL_DUE" in _signal_types(forced)
    assert "PLAN_DUE" in _types(forced)


def test_signal_is_emitted_without_any_holdings(tmp_path):
    root = _repo(tmp_path)
    holdings_path(root, "demo").unlink()
    result = run_due(root, ["demo"], SIGNAL, source="fixture")

    assert "SIGNAL_DUE" in _signal_types(result)
    assert "HOLDINGS_MISSING" in _types(result)
    assert "PLAN_DUE" not in _types(result)


def test_execution_day_requests_latest_holdings(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL, source="fixture")
    result = run_due(root, ["demo"], EFFECTIVE, source="fixture")
    assert "EXECUTION_DUE" in _types(result)
    assert "HOLDINGS_STALE" not in _types(result)
    event = next(item for item in result["accounts"][0]["events"] if item["event_type"] == "EXECUTION_DUE")
    assert event["payload"]["holdings_as_of"] == "2026-01-05"


def test_stale_holdings_event_after_execution_day(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL, source="fixture")
    result = run_due(root, ["demo"], "2026-02-10", source="fixture")
    assert "HOLDINGS_STALE" in _types(result)


def test_drift_alert_after_holdings_are_replaced(tmp_path):
    root = _repo(tmp_path)
    signal = run_due(root, ["demo"], SIGNAL, source="fixture")
    plan = load_plan(_plan_dir(signal))
    assert plan["orders"]
    _apply_plan_to_holdings(root, plan)

    result = run_due(root, ["demo"], "2026-02-10", source="fixture")
    events = _types(result)
    assert "HOLDINGS_STALE" not in events
    assert "DRIFT_ALERT" in events

    panel = root / "examples/fixtures/panel.csv"
    prices = pd.read_csv(panel, index_col="date")
    prices.drop("2026-02-11").to_csv(panel)
    assert _types(run_due(root, ["demo"], "2026-02-11", source="fixture")) == ["DATA_STALE"]


def test_holdings_missing_event(tmp_path):
    root = _repo(tmp_path)
    holdings_path(root, "demo").unlink()
    result = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "HOLDINGS_MISSING" in _types(result)


def test_missing_snapshot_data_event(tmp_path):
    result = run_due(_repo(tmp_path), ["demo"], SIGNAL, source="snapshot")
    assert "DATA_MISSING" in _types(result)
    assert "DATA_MISSING" in _signal_types(result)


def test_reports_written(tmp_path):
    root = _repo(tmp_path)
    result = run_due(root, ["demo"], SIGNAL, source="fixture")

    account_report = Path(result["accounts"][0]["report"])
    assert account_report.exists()
    account_text = account_report.read_text(encoding="utf-8")
    assert "PLAN_DUE" in account_text
    assert "SYNTHETIC_DATA" in account_text

    signal_report = Path(result["signals"][0]["report"])
    assert signal_report.exists()
    signal_text = signal_report.read_text(encoding="utf-8")
    assert "SIGNAL_DUE" in signal_text


def test_forced_rerun_reuses_published_plan(tmp_path):
    root = _repo(tmp_path)
    first = run_due(root, ["demo"], SIGNAL, source="fixture")
    plan_dir = _plan_dir(first)
    plan_file = plan_dir / "plan.json"
    before = plan_file.read_bytes()
    plan_hash = load_plan(plan_dir)["plan_hash"]

    forced = run_due(root, ["demo"], SIGNAL, source="fixture", force=True)

    assert "SIGNAL_DUE" in _signal_types(forced)
    assert "PLAN_DUE" in _types(forced)
    assert plan_file.read_bytes() == before
    assert load_plan(plan_dir)["plan_hash"] == plan_hash


def test_signal_day_holdings_change_does_not_overwrite_plan(tmp_path):
    root = _repo(tmp_path)
    first = run_due(root, ["demo"], SIGNAL, source="fixture")
    plan_dir = _plan_dir(first)
    before = (plan_dir / "plan.json").read_bytes()

    replace_holdings(holdings_path(root, "demo"), as_of="2026-01-05", cash=900_000, positions={})
    second = run_due(root, ["demo"], SIGNAL, source="fixture")

    assert _types(second) == ["PLAN_STALE"]
    assert (plan_dir / "plan.json").read_bytes() == before


def test_one_signal_per_strategy_whatever_account_source(tmp_path):
    root = _repo(tmp_path)
    _add_account(root, "other", data_source="snapshot")

    result = run_due(root, ["demo", "other"], SIGNAL)

    assert len(result["signals"]) == 1
    assert "SIGNAL_DUE" in _signal_types(result)
    assert result["signals"][0]["source"] == "fixture"

    accounts = {item["account_id"]: item for item in result["accounts"]}
    assert accounts["demo"]["signal_source"] == "fixture"
    assert accounts["other"]["signal_source"] == "fixture"
    assert accounts["other"]["source"] == "snapshot"

    other_types = [event["event_type"] for event in accounts["other"]["events"]]
    assert "PLAN_DUE" in other_types
    assert "DATA_MISSING" in other_types


def test_changed_signal_data_on_same_day_reemits_signal_due(tmp_path):
    root = _repo(tmp_path)
    first = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "SIGNAL_DUE" in _signal_types(first)

    panel_path = root / "examples" / "fixtures" / "panel.csv"
    frame = pd.read_csv(panel_path)
    frame.loc[frame["date"] <= SIGNAL, "B"] = frame.loc[frame["date"] <= SIGNAL, "B"] * 1.02
    frame.to_csv(panel_path, index=False)

    second = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "SIGNAL_DUE" in _signal_types(second)
    rebuilt = _signal_event(second)
    assert rebuilt["payload"]["signal_hash"] != _signal_event(first)["payload"]["signal_hash"]
