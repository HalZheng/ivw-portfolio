"""Unified ops entry: preflight summary, auto-repair, chat/push/none delivery."""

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
from ivw import service as service_module
from ivw.cli import main
from ivw.errors import InvVolError
from ivw.service import run_ops

SIGNAL = "2026-01-30"
AFTER_EFFECTIVE = "2026-02-03"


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


def _repo(tmp_path: Path) -> Path:
    root = make_repo(tmp_path, capital=100_000, start="2025-10-01", periods=120, vary=True)
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["data_source"] = "snapshot"
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    preset_path = root / "config" / "presets" / "test.yaml"
    preset_raw = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    preset_raw["data_source"] = "snapshot"
    preset_path.write_text(yaml.safe_dump(preset_raw), encoding="utf-8")
    system_path = root / "config" / "system.yaml"
    system_raw = yaml.safe_load(system_path.read_text(encoding="utf-8"))
    system_raw["data"]["snapshot_sessions"] = 30
    system_raw["data"]["history_start"] = "2026-01-01"
    system_path.write_text(yaml.safe_dump(system_raw), encoding="utf-8")
    return root


def _seed_db(root: Path) -> None:
    seed = root / "data" / "actions" / "seed.csv"
    seed.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2025-06-02,0.01,,manual\n"
        "B,cash_dividend,2025-06-02,0.01,,manual\n",
        encoding="utf-8",
    )
    panel = pd.read_csv(root / "examples" / "fixtures" / "panel.csv", index_col="date")
    panel.index = pd.to_datetime(panel.index)
    db_path = root / "data" / "market.db"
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


def _offline_ops(monkeypatch, *, seed_summary: dict | None = None) -> None:
    monkeypatch.setattr(
        service_module, "sync_market_data",
        lambda *args, **kwargs: {"symbols": {}, "warnings": []},
    )
    monkeypatch.setattr(
        preflight_module, "merge_dividend_seed",
        lambda *args, **kwargs: seed_summary
        if seed_summary is not None
        else _clean_seed_summary(dry_run=kwargs.get("dry_run", True)),
    )


def test_ops_chat_delivery_dedupes_and_force_reemits(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch)

    result, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="off",
    )
    assert failed is False and result["status"] == "ok"
    assert result["preflight"]["status"] == "ok"
    assert result["preflight"]["freshness"]["seed_checked_at"]
    assert result["preflight"]["freshness"]["snapshot_asof"] == SIGNAL
    delivery = result["delivery"]
    assert delivery["mode"] == "chat"
    item = delivery["accounts"][0]
    assert item["status"] == "would_send"
    assert item["event_types"] == ["PLAN_DUE"]
    assert item["message"] and "买入" in item["message"]
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()
    assert (root / "accounts" / "demo" / "plans" / SIGNAL / "plan.json").exists()

    second, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="off",
    )
    assert failed is False
    assert second["delivery"]["accounts"][0]["status"] == "no_action"
    assert second["delivery"]["accounts"][0]["events"] == []

    forced, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="off", force=True,
    )
    assert failed is False
    assert forced["delivery"]["accounts"][0]["status"] == "would_send"


def test_ops_chat_surfaces_overdue_unconfirmed_plan_event(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch)
    run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="off",
    )
    result, failed = run_ops(
        root, as_of=AFTER_EFFECTIVE, account="demo", allow_missing=True,
        deliver="chat", code_policy="off",
    )
    assert failed is False
    item = result["delivery"]["accounts"][0]
    assert item["status"] == "action_required"
    assert "HOLDINGS_STALE" in item["event_types"]
    assert "调仓结果" in item["message"]


def test_ops_preflight_blocks_on_seed_conflict_and_skips_notify(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch, seed_summary=_clean_seed_summary(
        conflicts=1,
        conflict_details=[{"symbol": "A", "ex_date": "2026-01-07"}],
    ))
    result, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="off",
    )
    assert failed is True
    assert result["status"] == "blocked" and result["blocked_code"] == "SEED_CONFLICT"
    assert "delivery" not in result and "notify" not in result
    assert not (root / "accounts" / "demo" / "plans" / SIGNAL / "plan.json").exists()


def test_ops_records_seed_auto_merge_and_deliver_none(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch, seed_summary=_clean_seed_summary(added=2, rows=4, written=True))
    result, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="none", code_policy="off",
    )
    assert failed is False
    assert "seed_merged" in result["preflight"]["actions"]
    assert result["preflight"]["freshness"]["seed_added"] == 2
    assert "notify" not in result and "delivery" not in result

    code = main([
        "--root", str(root), "ops", "--account", "demo", "--as-of", SIGNAL,
        "--allow-missing", "--deliver", "none", "--code-policy", "off",
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["preflight"]["status"] in {"ok", "warnings"}


def test_ops_skips_demo_when_real_accounts_exist_for_all_delivery_modes(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch)
    alpha = root / "accounts" / "alpha"
    alpha.mkdir(parents=True)
    (alpha / "account.yaml").write_text(yaml.safe_dump({
        "id": "alpha", "label": "甲账户", "role": "primary",
        "preset": "test", "data_source": "snapshot",
    }), encoding="utf-8")
    holdings = (root / "accounts" / "demo" / "holdings.json").read_text(encoding="utf-8")
    (alpha / "holdings.json").write_text(holdings, encoding="utf-8")

    chat, failed = run_ops(
        root, as_of=SIGNAL, allow_missing=True, deliver="chat", code_policy="off",
    )
    assert failed is False
    assert chat["accounts"] == ["alpha"]
    assert [item["account_id"] for item in chat["delivery"]["accounts"]] == ["alpha"]

    push, failed = run_ops(
        root, as_of=SIGNAL, allow_missing=True, deliver="push", code_policy="off",
    )
    assert failed is False
    assert push["accounts"] == ["alpha"]
    assert [item["account_id"] for item in push["notify"]["accounts"]] == ["alpha"]

    explicit, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="off",
    )
    assert failed is False
    assert explicit["accounts"] == ["demo"]


def test_ops_blocks_when_auto_update_requires_restart(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch)
    monkeypatch.setattr(
        preflight_module, "check_git_code",
        lambda *args, **kwargs: {
            "check": {
                "name": "code", "level": "ERROR", "code": "CODE_UPDATED_RESTART_REQUIRED",
                "message": "updated aaa111..bbb222; rerun in a new process",
            },
            "freshness": {"git_head": "bbb222", "restart_required": True},
            "updated": True,
        },
    )
    result, failed = run_ops(
        root, as_of=SIGNAL, account="demo", allow_missing=True,
        deliver="chat", code_policy="auto",
    )
    assert failed is True
    assert result["status"] == "blocked"
    assert result["blocked_code"] == "CODE_UPDATED_RESTART_REQUIRED"
    assert "delivery" not in result and "data" not in result
    assert not (root / "accounts" / "demo" / "plans" / SIGNAL / "plan.json").exists()


def test_ops_rejects_intraday_run_for_real_sources(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _seed_db(root)
    _offline_ops(monkeypatch)
    monkeypatch.setattr(
        calendar_module, "shanghai_now",
        lambda: pd.Timestamp("2026-12-25 10:30", tz="Asia/Shanghai"),
    )
    with pytest.raises(InvVolError) as excinfo:
        run_ops(
            root, as_of="2026-12-25", account="demo", allow_missing=True,
            deliver="none", code_policy="off",
        )
    assert excinfo.value.code == "NOT_CLOSED"
