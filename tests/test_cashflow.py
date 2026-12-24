"""Append-only cash-flow ledger and holdings cash sync."""

from __future__ import annotations

import json

import pytest
from helpers_repo import make_repo

from ivw.cli import main
from ivw.holdings import holdings_path, load_holdings


def command(root, capsys, *args):
    assert main(["--root", str(root), *args, "--account", "demo"]) == 0
    return json.loads(capsys.readouterr().out)


def test_flow_add_is_idempotent_and_syncs_holdings(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)

    first = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "5000",
        "--note", "工资", "--also-cash", "--request-id", "msg-1",
    )
    assert first["duplicate"] is False
    assert first["entry"]["amount"] == 5000.0
    assert first["holdings"]["cash"] == 15000.0
    assert first["holdings"]["as_of"] == "2026-01-08"
    assert first["performance"]["refreshed"] is True
    assert (root / "accounts" / "demo" / "reports" / "performance.html").exists()

    again = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "5000",
        "--note", "工资", "--also-cash", "--request-id", "msg-1",
    )
    assert again["duplicate"] is True
    assert again["entry"]["id"] == first["entry"]["id"]
    assert again["holdings"] is None
    assert load_holdings(holdings_path(root, "demo")).cash == 15000.0

    outflow = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-12", "--amount", "-2000",
        "--note", "取现", "--also-cash",
    )
    assert outflow["holdings"]["cash"] == 13000.0
    assert outflow["holdings"]["as_of"] == "2026-01-12"

    history = command(root, capsys, "holdings", "history")
    assert len(history) >= 2

    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-13", "--amount", "100", "--if-hash", "deadbeef",
    ]) == 1
    assert "CASHFLOW_STALE" in capsys.readouterr().err

    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-08", "--amount", "6000", "--request-id", "msg-1",
    ]) == 1
    assert "already used with date" in capsys.readouterr().err

    listing = command(root, capsys, "cashflow", "list")
    assert listing["active_count"] == 2
    assert listing["net_flow"] == 3000.0

    voided = command(root, capsys, "cashflow", "void", "--id", first["entry"]["id"], "--note", "记错")
    assert voided["void"]["amount"] == -5000.0
    assert voided["cash_reversed"] is True
    assert voided["holdings"]["cash"] == 8000.0
    after_void = command(root, capsys, "cashflow", "list")
    assert after_void["active_count"] == 1
    assert after_void["net_flow"] == -2000.0
    statuses = {row["id"]: row["status"] for row in after_void["entries"]}
    assert statuses[first["entry"]["id"]] == "voided"
    assert statuses[voided["void"]["id"]] == "void"

    before_failed = after_void["entry_count"]
    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-15", "--amount", "-999999", "--also-cash",
    ]) == 1
    assert "HOLDINGS_INVALID" in capsys.readouterr().err
    after_failed = command(root, capsys, "cashflow", "list")
    assert after_failed["entry_count"] == before_failed
    assert load_holdings(holdings_path(root, "demo")).cash == 8000.0

    assert main([
        "--root", str(root), "cashflow", "void", "--account", "demo",
        "--id", first["entry"]["id"],
    ]) == 1
    assert "already voided" in capsys.readouterr().err


def test_flow_requires_also_cash_inside_existing_snapshot_window(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    command(
        root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "5000",
        "--also-cash",
    )
    capsys.readouterr()
    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-07", "--amount", "100",
    ]) == 1
    assert "already-in-cash" in capsys.readouterr().err

    # --also-cash must not apply a backdated flow to a snapshot that already includes it.
    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-08", "--amount", "500", "--also-cash",
    ]) == 1
    assert "--already-in-cash instead of --also-cash" in capsys.readouterr().err
    assert load_holdings(holdings_path(root, "demo")).cash == 15000.0

    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-05", "--amount", "100", "--also-cash",
    ]) == 1
    assert "previous holdings snapshot" in capsys.readouterr().err

    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-08", "--amount", "0", "--also-cash",
    ]) == 1
    assert "non-zero" in capsys.readouterr().err


def test_backdated_also_cash_cannot_double_count_cash_or_profit(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    command(root, capsys, "holdings", "update", "--date", "2026-01-20", "--cash", "1300")
    command(root, capsys, "cashflow", "add", "--date", "2026-01-18", "--amount", "500", "--already-in-cash")
    capsys.readouterr()
    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-18", "--amount", "500", "--also-cash",
    ]) == 1
    assert "--already-in-cash" in capsys.readouterr().err
    assert load_holdings(holdings_path(root, "demo")).cash == 1300.0
    listing = command(root, capsys, "cashflow", "list")
    assert listing["active_count"] == 1
    assert listing["net_flow"] == 500.0


def test_void_auto_reverses_cash_without_flag(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    added = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "5000", "--also-cash",
    )
    assert added["entry"]["cash_applied"] is True
    assert added["entry"]["cash_applied_amount"] == 5000.0
    capsys.readouterr()
    voided = command(root, capsys, "cashflow", "void", "--id", added["entry"]["id"])
    assert voided["cash_reversed"] is True
    assert voided["holdings"]["cash"] == 10000.0
    assert "反向计入" in voided["reminder"]
    perf = command(root, capsys, "performance", "--as-of", "2026-01-15", "--json")
    assert perf["cumulative_pnl"] == pytest.approx(0.0, abs=0.01)
    assert perf["twrr"]["annualized"] == pytest.approx(0.0, abs=1e-6)


def test_void_with_also_cash_reverses_snapshot_cash(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    added = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "5000",
        "--also-cash",
    )
    assert load_holdings(holdings_path(root, "demo")).cash == 15000.0
    voided = command(
        root, capsys, "cashflow", "void", "--id", added["entry"]["id"], "--also-cash",
    )
    assert voided["holdings"]["cash"] == 10000.0
    assert voided["void"]["amount"] == -5000.0
    assert load_holdings(holdings_path(root, "demo")).cash == 10000.0
    assert "反向计入" in voided["reminder"]

    perf = command(root, capsys, "performance", "--as-of", "2026-01-15", "--json")
    assert perf["ending_equity"] == pytest.approx(10000.0, abs=0.01)
    assert perf["net_invested"] == pytest.approx(10000.0, abs=0.01)
    assert perf["cumulative_pnl"] == pytest.approx(0.0, abs=0.01)


def test_flow_already_in_cash_after_snapshot_update(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    command(root, capsys, "holdings", "update", "--date", "2026-01-08", "--cash", "15000")
    result = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "5000",
        "--note", "工资", "--already-in-cash",
    )
    assert result["entry"]["amount"] == 5000.0
    assert load_holdings(holdings_path(root, "demo")).cash == 15000.0

    perf = command(root, capsys, "performance", "--as-of", "2026-01-15", "--json")
    assert perf["ending_equity"] == pytest.approx(15000.0, abs=0.01)
    assert perf["net_invested"] == pytest.approx(15000.0, abs=0.01)
    assert perf["cumulative_pnl"] == pytest.approx(0.0, abs=0.01)

    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-12", "--amount", "100", "--already-in-cash",
    ]) == 1
    assert "cannot already be included" in capsys.readouterr().err

    assert main([
        "--root", str(root), "cashflow", "add", "--account", "demo",
        "--date", "2026-01-12", "--amount", "100", "--already-in-cash", "--also-cash",
    ]) == 1
    assert "mutually exclusive" in capsys.readouterr().err


def test_opening_command_sets_tracking_start(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    opening = command(root, capsys, "cashflow", "opening")
    assert opening["opening"]["date"] == "2026-01-05"
    assert opening["opening"]["equity"] == 10000.0

    assert main([
        "--root", str(root), "cashflow", "opening", "--account", "demo",
    ]) == 1
    assert "already set" in capsys.readouterr().err

    replaced = command(
        root, capsys, "cashflow", "opening", "--date", "2026-01-12",
        "--equity", "10000", "--force",
    )
    assert replaced["opening"]["date"] == "2026-01-12"

    assert main([
        "--root", str(root), "cashflow", "opening", "--account", "demo",
        "--date", "2026-01-12", "--equity", "12000", "--force",
    ]) == 1
    assert "differs from snapshot-reconstructed equity" in capsys.readouterr().err

    perf = command(root, capsys, "performance", "--as-of", "2026-01-16", "--json")
    assert perf["start"] == "2026-01-12"
    assert perf["opening"]["source"] == "ledger"
    assert perf["opening"]["equity"] == 10000.0
