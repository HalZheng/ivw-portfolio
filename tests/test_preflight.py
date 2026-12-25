"""Preflight gates: session/close, git code policy, seed, market data and OTC quotes."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw import calendar as calendar_module
from ivw import market as market_module
from ivw import preflight as preflight_module
from ivw.cli import main
from ivw.config import load_account, load_system
from ivw.errors import InvVolError
from ivw.preflight import (
    check_git_code,
    resolve_session,
    run_preflight,
    run_quotes_check,
    run_seed_check,
)
from ivw.valuation import account_quote_products

TARGET = "2026-01-30"


def _repo(tmp_path: Path, *, data_source: str = "fixture") -> Path:
    root = make_repo(tmp_path, capital=100_000, start="2025-10-01", periods=120, vary=True)
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["data_source"] = data_source
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    preset_path = root / "config" / "presets" / "test.yaml"
    preset_raw = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    preset_raw["data_source"] = data_source
    preset_path.write_text(yaml.safe_dump(preset_raw), encoding="utf-8")
    assets_path = root / "config" / "assets.yaml"
    assets_raw = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    assets_raw["assets"]["510300"] = {"name": "300ETF", "exchange": "SH"}
    assets_path.write_text(yaml.safe_dump(assets_raw), encoding="utf-8")
    system_path = root / "config" / "system.yaml"
    system_raw = yaml.safe_load(system_path.read_text(encoding="utf-8"))
    system_raw["data"]["snapshot_sessions"] = 10
    system_raw["data"]["history_start"] = "2026-01-01"
    system_path.write_text(yaml.safe_dump(system_raw), encoding="utf-8")
    return root


def _seed_db_and_snapshot(root: Path, *, as_of: str = TARGET, sessions: int = 10) -> None:
    seed = root / "data" / "actions" / "seed.csv"
    if not seed.exists():
        seed.parent.mkdir(parents=True, exist_ok=True)
        seed.write_text(
            "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
            "A,cash_dividend,2025-06-02,0.01,,manual\n"
            "B,cash_dividend,2025-06-02,0.01,,manual\n",
            encoding="utf-8",
        )
    panel = pd.read_csv(root / "examples" / "fixtures" / "panel.csv", index_col="date")
    panel.index = pd.to_datetime(panel.index)
    symbols = list(panel.columns)
    db_path = root / "data" / "market.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    market_module.create_schema(db_path)
    rows = [
        (
            symbol, day.strftime("%Y-%m-%d"), float(value), float(value),
            float(value), float(value), 0.0, 0.0, "fixture", "2026-01-01T00:00:00+08:00",
        )
        for day, record in panel.iterrows()
        for symbol, value in record.items()
    ]
    with market_module._connect(db_path) as connection:
        connection.executemany(
            "INSERT OR REPLACE INTO bars "
            "(symbol, date, open, high, low, close, volume, amount, source, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    market_module.write_snapshot(
        db_path,
        root / "data" / "snapshot" / "latest",
        symbols,
        as_of,
        sessions=sessions,
        seed_actions=root / "data" / "actions" / "seed.csv",
        allow_missing=True,
    )


def _clean_seed_summary(**overrides) -> dict:
    summary = {
        "seed": "data/actions/seed.csv",
        "start": "2026-01-01",
        "end": "2026-01-30",
        "symbols": ["A", "B"],
        "fetched_symbols": 2,
        "failed_symbols": [],
        "dry_run": False,
        "written": False,
        "added": 0,
        "unchanged": 2,
        "conflicts": 0,
        "conflict_details": [],
        "review_skipped": [],
        "duplicates": 0,
        "rows": 2,
        "warnings": [],
        "note": "seed.csv 无变化（已是最新）。",
    }
    summary.update(overrides)
    return summary


def test_system_timezone_must_be_asia_shanghai(tmp_path):
    root = _repo(tmp_path)
    system_path = root / "config" / "system.yaml"
    raw = yaml.safe_load(system_path.read_text(encoding="utf-8"))
    raw["runtime"]["timezone"] = "UTC"
    system_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(InvVolError) as excinfo:
        load_system(root)
    assert excinfo.value.code == "CONFIG_INVALID"


def test_resolve_session_signal_morning_and_not_session():
    sh = "Asia/Shanghai"
    premarket = resolve_session("signal", now=pd.Timestamp("2026-12-25 10:30", tz=sh))
    assert premarket["status"] == "blocked" and premarket["code"] == "NOT_CLOSED"
    closed = resolve_session("signal", now=pd.Timestamp("2026-12-25 15:05", tz=sh))
    assert closed["status"] == "ok" and closed["target"] == "2026-12-25"
    weekend = resolve_session("signal", now=pd.Timestamp("2026-12-26 15:30", tz=sh))
    assert weekend["status"] == "not_session"
    morning = resolve_session("morning", now=pd.Timestamp("2026-12-25 09:00", tz=sh))
    assert morning["status"] == "ok" and morning["target"] == "2026-12-24"
    historical = resolve_session("daily", as_of="2026-01-30", now=pd.Timestamp("2026-12-25 10:00", tz=sh))
    assert historical["status"] == "ok" and historical["target"] == "2026-01-30"
    holiday = resolve_session("signal", now=pd.Timestamp("2027-01-01 15:30", tz=sh))
    assert holiday["status"] == "not_session"


def test_market_closed_guard_blocks_intraday_sync_and_snapshot(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setattr(
        calendar_module, "shanghai_now",
        lambda: pd.Timestamp("2026-12-25 10:30", tz="Asia/Shanghai"),
    )
    with pytest.raises(InvVolError) as excinfo:
        calendar_module.require_market_closed("2026-12-25")
    assert excinfo.value.code == "NOT_CLOSED"
    with pytest.raises(InvVolError) as excinfo:
        market_module.sync_bars(root / "data" / "market.db", ["A"], "2026-01-01", "2026-12-25")
    assert excinfo.value.code == "NOT_CLOSED"
    with pytest.raises(InvVolError) as excinfo:
        market_module.write_snapshot(
            root / "data" / "market.db", root / "data" / "snapshot" / "latest",
            ["A"], "2026-12-25",
        )
    assert excinfo.value.code == "NOT_CLOSED"
    assert not (root / "data" / "market.db").exists()
    # Previous closed session and post-close today remain allowed.
    calendar_module.require_market_closed("2026-12-24")
    monkeypatch.setattr(
        calendar_module, "shanghai_now",
        lambda: pd.Timestamp("2026-12-25 15:30", tz="Asia/Shanghai"),
    )
    calendar_module.require_market_closed("2026-12-25")


def test_resolve_signal_rejects_intraday_month_end_plan(tmp_path, monkeypatch):
    from ivw.service import build_account_plan

    root = _repo(tmp_path, data_source="snapshot")
    monkeypatch.setattr(
        calendar_module, "shanghai_now",
        lambda: pd.Timestamp("2026-12-31 10:30", tz="Asia/Shanghai"),
    )
    with pytest.raises(InvVolError) as excinfo:
        build_account_plan(root, "demo", "2026-12-31")
    assert excinfo.value.code == "NOT_CLOSED"


def test_git_check_policies_and_auto_fast_forward(tmp_path):
    root = tmp_path
    assert check_git_code(root, policy="auto")["check"]["code"] == "CODE_CHECK_UNAVAILABLE"
    (root / ".git").mkdir()

    def make_runner(*, behind: int = 0, ahead: int = 0, dirty: bool = False,
                    pull_ok: bool = True, changed: str = "src/ivw/foo.py",
                    fetch_ok: bool = True, new_head: str = "bbb222"):
        calls: list[list[str]] = []

        def run(args: list[str]) -> tuple[int, str, str]:
            calls.append(args)
            if args[:2] == ["rev-parse", "--abbrev-ref"]:
                return 0, "main", ""
            if args == ["rev-parse", "HEAD"]:
                if "pull" in [c[0] for c in calls]:
                    return 0, new_head, ""
                return 0, "aaa111", ""
            if args == ["status", "--porcelain"]:
                return 0, " M src/ivw/foo.py" if dirty else "", ""
            if args == ["fetch", "origin"]:
                return (0, "", "") if fetch_ok else (1, "", "no network")
            if args[:2] == ["rev-parse", "origin/main"]:
                return 0, new_head if behind else "aaa111", ""
            if args[:2] == ["rev-list", "--count"]:
                ref = args[2]
                return 0, str(behind if ref.startswith("HEAD..") else ahead), ""
            if args == ["pull", "--ff-only"]:
                return (0, "Fast-forward", "") if pull_ok else (1, "", "not possible to fast-forward")
            if args[:3] == ["diff", "--name-only", "aaa111"]:
                return 0, changed, ""
            return 1, "", "unexpected"

        return run, calls

    runner, _ = make_runner(behind=0)
    assert check_git_code(root, policy="auto", git_runner=runner)["check"]["code"] == "CODE_OK"

    runner, _ = make_runner(behind=0, ahead=2)
    ahead_result = check_git_code(root, policy="auto", git_runner=runner)
    assert ahead_result["check"]["code"] == "CODE_AHEAD"
    assert ahead_result["freshness"]["git_ahead"] == 2
    assert ahead_result["freshness"]["git_behind"] == 0

    runner, calls = make_runner(behind=2, dirty=True)
    result = check_git_code(root, policy="auto", git_runner=runner)
    assert result["check"]["code"] == "CODE_BEHIND" and result["updated"] is False
    assert ["pull", "--ff-only"] not in calls

    runner, calls = make_runner(behind=2)
    result = check_git_code(root, policy="check", git_runner=runner)
    assert result["check"]["code"] == "CODE_BEHIND"
    assert ["pull", "--ff-only"] not in calls

    runner, calls = make_runner(behind=2, fetch_ok=False)
    assert check_git_code(root, policy="auto", git_runner=runner)["check"]["code"] == "CODE_CHECK_UNREACHABLE"

    runner, calls = make_runner(behind=2, pull_ok=False)
    assert check_git_code(root, policy="auto", git_runner=runner)["check"]["code"] == "CODE_PULL_FAILED"

    pip_calls: list[list[str]] = []

    def pip_runner(args: list[str]) -> tuple[int, str, str]:
        pip_calls.append(args)
        return 0, "ok", ""

    runner, calls = make_runner(behind=2, changed="pyproject.toml\nsrc/ivw/foo.py")
    result = check_git_code(root, policy="auto", git_runner=runner, pip_runner=pip_runner)
    assert result["updated"] is True
    assert result["check"]["level"] == "ERROR"
    assert result["check"]["code"] == "CODE_UPDATED_RESTART_REQUIRED"
    assert result["freshness"]["dependencies_reinstalled"] is True
    assert result["freshness"]["restart_required"] is True
    assert result["freshness"]["git_head"] == "bbb222"
    assert pip_calls == [["pip", "install", "-e", "."]]

    runner, _ = make_runner(behind=2, changed="docs/DATA.md")
    docs_only = check_git_code(
        root, policy="auto", git_runner=runner,
        strategy_hashes={"test": "old"}, reload_hashes=lambda: {"test": "new"},
    )
    assert docs_only["updated"] is True
    assert docs_only["check"]["code"] == "CODE_STRATEGY_CHANGED"
    assert "restart_required" not in docs_only["freshness"]

    def failing_pip(args: list[str]) -> tuple[int, str, str]:
        return 1, "", "boom"

    runner, _ = make_runner(behind=2, changed="pyproject.toml")
    pip_failed = check_git_code(root, policy="auto", git_runner=runner, pip_runner=failing_pip)
    assert pip_failed["check"]["level"] == "ERROR"
    assert pip_failed["check"]["code"] == "CODE_UPDATE_FAILED"

    runner, _ = make_runner(behind=2)
    assert check_git_code(root, policy="off", git_runner=runner)["check"]["code"] == "CODE_CHECK_OFF"


def test_seed_check_levels_and_meta(tmp_path, monkeypatch):
    root = _repo(tmp_path, data_source="snapshot")
    system = load_system(root)
    calls: list[bool] = []

    def fake_merge(*args, dry_run=True, **kwargs):
        calls.append(dry_run)
        return _clean_seed_summary(dry_run=dry_run)

    monkeypatch.setattr(preflight_module, "merge_dividend_seed", fake_merge)
    result = run_seed_check(root, system, ["A", "B"], TARGET, repair=False)
    assert result["check"]["code"] == "SEED_OK"
    meta = json.loads((root / "data" / "actions" / "seed.meta.json").read_text(encoding="utf-8"))
    assert meta["rows"] == 2 and result["freshness"]["seed_checked_at"] == meta["checked_at"]
    assert result["freshness"]["seed_check_status"] == "SEED_OK"
    checked_at = meta["checked_at"]
    assert calls == [True]

    skipped = run_seed_check(root, system, ["A", "B"], TARGET, source="fixture")
    assert skipped["check"]["code"] == "SEED_CHECK_SKIPPED"
    assert "seed_checked_at" not in skipped["freshness"]
    assert skipped["freshness"]["seed_last_ok_at"] == checked_at

    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(failed_symbols=["B"], warnings=["B: DATA_FETCH_FAILED: x"]),
    )
    unavailable = run_seed_check(root, system, ["A", "B"], TARGET)
    assert unavailable["check"]["code"] == "SEED_CHECK_UNAVAILABLE"
    assert "seed_checked_at" not in unavailable["freshness"]
    assert unavailable["freshness"]["seed_last_ok_at"] == checked_at
    assert unavailable["freshness"]["seed_check_status"] == "SEED_CHECK_UNAVAILABLE"

    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(
            conflicts=1,
            conflict_details=[{"symbol": "A", "ex_date": "2026-01-07"}],
        ),
    )
    conflict = run_seed_check(root, system, ["A", "B"], TARGET)
    assert conflict["check"]["code"] == "SEED_CONFLICT"
    assert "seed_checked_at" not in conflict["freshness"]

    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(
            review_skipped=[{"symbol": "A", "ex_date": "2026-01-09", "event_type": "review"}],
        ),
    )
    assert run_seed_check(root, system, ["A", "B"], TARGET)["check"]["code"] == "SEED_REVIEW_REQUIRED"

    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(added=3, rows=5, written=True),
    )
    check_only = run_seed_check(root, system, ["A", "B"], TARGET, repair=False)
    assert check_only["check"]["code"] == "SEED_OUTDATED"
    assert "seed_checked_at" not in check_only["freshness"]
    assert check_only["freshness"]["seed_last_ok_at"] == checked_at
    repaired = run_seed_check(root, system, ["A", "B"], TARGET, repair=True)
    assert repaired["check"]["code"] == "SEED_OK"
    assert repaired["summary"]["written"] is True
    meta_after = json.loads((root / "data" / "actions" / "seed.meta.json").read_text(encoding="utf-8"))
    assert repaired["freshness"]["seed_checked_at"] == meta_after["checked_at"]
    assert repaired["freshness"]["seed_rows"] == 5


def test_quote_products_include_holdings_and_preferences(tmp_path):
    root = _repo(tmp_path, data_source="snapshot")
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["preferences"] = {"A": {"buy": "000216"}, "B": {"sell": "510300"}}
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    holdings_path = root / "accounts" / "demo" / "holdings.json"
    holdings = json.loads(holdings_path.read_text(encoding="utf-8"))
    holdings["products"] = {"000001": {"asset": "A", "kind": "otc", "amount": 100, "as_of": "2026-01-05"}}
    holdings_path.write_text(json.dumps(holdings), encoding="utf-8")
    account, _, _ = load_account(root, "demo")
    products = account_quote_products(root, account)
    assert products["000001"] == {"kind": "otc"}
    assert products["000216"] == {"kind": "otc"}
    assert products["510300"] == {"kind": "exchange"}


def test_quotes_check_lag_limits_and_repair(tmp_path, monkeypatch):
    root = _repo(tmp_path, data_source="snapshot")
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["preferences"] = {"A": {"buy": "000216"}, "B": {"sell": "510300"}}
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    account, _, _ = load_account(root, "demo")
    account_dir = root / "accounts" / "demo"

    (account_dir / "quotes.json").write_text(json.dumps({
        "000216": {"2026-01-29": 1.5},
        "510300": {"2026-01-30": 4.0},
    }), encoding="utf-8")
    result = run_quotes_check(root, [account], TARGET, repair=False)
    assert result["check"]["code"] == "QUOTES_OK"
    assert result["freshness"]["otc_quotes"] == {"000216": "2026-01-29", "510300": "2026-01-30"}

    (account_dir / "quotes.json").write_text(json.dumps({
        "000216": {"2026-01-26": 1.5},
        "510300": {"2026-01-30": 4.0},
    }), encoding="utf-8")
    stale = run_quotes_check(root, [account], TARGET, repair=False)
    assert stale["check"]["code"] == "DATA_STALE"

    (account_dir / "quotes.json").write_text(json.dumps({
        "000216": {"2026-01-29": 1.5},
        "510300": {"2026-01-29": 4.0},
    }), encoding="utf-8")
    exchange_lag = run_quotes_check(root, [account], TARGET, repair=False)
    assert exchange_lag["check"]["code"] == "DATA_STALE"

    updates: list[dict] = []

    def fake_update(directory: Path, day: str, prices: list[str], sync: dict) -> dict:
        updates.append(sync)
        (directory / "quotes.json").write_text(json.dumps({
            "000216": {"2026-01-30": 1.6},
            "510300": {"2026-01-30": 4.1},
        }), encoding="utf-8")
        return {product: day for product in sync}

    (account_dir / "quotes.json").unlink()
    repaired = run_quotes_check(root, [account], TARGET, repair=True, update=fake_update)
    assert repaired["check"]["code"] == "QUOTES_OK"
    assert repaired["refreshed"] is True
    assert updates and set(updates[0]) == {"000216", "510300"}

    def failing_update(directory: Path, day: str, prices: list[str], sync: dict) -> dict:
        raise InvVolError("DATA_FETCH_FAILED", "000216: timeout")

    (account_dir / "quotes.json").write_text(json.dumps({
        "000216": {"2026-01-29": 1.5},
        "510300": {"2026-01-30": 4.0},
    }), encoding="utf-8")
    warn = run_quotes_check(root, [account], TARGET, repair=True, update=failing_update)
    assert warn["check"]["level"] == "WARN"
    assert warn["check"]["code"] == "QUOTES_REFRESH_FAILED"
    assert warn["refreshed"] is False and warn["details"]
    assert warn["freshness"]["otc_refresh_failed"]
    assert "refresh_failed" in warn["check"]

    (account_dir / "quotes.json").write_text(json.dumps({
        "000216": {"2026-01-26": 1.5},
        "510300": {"2026-01-30": 4.0},
    }), encoding="utf-8")
    stale_fail = run_quotes_check(root, [account], TARGET, repair=True, update=failing_update)
    assert stale_fail["check"]["level"] == "ERROR"
    assert stale_fail["check"]["code"] == "DATA_STALE"
    assert stale_fail["refreshed"] is False
    assert stale_fail["freshness"]["otc_refresh_failed"]


def test_preflight_quotes_refresh_failure_is_warn_without_synced_action(tmp_path, monkeypatch):
    root = _repo(tmp_path, data_source="snapshot")
    _seed_db_and_snapshot(root)
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["preferences"] = {"A": {"buy": "000216"}}
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    (root / "accounts" / "demo" / "quotes.json").write_text(
        json.dumps({"000216": {"2026-01-29": 1.5}}), encoding="utf-8",
    )
    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(dry_run=k.get("dry_run", True)),
    )
    monkeypatch.setattr(
        preflight_module, "refresh_market_data",
        lambda *a, **k: {
            "sync": {"symbols": {}, "warnings": []},
            "checks": [{"level": "OK", "code": "DATA_OK", "message": "ok"}],
            "snapshot": {"asof": TARGET, "sessions": 10},
        },
    )

    def failing_update(*args, **kwargs):
        raise InvVolError("DATA_FETCH_FAILED", "000216: timeout")

    warned = run_preflight(
        root, account_id="demo", as_of=TARGET, mode="daily", repair=True,
        code_policy="off", quote_updater=failing_update,
    )
    assert warned["status"] == "warnings"
    assert "quotes_synced" not in warned["actions"]
    codes = {item["name"]: item["code"] for item in warned["checks"]}
    assert codes["otc_quotes"] == "QUOTES_REFRESH_FAILED"

    def working_update(directory: Path, day: str, prices: list[str], sync: dict) -> dict:
        (directory / "quotes.json").write_text(
            json.dumps({"000216": {"2026-01-30": 1.6}}), encoding="utf-8",
        )
        return {"000216": day}

    ok = run_preflight(
        root, account_id="demo", as_of=TARGET, mode="daily", repair=True,
        code_policy="off", quote_updater=working_update,
    )
    assert ok["status"] == "ok"
    assert "quotes_synced" in ok["actions"]


def test_assess_market_data_and_run_preflight_fixture_and_snapshot(tmp_path, monkeypatch):
    root = _repo(tmp_path, data_source="snapshot")
    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(dry_run=k.get("dry_run", True)),
    )
    missing = run_preflight(root, as_of=TARGET, mode="daily", code_policy="off")
    assert missing["status"] == "blocked"
    assert any(c["code"] == "DATA_MISSING" for c in missing["checks"])

    _seed_db_and_snapshot(root)
    ok = run_preflight(root, as_of=TARGET, mode="daily", code_policy="off")
    assert ok["status"] == "ok", ok
    codes = {c["name"]: c["code"] for c in ok["checks"]}
    assert codes["session_close"] == "SESSION_OK"
    assert codes["code"] == "CODE_CHECK_OFF"
    assert codes["seed"] == "SEED_OK"
    assert codes["market_data"] == "DATA_OK"
    assert codes["otc_quotes"] == "QUOTES_SKIPPED"
    assert ok["freshness"]["snapshot_asof"] == TARGET
    assert ok["freshness"]["seed_checked_at"]

    stale = run_preflight(root, as_of="2026-02-02", mode="daily", code_policy="off")
    assert stale["status"] == "blocked"
    assert any(c["code"] == "DATA_STALE" for c in stale["checks"])

    fixture_root = _repo(tmp_path / "fixture", data_source="fixture")
    fixture = run_preflight(fixture_root, as_of=TARGET, mode="daily", code_policy="off")
    assert fixture["status"] == "ok"
    fixture_codes = {c["name"]: c["code"] for c in fixture["checks"]}
    assert fixture_codes["seed"] == "SEED_CHECK_SKIPPED"
    assert fixture_codes["market_data"] == "DATA_SKIPPED"


def test_preflight_cli_repair_and_exit_codes(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, data_source="snapshot")
    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *a, **k: _clean_seed_summary(dry_run=k.get("dry_run", True)),
    )
    _seed_db_and_snapshot(root)
    code = main([
        "--root", str(root), "preflight", "--account", "demo",
        "--as-of", TARGET, "--code-policy", "off",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok" and payload["freshness"]["snapshot_asof"] == TARGET

    monkeypatch.setattr(
        calendar_module, "shanghai_now",
        lambda: pd.Timestamp("2026-12-25 10:30", tz="Asia/Shanghai"),
    )
    monkeypatch.setattr(
        preflight_module, "shanghai_now",
        lambda: pd.Timestamp("2026-12-25 10:30", tz="Asia/Shanghai"),
    )
    code = main([
        "--root", str(root), "preflight", "--account", "demo",
        "--as-of", "2026-12-25", "--mode", "signal", "--code-policy", "off",
    ])
    assert code == 1
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["status"] == "blocked" and blocked["blocked_code"] == "NOT_CLOSED"


def test_run_preflight_skips_demo_universe_when_real_accounts_exist(tmp_path, monkeypatch):
    root = _repo(tmp_path, data_source="fixture")
    demo_path = root / "accounts" / "demo" / "account.yaml"
    demo_raw = yaml.safe_load(demo_path.read_text(encoding="utf-8"))
    demo_raw["preset"] = "demo_preset"
    demo_path.write_text(yaml.safe_dump(demo_raw), encoding="utf-8")
    preset_raw = yaml.safe_load((root / "config" / "presets" / "test.yaml").read_text(encoding="utf-8"))
    preset_raw["preset_id"] = "demo_preset"
    preset_raw["universe"] = ["A", "B", "C"]
    (root / "config" / "presets" / "demo_preset.yaml").write_text(
        yaml.safe_dump(preset_raw), encoding="utf-8",
    )
    assets_path = root / "config" / "assets.yaml"
    assets_raw = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    assets_raw["assets"]["C"] = {"name": "C", "exchange": "SH"}
    assets_path.write_text(yaml.safe_dump(assets_raw), encoding="utf-8")
    alpha = root / "accounts" / "alpha"
    alpha.mkdir(parents=True)
    alpha_raw = dict(demo_raw)
    alpha_raw["id"] = "alpha"
    alpha_raw["preset"] = "test"
    (alpha / "account.yaml").write_text(yaml.safe_dump(alpha_raw), encoding="utf-8")

    captured: dict = {}

    def fake_seed_check(_root, _system, symbols, *_args, **_kwargs):
        captured["symbols"] = symbols
        return {
            "check": {"name": "seed", "level": "OK", "code": "SEED_OK", "message": "ok"},
            "freshness": {}, "summary": None,
        }

    monkeypatch.setattr(preflight_module, "run_seed_check", fake_seed_check)
    result = run_preflight(root, as_of=TARGET, mode="daily", code_policy="off")
    assert result["status"] in {"ok", "warnings"}
    assert captured["symbols"] == ["A", "B"]

    single = run_preflight(
        root, as_of=TARGET, mode="daily", code_policy="off", account_id="demo",
    )
    assert single["status"] in {"ok", "warnings"}
    assert "C" in captured["symbols"]
