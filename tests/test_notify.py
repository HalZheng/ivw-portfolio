"""Push notification config, safety gates, channel receipts and retries."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Self

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw import notify as notify_module
from ivw.cli import main
from ivw.config import load_account
from ivw.errors import InvVolError
from ivw.holdings import holdings_path, replace_holdings
from ivw.notify import (
    notify_account,
    plan_adjustments,
    render_plan_card,
    render_plan_message,
    resolve_serverchan_url,
)
from ivw.run_due import run_due
from ivw.service import build_account_plan

SIGNAL = "2026-01-30"
EFFECTIVE = "2026-02-02"
ACTIONS = ["symbol", "ex_date", "record_date", "pay_date", "type", "cash_per_share", "ratio", "source"]


class _Response:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self.payload = payload
        self.status = status

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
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
        "schema_version": "2.0",
        "snapshot_id": "test-snap",
        "asof": as_of,
        "symbols": list(panel.columns),
        "sha256": hashes,
    }
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _repo(
    tmp_path: Path,
    *,
    channel: str | None = "serverchan",
    data_source: str = "snapshot",
    secret: bool = False,
) -> Path:
    root = make_repo(tmp_path, capital=1_000_000, start="2025-12-01", periods=60, vary=True)
    if data_source == "snapshot":
        _write_snapshot(root)
    preset_path = root / "config" / "presets" / "test.yaml"
    preset = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    preset["data_source"] = data_source
    preset_path.write_text(yaml.safe_dump(preset), encoding="utf-8")
    account_path = root / "accounts" / "demo" / "account.yaml"
    account = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    account["data_source"] = data_source
    if channel == "serverchan":
        account["notify"] = {"channel": "serverchan", "key_env": "IVW_TEST_SERVERCHAN_KEY"}
    elif channel == "feishu":
        notify = {"channel": "feishu", "webhook_env": "IVW_TEST_FEISHU_WEBHOOK"}
        if secret:
            notify["secret_env"] = "IVW_TEST_FEISHU_SECRET"
        account["notify"] = notify
    account_path.write_text(yaml.safe_dump(account), encoding="utf-8")
    return root


def _run(root: Path, capsys, *args: str) -> tuple[int, dict]:
    code = main(["--root", str(root), "notify", *args])
    return code, json.loads(capsys.readouterr().out)


def _set_account(root: Path, **updates) -> None:
    path = root / "accounts" / "demo" / "account.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw.update(updates)
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")


def test_notify_config_is_account_scoped_and_keeps_plan_identity(tmp_path):
    root = _repo(tmp_path, channel=None)
    run_due(root, ["demo"], SIGNAL)
    before_account, _, _ = load_account(root, "demo")
    plan_dir = root / "accounts" / "demo" / "plans" / SIGNAL
    before_plan = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))

    _set_account(root, notify={"channel": "serverchan", "key_env": "IVW_TEST_SERVERCHAN_KEY"})
    after_account, _, _ = load_account(root, "demo")

    assert after_account.notify.channel == "serverchan"
    assert after_account.notify.key_env == "IVW_TEST_SERVERCHAN_KEY"
    assert after_account.config_hash == before_account.config_hash
    assert after_account.execution_hash == before_account.execution_hash
    assert after_account.spec.strategy_hash == before_account.spec.strategy_hash
    bundle = build_account_plan(root, "demo", SIGNAL)
    assert bundle.plan["plan_hash"] == before_plan["plan_hash"]


@pytest.mark.parametrize(
    "notify, expected",
    [
        ({"channel": "sms", "key_env": "IVW_KEY"}, "CONFIG_INVALID"),
        ({"channel": "serverchan"}, "CONFIG_INVALID"),
        ({"channel": "serverchan", "key_env": "IVW-KEY"}, "CONFIG_INVALID"),
        ({"channel": "serverchan", "key_env": "IVW_KEY", "extra": 1}, "CONFIG_INVALID"),
        ({"channel": "feishu"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "webhook_env": "IVW_HOOK", "secret_env": "bad-name"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "webhook_env": "IVW_HOOK", "key_env": "IVW_KEY"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "webhook_env": "IVW_HOOK", "app_id_env": "IVW_ID"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "webhook_env": "IVW_HOOK", "receive_id_type": "chat_id"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "app_id_env": "IVW_ID"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "app_id_env": "IVW_ID", "app_secret_env": "IVW_SECRET",
          "receive_id_env": "IVW_RID", "receive_id_type": "bad"}, "CONFIG_INVALID"),
        ({"channel": "feishu", "app_id_env": "IVW_ID", "app_secret_env": "IVW_SECRET",
          "receive_id_env": "IVW_RID", "secret_env": "IVW_SIGN"}, "CONFIG_INVALID"),
        ("serverchan", "CONFIG_INVALID"),
    ],
)
def test_notify_config_validation(tmp_path, notify, expected):
    root = _repo(tmp_path, channel=None)
    _set_account(root, notify=notify)
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == expected


def test_notify_is_rejected_in_shared_presets(tmp_path):
    root = _repo(tmp_path, channel=None)
    preset_path = root / "config" / "presets" / "test.yaml"
    preset = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    preset["notify"] = {"channel": "serverchan", "key_env": "IVW_TEST_SERVERCHAN_KEY"}
    preset_path.write_text(yaml.safe_dump(preset), encoding="utf-8")
    with pytest.raises(InvVolError, match="notify belongs to accounts"):
        load_account(root, "demo")


@pytest.mark.parametrize(
    ("key", "url"),
    [
        ("SCT123Tabc", "https://sctapi.ftqq.com/SCT123Tabc.send"),
        ("sctp1234tabc", "https://1234.push.ft07.com/send/sctp1234tabc.send"),
        ("scx-42-AbC", "https://42.max.ft07.com/scx-42-AbC.send"),
    ],
)
def test_serverchan_key_prefixes_resolve_to_platform_endpoints(key, url):
    assert resolve_serverchan_url(key) == url


def test_malformed_serverchan_keys_are_rejected():
    for key in ("sctp-bad", "scx-bad", "scx-0-token"):
        with pytest.raises(InvVolError) as error:
            resolve_serverchan_url(key)
        assert error.value.code == "NOTIFY_CONFIG_INVALID"


def test_plan_message_renders_private_differences_and_warns():
    account = type("Account", (), {"label": "我的账户"})()
    assets = {
        "A": type("Asset", (), {"name": "黄金ETF"})(),
        "B": type("Asset", (), {"name": "红利低波ETF"})(),
    }
    plan = {
        "mode": "lots",
        "signal_date": "2026-11-30",
        "effective_date": "2026-12-01",
        "targets": {"A": 0.15, "B": 0.25, "C": 0.50, "CASH": 0.10},
        "orders": [
            {"symbol": "A", "side": "SELL", "shares": 1000, "amount": 2040.0},
            {"symbol": "B", "side": "BUY", "shares": 2900, "amount": 1499.0},
        ],
        "warnings": ["SYNTHETIC_DATA: ignored", "MAX_ORDER_REVIEW: 请复核大额订单"],
    }

    title, body = render_plan_message(account, plan, assets)

    assert title == "我的账户 · 12 月 1 日调仓提醒"
    assert body.splitlines()[0] == "11 月 30 日收盘更新 · 下一交易日 12 月 1 日"
    assert "- 黄金ETF（A）：卖出 1,000 份，约 2,000 元" in body
    assert "- 红利低波ETF（B）：买入 2,900 份，约 1,500 元" in body
    assert "其余不动。" in body
    assert "注意：MAX_ORDER_REVIEW: 请复核大额订单" in body
    assert "SYNTHETIC_DATA" not in body
    assert "等资金可用再买" in body


def test_amount_plan_message_uses_amounts_and_products():
    account = type("Account", (), {"label": "场外账户"})()
    assets = {"A": type("Asset", (), {"name": "黄金ETF"})()}
    plan = {
        "mode": "amount",
        "signal_date": "2026-11-30",
        "effective_date": "2026-12-01",
        "targets": {"A": 0.15, "CASH": 0.85},
        "orders": [],
        "guidance": {"rows": [
            {"asset": "A", "adjustment": -250.4, "product": "000216", "reference_shares": 100},
            {"asset": "A", "adjustment": 0.0, "product": None},
        ]},
        "warnings": [],
    }

    title, body = render_plan_message(account, plan, assets)

    assert title == "场外账户 · 12 月 1 日调仓提醒"
    assert "- 黄金ETF（A）：减约 250.40 元（产品 000216）" in body
    assert "买入" not in body and "卖出" not in body
    assert plan_adjustments(plan) == [{
        "symbol": "A", "side": "SELL", "shares": None, "amount": 250.4, "product": "000216",
    }]


def test_signal_day_plan_is_sent_once_and_receipt_is_recorded(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="serverchan")
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 0, "message": "", "data": {"errno": 0}}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "sent"
    assert item["channel"] == "serverchan"
    assert item["event_type"] == "PLAN_DUE"
    assert item["signal_date"] == SIGNAL and item["effective_date"] == EFFECTIVE
    assert item["title"].startswith("演示账户")
    assert "1 月 30 日收盘更新 · 下一交易日 2 月 2 日" in item["message"]
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert request.full_url == "https://sctapi.ftqq.com/SCTtestkey123.send"
    form = urllib.parse.parse_qs(request.data.decode("utf-8"))
    assert form["title"] == [item["title"]]
    assert form["desp"] == [item["message"]]
    state_path = root / "accounts" / "demo" / "state" / "notify.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    record = state["deliveries"][item["delivery_key"]]
    assert record["status"] == "sent" and record["attempts"] == 1
    assert record["channel"] == "serverchan"
    assert "SCTtestkey123" not in state_path.read_text(encoding="utf-8")

    code, second = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 0
    assert second["accounts"][0]["status"] == "already_sent"
    assert len(fake.requests) == 1


def test_failed_delivery_stays_retryable_after_run_due_deduped(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="serverchan")
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 40001, "message": "bad key"}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, first = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    item = first["accounts"][0]
    assert item["status"] == "failed"
    assert item["error_code"] == "NOTIFY_DELIVERY_FAILED"
    assert "bad key" in item["error"]
    assert "SCTtestkey123" not in json.dumps(first, ensure_ascii=False)
    state_path = root / "accounts" / "demo" / "state" / "notify.json"
    record = json.loads(state_path.read_text(encoding="utf-8"))["deliveries"][item["delivery_key"]]
    assert record["status"] == "failed" and record["attempts"] == 1

    # run-due has already recorded the event, so only the notify ledger can retry it.
    fake.responses = [{"code": 0, "message": ""}]
    code, second = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 0
    item = second["accounts"][0]
    assert item["status"] == "sent" and item["attempts"] == 2
    assert len(fake.requests) == 2


def test_network_error_redacts_credentials(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="serverchan")
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([urllib.error.URLError("proxy rejected SCTtestkey123")])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "failed"
    assert "SCTtestkey123" not in json.dumps(output, ensure_ascii=False)
    assert "***" in item["error"]


def test_plan_card_uses_feishu_json2_template():
    account = type("Account", (), {"label": "我的账户"})()
    assets = {
        "A": type("Asset", (), {"name": "黄金ETF"})(),
        "B": type("Asset", (), {"name": "红利低波ETF"})(),
    }
    plan = {
        "mode": "lots",
        "signal_date": "2026-11-30",
        "effective_date": "2026-12-01",
        "targets": {"A": 0.15, "B": 0.25, "C": 0.50, "CASH": 0.10},
        "orders": [
            {"symbol": "A", "side": "SELL", "shares": 1000, "amount": 2040.0},
            {"symbol": "B", "side": "BUY", "shares": 2900, "amount": 1499.0},
        ],
        "warnings": ["MAX_ORDER_REVIEW: 请复核大额订单"],
    }

    card = render_plan_card(account, plan, assets)

    assert card["schema"] == "2.0"
    assert card["config"]["update_multi"] is True
    assert card["config"]["width_mode"] == "fill"
    assert card["header"]["title"]["content"] == "我的账户 · 12 月 1 日调仓提醒"
    assert card["header"]["subtitle"]["content"] == "信号日 2026-11-30 · 执行日 2026-12-01"
    assert card["header"]["template"] == "blue"
    elements = card["body"]["elements"]
    main = elements[0]["content"]
    assert "**11 月 30 日收盘更新 · 下一交易日 12 月 1 日**" in main
    assert "**黄金ETF（A）**：<font color='green'>卖出 1,000 份，约 2,000 元</font>" in main
    assert "**红利低波ETF（B）**：<font color='red'>买入 2,900 份，约 1,500 元</font>" in main
    assert "其余不动。" in main
    assert "注意：MAX_ORDER_REVIEW: 请复核大额订单" in elements[1]["content"]
    assert elements[1]["content"].startswith("<font color='orange'>")
    assert elements[2]["text_size"] == "notation"
    assert "等资金可用再买" in elements[2]["content"]


def test_feishu_webhook_sends_signed_card(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="feishu", secret=True)
    webhook = "https://open.feishu.cn/open-apis/bot/v2/hook/test-token"
    monkeypatch.setenv("IVW_TEST_FEISHU_WEBHOOK", webhook)
    monkeypatch.setenv("IVW_TEST_FEISHU_SECRET", "signing-secret")
    monkeypatch.setattr(notify_module.time, "time", lambda: 1_700_000_000)
    fake = _FakeChannel([{"code": 0, "msg": "success"}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "sent" and item["channel"] == "feishu"
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert request.full_url == webhook
    payload = json.loads(request.data.decode("utf-8"))
    assert payload["msg_type"] == "interactive"
    card = payload["card"]
    assert card["schema"] == "2.0"
    assert card["header"]["title"]["content"] == item["title"]
    assert card["header"]["subtitle"]["content"] == "信号日 2026-01-30 · 执行日 2026-02-02"
    assert any("买入" in element.get("content", "") for element in card["body"]["elements"])
    assert payload["timestamp"] == "1700000000"
    expected = base64.b64encode(
        hmac.new(b"1700000000\nsigning-secret", digestmod=hashlib.sha256).digest()
    ).decode("utf-8")
    assert payload["sign"] == expected


def test_feishu_webhook_card_falls_back_to_text(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="feishu")
    webhook = "https://open.feishu.cn/open-apis/bot/v2/hook/token"
    monkeypatch.setenv("IVW_TEST_FEISHU_WEBHOOK", webhook)
    fake = _FakeChannel([
        {"code": 9499, "msg": "Bad Request"},
        {"code": 0, "msg": "success"},
    ])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 0
    assert output["accounts"][0]["status"] == "sent"
    assert len(fake.requests) == 2
    first = json.loads(fake.requests[0].data.decode("utf-8"))
    second = json.loads(fake.requests[1].data.decode("utf-8"))
    assert first["msg_type"] == "interactive"
    assert second["msg_type"] == "text"
    assert second["content"]["text"].startswith(output["accounts"][0]["title"])


def test_feishu_app_mode_fetches_token_and_sends_card(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel=None)
    _set_account(root, notify={
        "channel": "feishu",
        "app_id_env": "IVW_TEST_FEISHU_APP_ID",
        "app_secret_env": "IVW_TEST_FEISHU_APP_SECRET",
        "receive_id_env": "IVW_TEST_FEISHU_RECEIVE_ID",
        "receive_id_type": "chat_id",
    })
    monkeypatch.setenv("IVW_TEST_FEISHU_APP_ID", "cli_test_app")
    monkeypatch.setenv("IVW_TEST_FEISHU_APP_SECRET", "app-secret-value")
    monkeypatch.setenv("IVW_TEST_FEISHU_RECEIVE_ID", "oc_test_chat")
    monkeypatch.setattr(notify_module, "_TOKEN_CACHE", {})
    fake = _FakeChannel([
        {"code": 0, "tenant_access_token": "t-test-token", "expire": 7200},
        {"code": 0, "data": {"message_id": "om_1"}},
        {"code": 0, "data": {"message_id": "om_2"}},
    ])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--test")
    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "sent" and item["channel"] == "feishu"
    assert len(fake.requests) == 2
    token_request, message_request = fake.requests
    assert token_request.full_url == notify_module.FEISHU_TOKEN_URL
    token_body = json.loads(token_request.data.decode("utf-8"))
    assert token_body == {"app_id": "cli_test_app", "app_secret": "app-secret-value"}
    assert message_request.full_url.endswith("/im/v1/messages?receive_id_type=chat_id")
    assert message_request.get_header("Authorization") == "Bearer t-test-token"
    message_body = json.loads(message_request.data.decode("utf-8"))
    assert message_body["receive_id"] == "oc_test_chat"
    assert message_body["msg_type"] == "interactive"
    card = json.loads(message_body["content"])
    assert card["schema"] == "2.0"
    assert "ivw 通知测试" in card["header"]["title"]["content"]
    assert "app-secret-value" not in json.dumps(output, ensure_ascii=False)

    # Second call reuses the cached tenant token.
    code, output = _run(root, capsys, "--account", "demo", "--test")
    assert code == 0
    assert len(fake.requests) == 3
    assert fake.requests[2].full_url.endswith("/im/v1/messages?receive_id_type=chat_id")


def test_feishu_app_card_falls_back_to_text(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel=None)
    _set_account(root, notify={
        "channel": "feishu",
        "app_id_env": "IVW_TEST_FEISHU_APP_ID",
        "app_secret_env": "IVW_TEST_FEISHU_APP_SECRET",
        "receive_id_env": "IVW_TEST_FEISHU_RECEIVE_ID",
    })
    monkeypatch.setenv("IVW_TEST_FEISHU_APP_ID", "cli_test_app")
    monkeypatch.setenv("IVW_TEST_FEISHU_APP_SECRET", "app-secret-value")
    monkeypatch.setenv("IVW_TEST_FEISHU_RECEIVE_ID", "oc_test_chat")
    monkeypatch.setattr(notify_module, "_TOKEN_CACHE", {})
    fake = _FakeChannel([
        {"code": 0, "tenant_access_token": "t-test-token", "expire": 7200},
        {"code": 230099, "msg": "card rejected"},
        {"code": 0, "data": {"message_id": "om_2"}},
    ])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--test")

    assert code == 0
    assert output["accounts"][0]["status"] == "sent"
    assert len(fake.requests) == 3
    fallback = json.loads(fake.requests[2].data.decode("utf-8"))
    assert fallback["msg_type"] == "text"
    assert json.loads(fallback["content"])["text"].startswith(output["accounts"][0]["title"])


def test_feishu_business_error_is_a_failure(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="feishu")
    monkeypatch.setenv("IVW_TEST_FEISHU_WEBHOOK", "https://open.feishu.cn/open-apis/bot/v2/hook/token")
    fake = _FakeChannel([{"code": 19024, "msg": "Key Words Not Found"}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "failed"
    assert "Key Words Not Found" in item["error"]


def test_synthetic_fixture_plan_is_never_pushed(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, data_source="fixture")
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "blocked"
    assert item["error_code"] == "SYNTHETIC_DATA"
    assert fake.requests == []
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()


def test_missing_snapshot_reports_blocked_instead_of_no_plan(tmp_path, capsys):
    root = _repo(tmp_path)
    (root / "data" / "snapshot" / "latest" / "bars.csv").unlink()

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "blocked"
    assert item["error_code"] == "DATA_MISSING"
    assert item["alert"]["status"] == "failed"
    assert item["alert"]["error_code"] == "NOTIFY_SECRET_MISSING"


def test_corrupt_delivery_state_fails_closed(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    state_path = root / "accounts" / "demo" / "state" / "notify.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "failed"
    assert item["error_code"] == "NOTIFY_STATE_ERROR"
    assert fake.requests == []


def test_plan_without_trades_is_omitted(tmp_path):
    root = _repo(tmp_path)
    plan_dir = root / "accounts" / "demo" / "plans" / SIGNAL
    plan_dir.mkdir(parents=True)
    (plan_dir / "plan.json").write_text(json.dumps({
        "account_id": "demo",
        "signal_date": SIGNAL,
        "effective_date": EFFECTIVE,
        "source": "snapshot",
        "mode": "lots",
        "orders": [],
        "targets": {"A": 0.45, "B": 0.45, "CASH": 0.10},
        "guidance": {"rows": []},
        "warnings": [],
        "plan_hash": "no-trades",
    }), encoding="utf-8")

    result = notify_account(root, "demo", SIGNAL)

    assert result["status"] == "no_trades"


def test_stale_plan_is_blocked_before_delivery(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    replace_holdings(holdings_path(root, "demo"), as_of="2026-01-05", cash=900_000, positions={})

    result = notify_account(root, "demo", SIGNAL)

    assert result["status"] == "blocked"
    assert result["error_code"] == "PLAN_STALE"


def test_missing_market_data_blocks_delivery(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    (root / "data" / "snapshot" / "latest" / "bars.csv").unlink()

    result = notify_account(root, "demo", SIGNAL)

    assert result["status"] == "blocked"
    assert result["error_code"] == "DATA_MISSING"


def test_confirmed_plan_is_not_resent(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    replace_holdings(holdings_path(root, "demo"), as_of=EFFECTIVE, cash=1_000_000, positions={})

    result = notify_account(root, "demo", SIGNAL)

    assert result["status"] == "already_confirmed"


def test_retry_uses_the_plan_for_the_requested_date(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)
    old_dir = root / "accounts" / "demo" / "plans" / SIGNAL
    old = json.loads((old_dir / "plan.json").read_text(encoding="utf-8"))
    newer = root / "accounts" / "demo" / "plans" / "2026-02-27"
    newer.mkdir()
    (newer / "plan.json").write_text(json.dumps({
        **old,
        "signal_date": "2026-02-27",
        "effective_date": "2026-03-02",
        "plan_hash": "newer-plan",
    }), encoding="utf-8")

    result = notify_account(root, "demo", EFFECTIVE, dry_run=True)

    assert result["status"] == "would_send"
    assert result["plan_hash"] == old["plan_hash"]
    assert result["signal_date"] == SIGNAL


def test_expired_plan_is_not_sent_late(tmp_path):
    root = _repo(tmp_path)
    run_due(root, ["demo"], SIGNAL)

    result = notify_account(root, "demo", "2026-02-03")

    assert result["status"] == "expired"


def test_dry_run_renders_without_network_or_state(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.delenv("IVW_TEST_SERVERCHAN_KEY", raising=False)
    fake = _FakeChannel([AssertionError("network must not be called")])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL, "--dry-run")

    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "would_send"
    assert item["title"] and item["message"]
    assert fake.requests == []
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()


def test_test_command_sends_without_a_plan(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--test")

    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "sent" and item["event_type"] == "TEST"
    assert "ivw 通知测试" in item["title"]
    assert len(fake.requests) == 1
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()


def test_missing_secret_fails_cleanly_and_can_retry(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.delenv("IVW_TEST_SERVERCHAN_KEY", raising=False)
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    item = output["accounts"][0]
    assert item["status"] == "failed"
    assert item["error_code"] == "NOTIFY_SECRET_MISSING"
    assert "IVW_TEST_SERVERCHAN_KEY" in item["error"]
    assert fake.requests == []

    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 0
    assert output["accounts"][0]["status"] == "sent"


def test_all_skips_unconfigured_accounts(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)
    other = root / "accounts" / "other"
    other.mkdir(parents=True)
    (other / "account.yaml").write_text(yaml.safe_dump({
        "id": "other", "label": "other", "role": "primary", "preset": "test",
        "data_source": "snapshot",
    }), encoding="utf-8")
    replace_holdings(other / "holdings.json", as_of="2026-01-05", cash=300_000, positions={})

    code, output = _run(root, capsys, "--all", "--as-of", SIGNAL)

    assert code == 0
    accounts = {item["account_id"]: item for item in output["accounts"]}
    assert accounts["demo"]["status"] == "sent"
    assert accounts["other"]["status"] == "unconfigured"
    assert len(fake.requests) == 1


def test_explicit_unconfigured_account_and_bad_date_fail(tmp_path, capsys):
    root = _repo(tmp_path, channel=None)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    assert output["accounts"][0]["status"] == "unconfigured"

    assert main(["--root", str(root), "notify", "--account", "demo", "--as-of", "not-a-date"]) == 1
    assert "CONFIG_INVALID" in capsys.readouterr().err


def test_notify_hints_plan_source_when_cli_override_differs(tmp_path):
    root = _repo(tmp_path, data_source="fixture")
    _write_snapshot(root)
    build_account_plan(root, "demo", SIGNAL, source="snapshot")

    result = notify_account(root, "demo", SIGNAL)

    assert result["status"] == "blocked"
    assert result["error_code"] == "PLAN_STALE"
    assert "--source snapshot" in result["error"]
    assert "默认是 fixture" in result["error"]


def test_dotenv_file_is_loaded_without_overriding_existing(monkeypatch, tmp_path):
    monkeypatch.delenv("IVW_DOTENV_KEY", raising=False)
    monkeypatch.delenv("IVW_DOTENV_EXPORT", raising=False)
    monkeypatch.setenv("IVW_DOTENV_EXISTING", "keep")
    env = tmp_path / ".env.local"
    env.write_text(
        "# comment\n"
        "IVW_DOTENV_KEY='scx-secret'\n"
        "IVW_DOTENV_EXISTING=override\n"
        'export IVW_DOTENV_EXPORT="exported"\n'
        "NOT A VALID LINE\n",
        encoding="utf-8",
    )
    loaded = notify_module.load_env_file(env)
    assert set(loaded) == {"IVW_DOTENV_KEY", "IVW_DOTENV_EXPORT"}
    assert os.environ["IVW_DOTENV_KEY"] == "scx-secret"
    assert os.environ["IVW_DOTENV_EXISTING"] == "keep"
    assert os.environ["IVW_DOTENV_EXPORT"] == "exported"


def test_notify_reads_credentials_from_dotenv(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="serverchan")
    monkeypatch.delenv("IVW_TEST_SERVERCHAN_KEY", raising=False)
    (root / ".env.local").write_text("IVW_TEST_SERVERCHAN_KEY=SCTfromfile123\n", encoding="utf-8")
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 0
    assert output["accounts"][0]["status"] == "sent"
    assert len(fake.requests) == 1


def test_retry_recovers_after_transient_network_error(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel="serverchan")
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    sleeps: list[float] = []
    monkeypatch.setattr(notify_module.time, "sleep", lambda seconds: sleeps.append(seconds))
    fake = _FakeChannel([urllib.error.URLError("temporary"), {"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 0
    assert output["accounts"][0]["status"] == "sent"
    assert len(fake.requests) == 2
    assert sleeps == [0.25]


def test_blocked_reminder_pushes_one_alert_per_day(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    (root / "data" / "snapshot" / "latest" / "bars.csv").unlink()
    monkeypatch.setenv("IVW_TEST_SERVERCHAN_KEY", "SCTtestkey123")
    fake = _FakeChannel([{"code": 0, "message": ""}])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)

    code, first = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)

    assert code == 1
    item = first["accounts"][0]
    assert item["status"] == "blocked"
    assert item["alert"]["status"] == "sent"
    assert len(fake.requests) == 1
    form = urllib.parse.parse_qs(fake.requests[0].data.decode("utf-8"))
    assert "提醒未发出" in form["title"][0]
    assert "DATA_MISSING" in form["desp"][0]

    code, second = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1
    assert second["accounts"][0]["alert"]["status"] == "already_sent"
    assert len(fake.requests) == 1


def test_notify_result_failure_classification():
    from ivw.service import notify_result_failed

    assert notify_result_failed({"status": "failed"}) is True
    assert notify_result_failed({"status": "blocked", "error_code": "DATA_MISSING"}) is True
    assert notify_result_failed({"status": "blocked", "error_code": "SYNTHETIC_DATA"}) is False
    assert notify_result_failed({"status": "sent"}) is False
    assert notify_result_failed({"status": "unconfigured"}) is False


def test_dry_run_without_notify_config_renders_plan_for_agent(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, channel=None)
    fake = _FakeChannel([AssertionError("network must not be called")])
    monkeypatch.setattr(notify_module.urllib.request, "urlopen", fake)
    run_due(root, ["demo"], SIGNAL)

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL, "--dry-run")
    assert code == 0
    item = output["accounts"][0]
    assert item["status"] == "would_send" and item["channel"] is None
    assert item["title"] and item["message"] and "买入" in item["message"]
    assert not (root / "accounts" / "demo" / "state" / "notify.json").exists()

    code, output = _run(root, capsys, "--account", "demo", "--as-of", SIGNAL)
    assert code == 1 and output["accounts"][0]["status"] == "unconfigured"

    code, output = _run(root, capsys, "--account", "demo", "--test", "--dry-run")
    assert code == 1 and output["accounts"][0]["status"] == "unconfigured"
    assert fake.requests == []
