"""CLI end-to-end paths for holdings snapshots, plans and reports."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw.cli import main
from ivw.errors import SYNTHETIC_DATA_WARNING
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


def test_synthetic_warning_is_ascii():
    assert SYNTHETIC_DATA_WARNING.isascii()


def test_plan_and_report_via_cli(tmp_path, capsys):
    root = _repo(tmp_path)
    plan_dir = _plan_via_cli(root)
    plan = load_plan(plan_dir)
    assert plan["orders"]
    assert plan["holdings"] == {}
    assert "holdings_hash" in plan
    assert any("SYNTHETIC_DATA" in item for item in plan["warnings"])
    assert not (plan_dir / "actual.csv").exists()
    plan_md = (plan_dir / "plan.md").read_text(encoding="utf-8")
    assert "ivw fill" in plan_md and "ivw holdings set" not in plan_md

    capsys.readouterr()
    _run(root, "report", "--account", "demo", "--as-of", "2026-02-10", "--source", "fixture")
    output = capsys.readouterr().out
    assert "demo · 2026-02-10" in output
    assert "SYNTHETIC_DATA" in output
    report = root / "accounts" / "demo" / "reports" / "2026-02-10.md"
    assert report.exists()
    assert "SYNTHETIC_DATA" in report.read_text(encoding="utf-8")


def test_plan_cli_serializes_full_plan_payload(tmp_path, capsys):
    root = _repo(tmp_path)
    plan_dir = _plan_via_cli(root)
    payload = json.loads(capsys.readouterr().out)
    plan = load_plan(plan_dir)
    for key in (
        "account", "plan_dir", "signal_dir", "execution_hash", "data_hash", "config_hash",
        "universe", "outside", "prices", "min_cash_ratio", "holdings_hash", "schema_version",
        "valuation", "guidance", "orders", "shortfalls", "warnings", "plan_hash",
    ):
        assert key in payload, key
    assert payload["valuation"] == plan["valuation"]
    assert payload["guidance"] == plan["guidance"]
    assert payload["execution_hash"] == plan["execution_hash"]
    assert payload["data_hash"] == plan["data_hash"]
    assert Path(payload["plan_dir"]).exists() and Path(payload["signal_dir"]).exists()


def test_signal_cli_serializes_full_signal_payload(tmp_path, capsys):
    root = _repo(tmp_path)
    assert main([
        "--root", str(root), "signal", "--preset", "test",
        "--as-of", SIGNAL, "--source", "fixture",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    for key in (
        "schema_version", "algorithm_version", "preset", "universe", "signal_date",
        "effective_date", "targets", "prices", "volatility_annualized", "source",
        "strategy_hash", "data_hash", "signal_hash", "warnings", "signal_dir",
    ):
        assert key in payload, key
    assert Path(payload["signal_dir"]).exists()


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


def test_doctor_warns_missing_action_seed_for_real_sources(tmp_path, capsys):
    root = _repo(tmp_path)
    assert main([
        "--root", str(root), "doctor", "--account", "demo", "--source", "snapshot",
    ]) == 1
    text = capsys.readouterr().out
    assert "ERROR data snapshot" in text
    assert "WARN ACTIONS_SEED_MISSING" in text


def test_holdings_show_and_doctor(tmp_path, capsys):
    root = _repo(tmp_path)
    _run(root, "holdings", "show", "--account", "demo")
    output = json.loads(capsys.readouterr().out)
    assert output["cash"] == 1_000_000.0

    _run(root, "doctor", "--account", "demo", "--source", "fixture")
    text = capsys.readouterr().out
    assert "OK holdings" in text
    assert "OK data panel" in text


def test_plan_uses_strategy_source_while_report_uses_account_source(tmp_path, capsys):
    root = _repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    account_path.write_text(yaml.safe_dump({**raw, "data_source": "snapshot"}), encoding="utf-8")

    _run(root, "plan", "--account", "demo", "--as-of", SIGNAL)
    plan = load_plan(root / "accounts" / "demo" / "plans" / SIGNAL)
    assert plan["source"] == "fixture"

    assert main([
        "--root", str(root), "report", "--account", "demo", "--as-of", "2026-02-10",
    ]) == 1
    assert "DATA_MISSING" in capsys.readouterr().err


def test_backtest_end_latest_uses_last_fixture_session(tmp_path):
    root = _repo(tmp_path)
    (root / "config" / "backtest.latest.yaml").write_text(yaml.safe_dump({
        "universe": ["A", "B"],
        "strategy": {"type": "inverse_vol", "lookback": 20, "max_weight": 0.6},
        "schedule": {"unit": "month", "anchor": "last", "execute": "next_open"},
        "execution": {"lot": 100},
        "fees": {"bps": 5, "min": 5},
        "data": {
            "source": "fixture",
            "panel": "examples/fixtures/panel.csv",
            "open_panel": "examples/fixtures/panel.csv",
            "actions": "examples/fixtures/actions.csv",
        },
        "backtest": {"start": "2026-01-05", "end": "latest", "initial_cash": 100000, "out": "out/latest"},
    }), encoding="utf-8")

    _run(root, "backtest", "--config", "config/backtest.latest.yaml")

    panel = pd.read_csv(root / "examples" / "fixtures" / "panel.csv")
    summary = json.loads((root / "out" / "latest" / "summary.json").read_text(encoding="utf-8"))
    assert summary["period"]["end"] == panel.iloc[-1]["date"]


def test_system_strict_verify_is_default_for_data_sync(tmp_path, capsys, monkeypatch):
    import ivw.service as service_module

    root = _repo(tmp_path)
    system_path = root / "config" / "system.yaml"
    raw = yaml.safe_load(system_path.read_text(encoding="utf-8"))
    raw["data"]["strict_verify"] = True
    system_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    captured = {}

    def fake_sync(*args, **kwargs):
        captured.update(kwargs)
        return {"symbols": {}, "warnings": []}

    monkeypatch.setattr(service_module, "sync_bars", fake_sync)
    _run(root, "data", "sync", "--account", "demo", "--end", "2026-01-30")
    capsys.readouterr()
    assert captured["strict"] is True


def test_doctor_reports_corrupt_snapshot_and_bad_holdings(tmp_path, capsys):
    root = _repo(tmp_path)
    snapshot = root / "data" / "snapshot" / "latest"
    snapshot.mkdir(parents=True)
    (snapshot / "meta.json").write_text("{bad", encoding="utf-8")
    assert main([
        "--root", str(root), "doctor", "--account", "demo", "--source", "snapshot",
    ]) == 1
    assert "ERROR data snapshot" in capsys.readouterr().out

    holdings_path = root / "accounts" / "demo" / "holdings.json"
    holdings_path.write_text("{bad", encoding="utf-8")
    assert main([
        "--root", str(root), "doctor", "--account", "demo", "--source", "fixture",
    ]) == 1
    output = capsys.readouterr().out
    assert "ERROR holdings" in output
    assert "HOLDINGS_INVALID" in output


def test_ops_runs_data_check_snapshot_without_notify(tmp_path, capsys, monkeypatch):
    import ivw.service as service_module

    root = _repo(tmp_path)
    captured = {}

    def fake_sync(db, symbols, start, end, **kwargs):
        captured["sync"] = (symbols, start, end, kwargs)
        return {"symbols": {}, "warnings": []}

    def fake_check(db, symbols, as_of, **kwargs):
        captured["check"] = (symbols, as_of)
        return [{"level": "OK", "code": "DATA_OK", "message": "ok"}]

    def fake_snapshot(db, directory, symbols, as_of, **kwargs):
        captured["snapshot"] = (symbols, as_of, kwargs)
        return {"snapshot_id": "test"}

    monkeypatch.setattr(service_module, "sync_bars", fake_sync)
    monkeypatch.setattr(service_module, "check_data", fake_check)
    monkeypatch.setattr(service_module, "write_snapshot", fake_snapshot)

    _run(root, "ops", "--account", "demo", "--as-of", "2026-01-30", "--skip-notify")
    payload = json.loads(capsys.readouterr().out)
    assert captured["sync"][0] == ["A", "B"]
    assert captured["sync"][2] == "2026-01-30"
    assert captured["check"][1] == "2026-01-30"
    assert captured["snapshot"][2]["sessions"] == 120
    assert payload["status"] == "ok"
    assert payload["data"]["snapshot"] == {"snapshot_id": "test"}
    assert "notify" not in payload


def test_ops_delivers_notify_with_skip_data(tmp_path, capsys, monkeypatch):
    import ivw.notify as notify_module
    import ivw.run_due as run_due_module

    root = _repo(tmp_path)
    monkeypatch.setattr(
        run_due_module,
        "run_due",
        lambda root, accounts, as_of, source=None, force=False: {
            "status": "ok",
            "accounts": [{"account_id": "demo", "events": []}],
        },
    )
    monkeypatch.setattr(
        notify_module,
        "notify_account",
        lambda root, account_id, as_of, **kwargs: {
            "account_id": account_id,
            "status": "would_send",
        },
    )
    assert main([
        "--root", str(root), "ops", "--account", "demo", "--as-of", "2026-01-30",
        "--skip-data", "--dry-run",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["data"] == {"skipped": True}
    assert payload["notify"]["dry_run"] is True
    assert payload["notify"]["accounts"][0]["status"] == "would_send"


def test_ops_observe_covers_every_candidate_universe(tmp_path, capsys, monkeypatch):
    import types
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import ivw.service as service_module
    from ivw.observe import CANDIDATES

    root = _repo(tmp_path)
    captured = {}
    monkeypatch.setattr(
        service_module,
        "load_strategy_spec",
        lambda root, preset: types.SimpleNamespace(universe=("Z1", "Z2")),
    )
    monkeypatch.setattr(service_module, "sync_bars", lambda *a, **k: {"symbols": {}, "warnings": []})
    monkeypatch.setattr(service_module, "check_data", lambda *a, **k: [{"level": "OK"}])

    def fake_snapshot(db, directory, symbols, as_of, **kwargs):
        captured["symbols"] = list(symbols)
        return {"snapshot_id": "test"}

    def fake_observe(root, preset, now):
        captured.setdefault("observe", []).append(preset)
        return {"preset": preset}

    monkeypatch.setattr(service_module, "write_snapshot", fake_snapshot)
    monkeypatch.setattr(service_module, "observe", fake_observe)
    from ivw.calendar import is_session
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    if not is_session(today):
        pytest.skip("ops --observe is real-time only and skips non-session days")
    assert main([
        "--root", str(root), "ops", "--account", "demo", "--as-of", today,
        "--skip-notify", "--observe",
    ]) == 0
    assert captured["symbols"] == ["A", "B", "Z1", "Z2"]
    assert captured["observe"] == list(CANDIDATES)
    capsys.readouterr()


def test_ops_observe_rejects_non_today_as_of(tmp_path, capsys):
    root = _repo(tmp_path)
    assert main([
        "--root", str(root), "ops", "--account", "demo", "--as-of", "2026-01-30",
        "--skip-notify", "--observe",
    ]) == 1
    assert "ops --observe is real-time only" in capsys.readouterr().err


def test_ops_non_session_skips_sync_snapshot_observe_and_notify(
    tmp_path, capsys, monkeypatch
):
    import ivw.service as service_module

    root = _repo(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("non-session ops must not run data/observe/notify steps")

    for name in ("sync_bars", "check_data", "write_snapshot", "observe", "notify_accounts"):
        monkeypatch.setattr(service_module, name, forbidden)

    # 2026-01-01: Thursday New Year closure; 2026-01-03: Saturday.
    for day in ("2026-01-01", "2026-01-03"):
        assert main(["--root", str(root), "ops", "--as-of", day]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "not_session"
        assert payload["as_of"] == day
        assert payload["data"] == {"skipped": True, "reason": "not_session"}
        assert "notify" not in payload and "observe" not in payload
        assert not (root / "data").exists()

    result, failed = service_module.run_ops(root, as_of="2026-01-01", observe_all=False)
    assert failed is False and result["status"] == "not_session"
