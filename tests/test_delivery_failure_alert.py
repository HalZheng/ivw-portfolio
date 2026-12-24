"""Non-recursive, deduped alerts for primary notification delivery failures."""

from __future__ import annotations

import hashlib
import json
import urllib.error
from pathlib import Path
from typing import Self

import pandas as pd
import yaml
from helpers_repo import make_repo

from ivw import notify as notify_module
from ivw.cli import main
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


class _Router:
    """Route mocked HTTP requests by URL prefix."""

    def __init__(self, routes: dict[str, list[dict | Exception]]) -> None:
        self.routes = routes
        self.requests: list[str] = []
        self.calls: list = []

    def __call__(self, request, timeout):
        url = request.full_url
        self.requests.append(url)
        self.calls.append(request)
        prefix = next((key for key in self.routes if key in url), None)
        if prefix is None:
            raise AssertionError(f"unexpected request: {url}")
        responses = self.routes[prefix]
        response = responses.pop(0) if len(responses) > 1 else responses[0]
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


def _repo(tmp_path: Path, failure_alert: dict | None = None) -> Path:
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
        if path.name == "account.yaml":
            notify = {
                "channel": "serverchan",
                "key_env": "IVW_FAIL_MAIN_KEY",
                "failure_alert": failure_alert,
            }
            if failure_alert is None:
                notify.pop("failure_alert")
            raw["notify"] = notify
        path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return root


def _notify(root: Path, capsys, *args: str) -> tuple[int, dict]:
    code = main(["--root", str(root), "notify", *args])
    out = capsys.readouterr().out
    try:
        return code, json.loads(out)
    except json.JSONDecodeError:
        return code, {"raw": out}


FEISHU_ALERT = {"channel": "feishu", "webhook_env": "IVW_FAIL_ALERT_HOOK"}


def test_failure_alert_config_is_validated_and_doctor_checks_its_env(tmp_path, capsys, monkeypatch):
    for name in ("IVW_FAIL_MAIN_KEY", "IVW_FAIL_ALERT_HOOK"):
        monkeypatch.delenv(name, raising=False)
    root = _repo(tmp_path, FEISHU_ALERT)
    code, out = _notify(root, capsys, "--test", "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    assert out["accounts"][0]["error_code"] == "NOTIFY_SECRET_MISSING"

    code = main(["--root", str(root), "doctor", "--account", "demo", "--source", "fixture"])
    assert code == 1
    text = capsys.readouterr().out
    assert "serverchan+failure_alert:feishu" in text
    assert "IVW_FAIL_MAIN_KEY, IVW_FAIL_ALERT_HOOK" in text
    assert "SCT" not in text

    account_path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    raw["notify"]["failure_alert"] = {"channel": "nope", "key_env": "IVW_X"}
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert main(["--root", str(root), "doctor", "--account", "demo"]) == 1
    assert "CONFIG_INVALID" in capsys.readouterr().err

    raw["notify"]["failure_alert"] = {
        "channel": "serverchan", "key_env": "IVW_X",
        "failure_alert": {"channel": "serverchan", "key_env": "IVW_Y"},
    }
    account_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert main(["--root", str(root), "doctor", "--account", "demo"]) == 1
    assert "CONFIG_INVALID" in capsys.readouterr().err


def test_main_failure_sends_one_deduped_failure_alert(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, FEISHU_ALERT)
    monkeypatch.setenv("IVW_FAIL_MAIN_KEY", "SCTmain-secret-key")
    monkeypatch.setenv("IVW_FAIL_ALERT_HOOK", "https://hooks.invalid/alert")
    router = _Router({
        "sctapi.ftqq.com": [{"code": 40001, "message": "bad key"}],
        "hooks.invalid": [{"code": 0, "msg": "success"}],
    })
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", router)
    monkeypatch.setattr(notify_module.time, "sleep", lambda _: None)
    run_due(root, ["demo"], SIGNAL)

    code, first = _notify(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    item = first["accounts"][0]
    assert item["status"] == "failed"
    assert item["failure_alert"]["status"] == "sent"
    assert item["failure_alert"]["event_key"].startswith("FAILURE_ALERT:PLAN_DUE:")
    assert len(router.requests) == 2
    assert "SCTmain-secret-key" not in json.dumps(first, ensure_ascii=False)
    assert "推送失败告警" in router.calls[1].data.decode("utf-8")

    state = json.loads((root / "accounts" / "demo" / "state" / "notify.json").read_text(encoding="utf-8"))
    assert state["deliveries"][item["delivery_key"]]["status"] == "failed"
    assert state["deliveries"][item["failure_alert"]["event_key"]]["status"] == "sent"

    code, second = _notify(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    assert second["accounts"][0]["failure_alert"]["status"] == "already_sent"
    assert len(router.requests) == 3  # main retried once, alert not repeated


def test_failure_alert_itself_failing_never_recurses(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, FEISHU_ALERT)
    monkeypatch.setenv("IVW_FAIL_MAIN_KEY", "SCTmain-secret-key")
    monkeypatch.setenv("IVW_FAIL_ALERT_HOOK", "https://hooks.invalid/alert")
    router = _Router({
        "sctapi.ftqq.com": [urllib.error.URLError("proxy rejected SCTmain-secret-key")],
        "hooks.invalid": [{"code": 19024, "msg": "alert channel rejected"}],
    })
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", router)
    monkeypatch.setattr(notify_module.time, "sleep", lambda _: None)
    run_due(root, ["demo"], SIGNAL)

    code, output = _notify(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "failed"
    assert item["failure_alert"]["status"] == "failed"
    assert item["failure_alert"]["recursion_guarded"] is True
    # Main channel retries 3 times; failing alert tries card + text fallback.
    # Neither produces a further alert about the alert itself.
    assert sum("sctapi.ftqq.com" in url for url in router.requests) == 3
    assert sum("hooks.invalid" in url for url in router.requests) == 2
    text = json.dumps(output, ensure_ascii=False)
    assert "SCTmain-secret-key" not in text
    assert "***" in item["error"]

    code, second = _notify(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    assert second["accounts"][0]["failure_alert"]["recursion_guarded"] is True
    assert sum("hooks.invalid" in url for url in router.requests) == 4


def test_dry_run_does_not_send_failure_alert(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, FEISHU_ALERT)
    monkeypatch.setenv("IVW_FAIL_MAIN_KEY", "SCTmain-secret-key")
    monkeypatch.setenv("IVW_FAIL_ALERT_HOOK", "https://hooks.invalid/alert")
    router = _Router({
        "sctapi.ftqq.com": [AssertionError("dry run must not call main channel")],
        "hooks.invalid": [AssertionError("dry run must not call alert channel")],
    })
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", router)
    run_due(root, ["demo"], SIGNAL)

    code, output = _notify(root, capsys, "--account", "demo", "--as-of", SIGNAL, "--dry-run")
    assert code == 0
    assert output["accounts"][0]["status"] == "would_send"
    assert "failure_alert" not in output["accounts"][0]


def test_morning_delivery_failure_uses_separate_alert_key(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, FEISHU_ALERT)
    monkeypatch.setenv("IVW_FAIL_MAIN_KEY", "SCTmain-secret-key")
    monkeypatch.setenv("IVW_FAIL_ALERT_HOOK", "https://hooks.invalid/alert")
    router = _Router({
        "sctapi.ftqq.com": [{"code": 40001, "message": "bad key"}],
        "hooks.invalid": [{"code": 0, "msg": "success"}],
    })
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", router)
    monkeypatch.setattr(notify_module.time, "sleep", lambda _: None)
    run_due(root, ["demo"], SIGNAL)

    code = main(["--root", str(root), "morning", "--account", "demo", "--as-of", EFFECTIVE])
    output = json.loads(capsys.readouterr().out)
    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "failed"
    assert item["failure_alert"]["status"] == "sent"
    assert "MORNING_DUE" in item["failure_alert"]["event_key"]
    assert len(router.requests) == 2


def test_blocked_notification_path_still_uses_existing_alert(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, FEISHU_ALERT)
    (root / "data" / "snapshot" / "latest" / "bars.csv").unlink()
    monkeypatch.setenv("IVW_FAIL_MAIN_KEY", "SCTmain-secret-key")
    monkeypatch.setenv("IVW_FAIL_ALERT_HOOK", "https://hooks.invalid/alert")
    router = _Router({
        "sctapi.ftqq.com": [{"code": 0, "message": ""}],
        "hooks.invalid": [{"code": 0, "msg": "success"}],
    })
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", router)
    code, output = _notify(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "blocked"
    assert item["alert"]["status"] == "sent"
    assert "failure_alert" not in item
    assert len(router.requests) == 1
