"""CLI end-to-end paths for holdings snapshots, plans and reports."""

from __future__ import annotations

import json
from pathlib import Path

from helpers_repo import make_repo

from ivw.cli import main
from ivw.holdings import holdings_path, load_holdings
from ivw.planner import load_plan

START = "2025-12-01"
SIGNAL = "2026-01-30"


def _repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path, capital=1_000_000, start=START, periods=60, vary=True)


def _run(root: Path, *args: str) -> None:
    assert main(["--root", str(root), *args]) == 0


def _plan_via_cli(root: Path) -> Path:
    _run(root, "plan", "--account", "demo", "--as-of", SIGNAL, "--source", "fixture")
    return root / "accounts" / "demo" / "plans" / SIGNAL


def test_plan_and_report_via_cli(tmp_path, capsys):
    root = _repo(tmp_path)
    plan_dir = _plan_via_cli(root)
    plan = load_plan(plan_dir)
    assert plan["orders"]
    assert plan["holdings"] == {}
    assert "holdings_hash" in plan
    assert not (plan_dir / "actual.csv").exists()

    capsys.readouterr()
    _run(root, "report", "--account", "demo", "--as-of", "2026-02-10", "--source", "fixture")
    assert "demo · 2026-02-10" in capsys.readouterr().out
    assert (root / "accounts" / "demo" / "reports" / "2026-02-10.md").exists()


def test_holdings_set_replaces_latest_snapshot(tmp_path, capsys):
    root = _repo(tmp_path)
    _run(
        root,
        "holdings",
        "set",
        "--account",
        "demo",
        "--date",
        "2026-01-30",
        "--cash",
        "250000",
        "--position",
        "510300=1000",
        "--position",
        "510500=2000",
        "--notes",
        "broker screenshot",
    )
    output = json.loads(capsys.readouterr().out)
    assert output["cash"] == 250_000.0
    assert output["positions"] == {"510300": 1000, "510500": 2000}
    assert output["notes"] == "broker screenshot"
    holdings = load_holdings(holdings_path(root, "demo"))
    assert holdings.positions == {"510300": 1000, "510500": 2000}


def test_holdings_set_requires_complete_snapshot(tmp_path, capsys):
    root = _repo(tmp_path)
    assert main([
        "--root", str(root), "holdings", "set", "--account", "demo",
        "--date", "2026-01-30", "--cash", "100000",
    ]) == 1
    assert "HOLDINGS_INVALID" in capsys.readouterr().err


def test_holdings_set_empty_clears_positions(tmp_path, capsys):
    root = _repo(tmp_path)
    _run(
        root,
        "holdings",
        "set",
        "--account",
        "demo",
        "--date",
        "2026-01-30",
        "--cash",
        "100000",
        "--empty",
    )
    assert json.loads(capsys.readouterr().out)["positions"] == {}


def test_changed_holdings_make_existing_plan_stale(tmp_path, capsys):
    root = _repo(tmp_path)
    _plan_via_cli(root)
    _run(
        root,
        "holdings",
        "set",
        "--account",
        "demo",
        "--date",
        "2026-01-30",
        "--cash",
        "900000",
        "--empty",
    )
    capsys.readouterr()
    assert main([
        "--root", str(root), "plan", "--account", "demo", "--as-of", SIGNAL, "--source", "fixture",
    ]) == 1
    assert "PLAN_STALE" in capsys.readouterr().err


def test_holdings_show_and_doctor(tmp_path, capsys):
    root = _repo(tmp_path)
    _run(root, "holdings", "show", "--account", "demo")
    output = json.loads(capsys.readouterr().out)
    assert output["cash"] == 1_000_000.0

    _run(root, "doctor", "--account", "demo", "--source", "fixture")
    text = capsys.readouterr().out
    assert "OK holdings" in text
    assert "OK panel" in text
