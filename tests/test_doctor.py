"""Doctor health checks: notify env, universe dividends and overdue plans."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw.cli import main
from ivw.holdings import make_holdings, save_holdings


def _repo(tmp_path: Path, *, notify: dict | None = None) -> Path:
    root = make_repo(tmp_path, start="2026-01-05", periods=5)
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    if notify:
        raw["notify"] = notify
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return root


def _write_snapshot(root: Path, symbols: list[str], action_rows: list[dict] | None = None) -> None:
    directory = root / "data" / "snapshot" / "latest"
    directory.mkdir(parents=True, exist_ok=True)
    dates = pd.bdate_range("2026-01-05", periods=3)
    bars = pd.DataFrame([
        {"date": day.strftime("%Y-%m-%d"), "symbol": symbol, "open": 10.0, "close": 10.0}
        for day in dates for symbol in symbols
    ])
    actions = pd.DataFrame(
        action_rows or [],
        columns=["symbol", "type", "ex_date", "record_date", "pay_date", "cash_per_share", "ratio", "source"],
    )
    bars.to_csv(directory / "bars.csv", index=False)
    actions.to_csv(directory / "actions.csv", index=False)
    hashes = {
        name: hashlib.sha256((directory / f"{name}.csv").read_bytes()).hexdigest()
        for name in ("bars", "actions")
    }
    meta = {"schema_version": "2.0", "snapshot_id": "test", "asof": "2026-01-07",
            "symbols": symbols, "sha256": hashes}
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _run(root: Path, capsys, *args: str) -> tuple[int, str]:
    code = main(["--root", str(root), "doctor", "--account", "demo", *args])
    return code, capsys.readouterr().out


def test_doctor_checks_notify_env_from_env_and_dotenv(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("IVW_DOCTOR_KEY", raising=False)
    root = _repo(tmp_path, notify={"channel": "serverchan", "key_env": "IVW_DOCTOR_KEY"})

    code, out = _run(root, capsys, "--source", "fixture")
    assert code == 1
    assert "ERROR notify env: serverchan missing environment variable(s): IVW_DOCTOR_KEY" in out

    (root / ".env.local").write_text("IVW_DOCTOR_KEY=SCTsuper-secret-value\n", encoding="utf-8")
    code, out = _run(root, capsys, "--source", "fixture")
    assert code == 0
    assert "OK notify env: serverchan ready (IVW_DOCTOR_KEY)" in out
    assert "SCTsuper-secret-value" not in out


def test_doctor_notify_env_supports_feishu_and_skips_unconfigured(tmp_path, capsys, monkeypatch):
    for name in ("IVW_DOC_HOOK", "IVW_DOC_SECRET", "IVW_DOC_APP", "IVW_DOC_APP_SECRET", "IVW_DOC_RECEIVE"):
        monkeypatch.delenv(name, raising=False)
    root = _repo(tmp_path)
    code, out = _run(root, capsys, "--source", "fixture")
    assert code == 0
    assert "OK notify env: skipped (notify is not configured)" in out

    yaml_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    raw["notify"] = {"channel": "feishu", "webhook_env": "IVW_DOC_HOOK", "secret_env": "IVW_DOC_SECRET"}
    yaml_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    code, out = _run(root, capsys, "--source", "fixture")
    assert code == 1
    assert "missing environment variable(s): IVW_DOC_HOOK, IVW_DOC_SECRET" in out

    monkeypatch.setenv("IVW_DOC_HOOK", "https://example.invalid/hook")
    monkeypatch.setenv("IVW_DOC_SECRET", "signing-secret")
    code, out = _run(root, capsys, "--source", "fixture")
    assert code == 0
    assert "OK notify env: feishu ready (IVW_DOC_HOOK, IVW_DOC_SECRET)" in out
    assert "signing-secret" not in out


def test_doctor_warns_when_dividend_etfs_have_no_actions(tmp_path, capsys):
    root = _repo(tmp_path)
    assets_path = root / "config" / "assets.yaml"
    assets = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    assets["assets"]["A"]["name"] = "红利低波ETF"
    assets["assets"]["B"]["name"] = "10年地方债ETF"
    assets_path.write_text(yaml.safe_dump(assets, allow_unicode=True), encoding="utf-8")
    _write_snapshot(root, ["A", "B"])

    code, out = _run(root, capsys, "--source", "snapshot")
    assert code == 0
    assert "WARN ACTIONS_DIVIDEND_MISSING" in out
    assert "A, B" in out
    assert "ivw data actions dividends" in out

    seed = root / "data" / "actions" / "seed.csv"
    seed.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-06,0.025,,manual\n"
        "B,cash_dividend,2026-01-07,0.030,,manual\n",
        encoding="utf-8",
    )
    code, out = _run(root, capsys, "--source", "snapshot")
    assert code == 0
    assert "ACTIONS_DIVIDEND_MISSING" not in out
    assert "OK universe actions" in out


def test_doctor_warns_overdue_unconfirmed_plan_and_respects_confirmation(tmp_path, capsys):
    root = _repo(tmp_path)
    plan_dir = root / "accounts" / "demo" / "plans" / "2026-01-30"
    plan_dir.mkdir(parents=True)
    plan = {
        "account_id": "demo", "signal_date": "2026-01-30", "effective_date": "2026-02-02",
        "plan_hash": "deadbeef1234", "orders": [],
    }
    (plan_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    code, out = _run(root, capsys, "--source", "fixture", "--as-of", "2026-02-03")
    assert code == 0
    assert "WARN PLAN_UNCONFIRMED" in out
    assert "2026-01-30" in out and "deadbeef1234" in out
    assert "ivw fill --account demo" in out

    # Not yet due on the execution date itself.
    code, out = _run(root, capsys, "--source", "fixture", "--as-of", "2026-02-02")
    assert code == 0
    assert "PLAN_UNCONFIRMED" not in out

    confirmed = make_holdings(
        "2026-02-02", 100000.0, {},
        confirmation={"plan_hash": "deadbeef1234", "status": "executed", "date": "2026-02-02"},
    )
    save_holdings(root / "accounts" / "demo" / "holdings.json", confirmed)
    code, out = _run(root, capsys, "--source", "fixture", "--as-of", "2026-02-03")
    assert code == 0
    assert "PLAN_UNCONFIRMED" not in out


@pytest.mark.parametrize("status", ["executed", "partial", "skipped"])
def test_doctor_treats_all_confirmation_statuses_as_confirmed(tmp_path, capsys, status):
    root = _repo(tmp_path)
    plan_dir = root / "accounts" / "demo" / "plans" / "2026-01-30"
    plan_dir.mkdir(parents=True)
    (plan_dir / "plan.json").write_text(json.dumps({
        "account_id": "demo", "signal_date": "2026-01-30", "effective_date": "2026-02-02",
        "plan_hash": "abc123", "orders": [],
    }), encoding="utf-8")
    save_holdings(
        root / "accounts" / "demo" / "holdings.json",
        make_holdings(
            "2026-02-02", 100000.0, {},
            confirmation={"plan_hash": "abc123", "status": status, "date": "2026-02-02"},
        ),
    )
    code, out = _run(root, capsys, "--source", "fixture", "--as-of", "2026-02-03")
    assert code == 0
    assert "PLAN_UNCONFIRMED" not in out
