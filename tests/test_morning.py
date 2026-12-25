"""Execution-day 09:00 checklist push (all HTTP mocked)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Self

import pandas as pd
import yaml
from helpers_repo import make_repo

from ivw import notify as notify_module
from ivw.cli import main
from ivw.holdings import make_holdings, save_holdings
from ivw.run_due import run_due

SIGNAL = "2026-01-30"
EFFECTIVE = "2026-02-02"
ACTIONS = ["symbol", "ex_date", "record_date", "pay_date", "type", "cash_per_share", "ratio", "source"]


class _Response:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


class _FakeChannel:
    def __init__(self, responses: list[dict | Exception]) -> None:
        self.requests: list = []
        self.responses = responses

    def __call__(self, request, timeout):
        self.requests.append(request)
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(response, Exception):
            raise response
        return _Response(response)


def _write_snapshot(root: Path, as_of: str = "2026-02-10") -> None:
    panel = pd.read_csv(root / "examples/fixtures/panel.csv", index_col="date").loc[:as_of]
    rows = [
        {"date": day, "symbol": symbol, "open": float(value), "close": float(value)}
        for day, row in panel.iterrows()
        for symbol, value in row.items()
    ]
    directory = root / "data" / "snapshot" / "latest"
    directory.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(directory / "bars.csv", index=False)
    pd.DataFrame(columns=ACTIONS).to_csv(directory / "actions.csv", index=False)
    hashes = {
        name: hashlib.sha256((directory / f"{name}.csv").read_bytes()).hexdigest()
        for name in ("bars", "actions")
    }
    meta = {
        "schema_version": "2.0", "snapshot_id": "test-snap", "asof": as_of,
        "symbols": list(panel.columns), "sha256": hashes,
    }
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _repo(tmp_path: Path, *, channel: str | None = "serverchan") -> Path:
    root = make_repo(tmp_path, capital=1_000_000, start="2025-12-01", periods=60, vary=True)
    _write_snapshot(root)
    assets_path = root / "config" / "assets.yaml"
    assets = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    assets["assets"]["A"]["name"] = "测试黄金ETF"
    assets["assets"]["B"]["name"] = "测试纳指ETF"
    assets_path.write_text(yaml.safe_dump(assets, allow_unicode=True), encoding="utf-8")
    for path in (root / "config" / "presets" / "test.yaml", root / "accounts" / "demo" / "account.yaml"):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        raw["data_source"] = "snapshot"
        if path.name == "account.yaml" and channel:
            raw["notify"] = {"channel": "serverchan", "key_env": "IVW_MORNING_KEY"}
        path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return root


def _plan(root: Path) -> dict:
    return json.loads((root / "accounts" / "demo" / "plans" / SIGNAL / "plan.json").read_text(encoding="utf-8"))


def _run(root: Path, capsys, *args: str) -> tuple[int, dict]:
    code = main(["--root", str(root), "morning", *args])
    out = capsys.readouterr().out
    try:
        return code, json.loads(out)
    except json.JSONDecodeError:
        return code, {"raw": out}


def test_morning_sends_one_execution_checklist_separate_from_plan_notice(
    tmp_path, monkeypatch, capsys
):
    root = _repo(tmp_path)
    monkeypatch.setenv("IVW_MORNING_KEY", "SCTsecret-morning-key")
    fake = _FakeChannel([{"code": 0, "message": ""}, {"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)
    run_due(root, ["demo"], SIGNAL)
    plan = _plan(root)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "sent"
    assert item["event_type"] == "MORNING_DUE"
    assert item["delivery_key"] == f"MORNING_DUE:{EFFECTIVE}:{plan['plan_hash']}"
    assert "演示账户" in item["title"] and "今日执行清单" in item["title"]
    assert EFFECTIVE in item["message"] and plan["plan_hash"] in item["message"]
    assert "现金" in item["message"] and "限价" in item["message"] and "预计费用" in item["message"]
    assert "（A）" in item["message"] and "（B）" in item["message"]
    assert "SCTsecret-morning-key" not in json.dumps(output, ensure_ascii=False)

    # Signal-day PLAN_DUE remains a distinct message.
    code = main(["--root", str(root), "notify", "--account", "demo", "--as-of", SIGNAL])
    capsys.readouterr()
    assert code == 0
    assert len(fake.requests) == 2
    state = json.loads((root / "accounts" / "demo" / "state" / "notify.json").read_text(encoding="utf-8"))
    assert state["deliveries"][item["delivery_key"]]["status"] == "sent"
    assert any(key.startswith("PLAN_DUE:") for key in state["deliveries"])

    code, second = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 0
    assert second["accounts"][0]["status"] == "already_sent"
    assert len(fake.requests) == 2


def test_morning_dry_run_and_blocked_safety_gates(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    fake = _FakeChannel([AssertionError("network must not be called")])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)
    run_due(root, ["demo"], SIGNAL)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE, "--dry-run")
    assert code == 0
    assert output["accounts"][0]["status"] == "would_send"
    assert "今日执行清单" in output["accounts"][0]["message"]
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()

    # Before/after execution date: nothing due.
    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 0 and output["accounts"][0]["status"] == "not_due"
    code, output = _run(root, capsys, "--account", "demo", "--as-of", "2026-01-29")
    assert code == 0 and output["accounts"][0]["status"] == "not_due"

    # Confirmed plan is not pushed.
    plan = _plan(root)
    save_holdings(
        root / "accounts" / "demo" / "holdings.json",
        make_holdings(
            "2026-02-02", 900000.0, {},
            confirmation={"plan_hash": plan["plan_hash"], "status": "executed", "date": "2026-02-02"},
        ),
    )
    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 0 and output["accounts"][0]["status"] == "already_confirmed"
    assert len(fake.requests) == 0


def test_morning_blocks_synthetic_and_stale_plans(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel=None)
    monkeypatch.setattr(notify_module.urllib.request, "urlopen",
                        _FakeChannel([AssertionError("network must not be called")]))
    # Fixture plan -> SYNTHETIC_DATA.
    (root / "config" / "presets" / "test.yaml").write_text(
        yaml.safe_dump({**yaml.safe_load((root / "config" / "presets" / "test.yaml").read_text(encoding="utf-8")),
                        "data_source": "fixture"}),
        encoding="utf-8",
    )
    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["data_source"] = "fixture"
    raw["notify"] = {"channel": "serverchan", "key_env": "IVW_MORNING_KEY"}
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    run_due(root, ["demo"], SIGNAL, source="fixture")
    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 0  # SYNTHETIC_DATA is an intentional guard, not a failure
    assert output["accounts"][0]["status"] == "blocked"
    assert output["accounts"][0]["error_code"] == "SYNTHETIC_DATA"

    # Real snapshot plan, then holdings change -> PLAN_STALE blocked.
    root2 = _repo(tmp_path / "stale")
    monkeypatch.setenv("IVW_MORNING_KEY", "SCTsecret-morning-key")
    monkeypatch.setattr(notify_module.urllib.request, "urlopen",
                        _FakeChannel([{"code": 0, "message": ""}]))
    run_due(root2, ["demo"], SIGNAL)
    save_holdings(root2 / "accounts" / "demo" / "holdings.json",
                  make_holdings("2026-02-01", 123456.0, {}))
    code, output = _run(root2, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 1
    assert output["accounts"][0]["status"] == "blocked"
    assert output["accounts"][0]["error_code"] == "PLAN_STALE"


def test_morning_skips_unconfigured_accounts(tmp_path, capsys):
    root = _repo(tmp_path, channel=None)
    run_due(root, ["demo"], SIGNAL)
    code, output = _run(root, capsys, "--all", "--as-of", EFFECTIVE)
    assert code == 0
    assert output["accounts"][0]["status"] == "unconfigured"
    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 1
    assert output["accounts"][0]["status"] == "unconfigured"


def test_morning_does_not_duplicate_exchange_orders_as_guidance(tmp_path, capsys):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    plan = _plan(root)
    assert plan["mode"] == "lots"
    assert plan["guidance"]["rows"]
    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE, "--dry-run")
    assert code == 0
    message = output["accounts"][0]["message"]
    assert "场外/金额指引" not in message
    assert message.count("预计费用") == len(plan["orders"])
    assert message.count("（A）") == 1 and message.count("（B）") == 1


def test_morning_reports_no_plan_and_mixed_guidance(tmp_path, capsys):
    empty = _repo(tmp_path / "empty")
    code, output = _run(empty, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 0 and output["accounts"][0]["status"] == "no_plan"

    root = _repo(tmp_path / "mixed")
    run_due(root, ["demo"], SIGNAL)
    path = root / "accounts" / "demo" / "plans" / SIGNAL / "plan.json"
    plan = _plan(root)
    plan["mode"] = "mixed"
    plan["guidance"]["rows"] = [
        {"asset": "A", "product": "000216", "adjustment": 1500.0, "row_type": "otc", "order_sequence": None},
        *plan["guidance"]["rows"],
    ]
    path.write_text(json.dumps(plan), encoding="utf-8")
    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE, "--dry-run")
    assert code == 0
    message = output["accounts"][0]["message"]
    assert message.count("场外/金额指引") == 1
    assert "测试黄金ETF（A）" in message and "000216" in message


def test_morning_reports_no_action_when_plan_has_no_orders(tmp_path, capsys):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    path = root / "accounts" / "demo" / "plans" / SIGNAL / "plan.json"
    plan = _plan(root)
    plan["orders"] = []
    plan["guidance"] = {**plan["guidance"], "rows": []}
    path.write_text(json.dumps(plan), encoding="utf-8")
    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 0
    assert output["accounts"][0]["status"] == "no_action"


def test_morning_dry_run_without_notify_config_renders_for_agent(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel=None)
    fake = _FakeChannel([AssertionError("network must not be called")])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)
    run_due(root, ["demo"], SIGNAL)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE, "--dry-run")
    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "would_send" and item["channel"] is None
    assert "今日执行清单" in item["title"] and "限价" in item["message"]
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()

    code, output = _run(root, capsys, "--account", "demo", "--as-of", EFFECTIVE)
    assert code == 1 and output["accounts"][0]["status"] == "unconfigured"
    assert fake.requests == []
