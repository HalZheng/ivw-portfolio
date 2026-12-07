"""run-due scheduling, dedupe and holdings-based reminder events."""

from __future__ import annotations

from pathlib import Path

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


def _plan_dir(result: dict) -> Path:
    event = next(item for item in result["accounts"][0]["events"] if item["event_type"] == "SIGNAL_DUE")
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


def test_non_session_returns_not_session(tmp_path):
    result = run_due(_repo(tmp_path), ["demo"], "2026-01-31", source="fixture")
    assert result["status"] == "not_session"
    assert result["accounts"] == []


def test_signal_day_creates_plan_and_dedupes(tmp_path):
    root = _repo(tmp_path)
    first = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "SIGNAL_DUE" in _types(first)
    plan_dir = _plan_dir(first)
    assert (plan_dir / "plan.json").exists()
    assert (plan_dir / "planned.csv").exists()
    assert not (plan_dir / "actual.csv").exists()

    second = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert second["accounts"][0]["events"] == []

    forced = run_due(root, ["demo"], SIGNAL, source="fixture", force=True)
    assert "SIGNAL_DUE" in _types(forced)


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


def test_holdings_missing_event(tmp_path):
    root = _repo(tmp_path)
    holdings_path(root, "demo").unlink()
    result = run_due(root, ["demo"], SIGNAL, source="fixture")
    assert "HOLDINGS_MISSING" in _types(result)


def test_missing_snapshot_data_event(tmp_path):
    result = run_due(_repo(tmp_path), ["demo"], SIGNAL, source="snapshot")
    assert "DATA_MISSING" in _types(result)


def test_report_written(tmp_path):
    root = _repo(tmp_path)
    result = run_due(root, ["demo"], SIGNAL, source="fixture")
    report = Path(result["accounts"][0]["report"])
    assert report.exists()
    text = report.read_text(encoding="utf-8")
    assert "SIGNAL_DUE" in text
    assert "SYNTHETIC_DATA" in text
