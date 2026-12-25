"""Push the one actionable message an account needs on a signal day.

The strategy layer and ``run-due`` stay local: ``run-due`` records that an
event was generated, which is not proof that a private push channel accepted
it.  This module adds a separate delivery ledger per account.  A plan version
is marked sent only after the channel confirms success; failures stay
retryable and are never treated as delivered.

Safety rules:
- only signal-day personal plans with actual trade adjustments are pushed;
- synthetic fixture data, stale/invalid plans, missing holdings and confirmed
  plans are never sent as trade guidance;
- credentials come from environment variables named in account.yaml and are
  redacted from errors and never written to state, reports or stdout.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp
from .config import AccountConfig, Asset, NotifyConfig, load_account
from .errors import InvVolError, fail
from .holdings import holdings_path, load_holdings
from .locks import file_lock
from .planner import plan_for
from .service import validate_execution_plan

STATE_VERSION = 1
PLAN_EVENT = "PLAN_DUE"
MORNING_EVENT = "MORNING_DUE"
DEFAULT_TIMEOUT = 15.0
POST_ATTEMPTS = 3
POST_BACKOFF_SECONDS = (0.25, 0.75)
MAX_KEY = re.compile(r"^scx-([1-9][0-9]{0,19})-(.+)$")
SCTP_KEY = re.compile(r"^sctp(\d+)t")
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FEISHU_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
FEISHU_MESSAGE_URL = "https://open.feishu.cn/open-apis/im/v1/messages"
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


def load_env_file(path: str | Path) -> list[str]:
    """Load KEY=VALUE lines from a local env file without overriding os.environ."""
    file = Path(path)
    if not file.exists():
        return []
    try:
        lines = file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    loaded: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not ENV_KEY.fullmatch(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def required_notify_envs(notify: NotifyConfig) -> tuple[str, ...]:
    """Environment variable names needed by one channel mode (never their values)."""
    envs: list[str] = []
    if notify.channel == "serverchan":
        envs.append(notify.key_env)
    elif notify.channel == "feishu":
        if notify.webhook_env:
            envs.append(notify.webhook_env)
            if notify.secret_env:
                envs.append(notify.secret_env)
        else:
            envs.extend((notify.app_id_env, notify.app_secret_env, notify.receive_id_env))
    if notify.failure_alert is not None:
        envs.extend(required_notify_envs(notify.failure_alert))
    return tuple(dict.fromkeys(envs))


def missing_notify_envs(notify: NotifyConfig) -> list[str]:
    """Return only the names of unset/empty environment variables."""
    return [name for name in required_notify_envs(notify) if not os.environ.get(name, "").strip()]


def notify_env_check(notify: NotifyConfig | None) -> tuple[bool, str]:
    """Readiness summary for ``ivw doctor``; never includes secret values."""
    if notify is None:
        return True, "skipped (notify is not configured)"
    label = notify.channel
    if notify.failure_alert is not None:
        label += f"+failure_alert:{notify.failure_alert.channel}"
    missing = missing_notify_envs(notify)
    if missing:
        return False, f"{label} missing environment variable(s): {', '.join(missing)}"
    return True, f"{label} ready ({', '.join(required_notify_envs(notify))})"


def notify_state_path(root: str | Path, account_id: str) -> Path:
    return Path(root) / "accounts" / account_id / "state" / "notify.json"


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": STATE_VERSION, "deliveries": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        fail("NOTIFY_STATE_ERROR", f"cannot read notify state {path}: {exc}")
    if not isinstance(value, dict) or not isinstance(value.get("deliveries"), dict):
        fail("NOTIFY_STATE_ERROR", f"invalid notify state: {path}")
    return value


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError as exc:
        fail("NOTIFY_STATE_ERROR", f"cannot write notify state {path}: {exc}")
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _account_lock(state_path: Path):
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(
        state_path.with_name(".notify.lock"),
        busy_code="NOTIFY_BUSY",
        busy_message="another notify run is in progress for this account",
    ):
        yield


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _redact(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _format_money(amount: float) -> str:
    value = abs(float(amount))
    if value >= 1000:
        return f"{round(value / 100) * 100:,.0f}"
    return f"{value:,.2f}"


def _format_day(value: str | pd.Timestamp) -> str:
    stamp = as_timestamp(value)
    return f"{stamp.month} 月 {stamp.day} 日"


def plan_adjustments(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Non-zero trade adjustments, sells first."""
    mode = plan.get("mode")
    adjustments: list[dict[str, Any]] = []
    if mode in ("lots", "mixed"):
        for order in plan.get("orders") or []:
            if int(order.get("shares") or 0) <= 0:
                continue
            symbol = str(order["symbol"])
            asset = str(order.get("asset") or symbol)
            adjustments.append({
                "symbol": asset,
                "side": str(order["side"]),
                "shares": int(order["shares"]),
                "amount": abs(float(order["amount"])),
                "product": symbol if symbol != asset else None,
            })
        if mode == "lots":
            return adjustments
    for row in (plan.get("guidance") or {}).get("rows") or []:
        if mode == "mixed" and row.get("order_sequence") is not None:
            continue
        amount = float(row.get("adjustment") or 0)
        if abs(amount) < 0.005:
            continue
        adjustments.append({
            "symbol": str(row["asset"]),
            "side": "BUY" if amount > 0 else "SELL",
            "shares": None,
            "amount": abs(amount),
            "product": row.get("product"),
        })
    adjustments.sort(key=lambda item: (item["side"] != "SELL",))
    return adjustments


@dataclass(frozen=True)
class Notice:
    title: str
    subtitle: str
    heading: str
    actions: tuple[dict[str, Any], ...]
    rest: str
    warnings: tuple[str, ...]
    footer: str
    summary: str


def _build_notice(
    account: AccountConfig,
    plan: dict[str, Any],
    assets: dict[str, Asset],
) -> Notice:
    signal_date = as_timestamp(plan["signal_date"])
    effective = as_timestamp(plan["effective_date"])
    signal_label = _format_day(signal_date)
    effective_label = _format_day(effective)
    if effective == signal_date:
        heading = f"{signal_label}收盘更新 · 当日执行"
        title = f"{account.label} · {signal_label}调仓提醒"
    else:
        heading = f"{signal_label}收盘更新 · 下一交易日 {effective_label}"
        title = f"{account.label} · {effective_label}调仓提醒"

    adjustments = plan_adjustments(plan)
    actions: list[dict[str, Any]] = []
    for item in adjustments:
        symbol = item["symbol"]
        name = assets[symbol].name if symbol in assets else symbol
        label = f"{name}（{symbol}）" if name != symbol else symbol
        amount = _format_money(item["amount"])
        if item["side"] == "SELL":
            action = (f"卖出 {item['shares']:,} 份，约 {amount} 元"
                      if item["shares"] is not None else f"减约 {amount} 元")
            color = "green"
        else:
            action = (f"买入 {item['shares']:,} 份，约 {amount} 元"
                      if item["shares"] is not None else f"补约 {amount} 元")
            color = "red"
        if item.get("product") and item["product"] != symbol:
            action += f"（产品 {item['product']}）"
        actions.append({"label": label, "action": action, "color": color, "side": item["side"]})

    targets = {str(key) for key in (plan.get("targets") or {}) if str(key) != "CASH"}
    adjusted = {item["symbol"] for item in adjustments}
    rest = "其余不动。" if targets - adjusted else ""

    warnings: list[str] = []
    seen: set[str] = set()
    for raw in plan.get("warnings") or []:
        warning = str(raw)
        if warning.startswith("SYNTHETIC_DATA") or warning in seen:
            continue
        seen.add(warning)
        warnings.append(warning)

    title = title.replace("\n", " ").strip()
    return Notice(
        title=title,
        subtitle=f"信号日 {signal_date:%Y-%m-%d} · 执行日 {effective:%Y-%m-%d}",
        heading=heading,
        actions=tuple(actions),
        rest=rest,
        warnings=tuple(warnings),
        footer="等资金可用再买。完成后请更新实际余额和持仓，部分成交也按实际填。",
        summary=f"{title}：{len(actions)} 项调仓",
    )


def render_plan_message(
    account: AccountConfig,
    plan: dict[str, Any],
    assets: dict[str, Asset],
) -> tuple[str, str]:
    """Render the private, actionable signal-day message for one account."""
    notice = _build_notice(account, plan, assets)
    body = [notice.heading, "", *[f"- {item['label']}：{item['action']}" for item in notice.actions]]
    if notice.rest:
        body.extend(["", notice.rest])
    if notice.warnings:
        body.append("")
        if len(notice.warnings) == 1:
            body.append(f"注意：{notice.warnings[0]}")
        else:
            body.append("注意：")
            body.extend(f"- {warning}" for warning in notice.warnings)
    body.extend(["", notice.footer])
    return notice.title, "\n".join(body)


def _feishu_card(
    title: str,
    subtitle: str,
    elements: list[dict[str, Any]],
    *,
    summary: str,
    template: str = "blue",
) -> dict[str, Any]:
    header: dict[str, Any] = {
        "title": {"tag": "plain_text", "content": str(title).replace("\n", " ").strip()},
        "template": template,
    }
    if subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": str(subtitle).replace("\n", " ").strip()}
    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "fill",
            "summary": {"content": str(summary)},
        },
        "header": header,
        "body": {"direction": "vertical", "elements": elements},
    }


def render_plan_card(
    account: AccountConfig,
    plan: dict[str, Any],
    assets: dict[str, Asset],
) -> dict[str, Any]:
    """Feishu card JSON 2.0: header + colored action bullets + grey footer."""
    notice = _build_notice(account, plan, assets)
    main = [f"**{notice.heading}**", ""]
    main.extend(
        f"- **{item['label']}**：<font color='{item['color']}'>{item['action']}</font>"
        for item in notice.actions
    )
    if notice.rest:
        main.extend(["", notice.rest])
    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": "\n".join(main)}]
    if notice.warnings:
        elements.append({
            "tag": "markdown",
            "content": "\n".join(
                f"<font color='orange'>注意：{warning}</font>" for warning in notice.warnings
            ),
        })
    elements.append({
        "tag": "markdown",
        "content": f"<font color='grey'>{notice.footer}</font>",
        "text_size": "notation",
    })
    return _feishu_card(notice.title, notice.subtitle, elements, summary=notice.summary)


def _asset_label(symbol: str, assets: dict[str, Asset]) -> str:
    name = assets[symbol].name if symbol in assets else symbol
    return f"{name}（{symbol}）" if name != symbol else symbol


def _morning_notice(
    account: AccountConfig,
    plan: dict[str, Any],
    assets: dict[str, Asset],
) -> tuple[str, str, str, list[dict[str, Any]], str, list[str]]:
    """Build the title, subtitle, header, action lines, footer and warnings."""
    effective = as_timestamp(plan["effective_date"])
    signal = as_timestamp(plan["signal_date"])
    title = f"{account.label} · {effective:%Y-%m-%d} 今日执行清单"
    subtitle = (
        f"信号日 {signal:%Y-%m-%d} · 执行日 {effective:%Y-%m-%d} · "
        f"plan_hash {plan.get('plan_hash') or '-'}"
    )
    heading = (
        f"**{account.label}（{account.id}）· {effective:%Y-%m-%d} 今日执行清单**\n"
        f"plan_hash：`{plan.get('plan_hash') or '-'}`｜"
        f"现金 {float(plan.get('cash_before') or 0):,.2f} → "
        f"计划后 {float(plan.get('cash_after') or 0):,.2f} 元"
    )
    actions: list[dict[str, Any]] = []
    for order in plan.get("orders") or []:
        shares = int(order.get("shares") or 0)
        if shares <= 0:
            continue
        asset = str(order.get("asset") or order["symbol"])
        label = _asset_label(asset, assets)
        side = "卖出" if order["side"] == "SELL" else "买入"
        text = (
            f"{side} {shares:,} 份，参考价 {float(order['price_ref']):.3f} / "
            f"限价 {float(order['limit_price']):.3f}，约 {abs(float(order['amount'])):,.2f} 元，"
            f"预计费用 {float(order.get('fee') or 0):.2f} 元"
        )
        if str(order["symbol"]) != asset:
            text += f"（产品 {order['symbol']}）"
        if order.get("order_id"):
            text += f"（{order['order_id']}）"
        actions.append({"label": label, "action": text, "color": "green" if side == "卖出" else "red"})

    # Guidance rows mirror exchange orders as well (with order_sequence); only
    # genuine off-exchange / amount-guidance rows should be appended here.
    guidance = (plan.get("guidance") or {}).get("rows") or []
    guidance = [
        row for row in guidance
        if row.get("order_sequence") is None and row.get("channel") != "exchange"
    ]
    for row in guidance:
        amount = float(row.get("adjustment") or 0)
        if abs(amount) < 0.005:
            continue
        asset = str(row["asset"])
        text = (
            f"{'补' if amount > 0 else '减'}约 {abs(amount):,.2f} 元（场外/金额指引）"
            + (f"，产品 {row['product']}" if row.get("product") else "")
        )
        actions.append({
            "label": _asset_label(asset, assets), "action": text,
            "color": "red" if amount > 0 else "green", "guidance": True,
        })

    warnings: list[str] = []
    seen: set[str] = set()
    for raw in plan.get("warnings") or []:
        warning = str(raw)
        if warning.startswith("SYNTHETIC_DATA") or warning in seen:
            continue
        seen.add(warning)
        warnings.append(warning)
    footer = "按限价挂单并核对实际成交；完成后用 `ivw fill` 或 `ivw holdings confirm` 更新实际余额和持仓。"
    return title, subtitle, heading, actions, footer, warnings


def render_morning_message(
    account: AccountConfig,
    plan: dict[str, Any],
    assets: dict[str, Asset],
) -> tuple[str, str]:
    """Render the execution-day 09:00 checklist as plain text / Markdown."""
    title, _subtitle, heading, actions, footer, warnings = _morning_notice(account, plan, assets)
    body = [heading, "", "【今日调仓】"]
    body.extend(f"- {item['label']}：{item['action']}" for item in actions)
    if warnings:
        body.extend(["", "【重要提示】"])
        body.extend(f"- {warning}" for warning in warnings)
    body.extend(["", footer])
    return title, "\n".join(body)


def render_morning_card(
    account: AccountConfig,
    plan: dict[str, Any],
    assets: dict[str, Asset],
) -> dict[str, Any]:
    """Feishu card JSON 2.0 for the execution-day checklist."""
    title, subtitle, heading, actions, footer, warnings = _morning_notice(account, plan, assets)
    main = [heading, "", "**今日调仓**", ""]
    main.extend(
        f"- **{item['label']}**：<font color='{item['color']}'>{item['action']}</font>"
        for item in actions
    )
    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": "\n".join(main)}]
    if warnings:
        elements.append({
            "tag": "markdown",
            "content": "**重要提示**\n" + "\n".join(
                f"<font color='orange'>{warning}</font>" for warning in warnings
            ),
        })
    elements.append({
        "tag": "markdown",
        "content": f"<font color='grey'>{footer}</font>",
        "text_size": "notation",
    })
    return _feishu_card(title, subtitle, elements, summary=f"{title}：{len(actions)} 项")


def render_test_message(account: AccountConfig) -> tuple[str, str]:
    now = datetime.now().astimezone()
    title = f"{account.label} · ivw 通知测试"
    body = (
        "这是一条来自 ivw 的测试消息，用于确认推送渠道可用。\n"
        f"账户：{account.id}\n"
        f"时间：{now.strftime('%Y-%m-%d %H:%M:%S %z')}"
    )
    return title, body


def render_test_card(account: AccountConfig) -> dict[str, Any]:
    title, body = render_test_message(account)
    elements = [
        {"tag": "markdown", "content": body},
        {
            "tag": "markdown",
            "content": "<font color='grey'>收到这条消息说明渠道配置可用；随后可用 --dry-run 预览真实调仓提醒。</font>",
            "text_size": "notation",
        },
    ]
    return _feishu_card(title, "渠道连通性测试", elements, summary=title)


def resolve_serverchan_url(key: str) -> str:
    key = key.strip()
    if not key:
        fail("NOTIFY_SECRET_MISSING", "Server酱 SendKey is empty")
    if key.startswith("scx-"):
        match = MAX_KEY.fullmatch(key)
        if not match:
            fail("NOTIFY_CONFIG_INVALID",
                 "invalid Server酱 Max key format: expected scx-<uid>-<token>")
        return f"https://{match.group(1)}.max.ft07.com/{key}.send"
    if key.startswith("sctp"):
        match = SCTP_KEY.match(key)
        if not match:
            fail("NOTIFY_CONFIG_INVALID",
                 "invalid Server酱³ key format: expected sctp<uid>t<token>")
        return f"https://{match.group(1)}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def _backoff_seconds(attempt: int) -> float:
    return POST_BACKOFF_SECONDS[min(attempt, len(POST_BACKOFF_SECONDS) - 1)]


def _post(url: str, data: bytes, headers: dict[str, str], *, timeout: float) -> dict[str, Any]:
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    attempts = max(1, POST_ATTEMPTS)
    for attempt in range(attempts):
        last_attempt = attempt == attempts - 1
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 200))
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                parsed = json.loads(exc.read().decode("utf-8", "replace"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                detail = str(parsed.get("msg") or parsed.get("message") or parsed.get("code") or "")
            message = f"HTTP {exc.code}" + (f": {detail[:200]}" if detail else "")
            if not last_attempt and (exc.code >= 500 or exc.code == 429):
                time.sleep(_backoff_seconds(attempt))
                continue
            raise InvVolError("NOTIFY_DELIVERY_FAILED", message) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            if not last_attempt:
                time.sleep(_backoff_seconds(attempt))
                continue
            reason = getattr(exc, "reason", None) or type(exc).__name__
            raise InvVolError("NOTIFY_DELIVERY_FAILED", f"network error: {str(reason)[:200]}") from None
        if not 200 <= status < 300:
            raise InvVolError("NOTIFY_DELIVERY_FAILED", f"HTTP {status}")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise InvVolError("NOTIFY_DELIVERY_FAILED", "response is not valid JSON") from None
        if not isinstance(payload, dict):
            raise InvVolError("NOTIFY_DELIVERY_FAILED", "response JSON must be an object")
        return payload
    raise InvVolError("NOTIFY_DELIVERY_FAILED", "delivery failed after retries")  # pragma: no cover


def send_serverchan(key: str, title: str, body: str, *, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    url = resolve_serverchan_url(key)
    data = urllib.parse.urlencode({"title": title, "desp": body}).encode("utf-8")
    payload = _post(
        url,
        data,
        {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        timeout=timeout,
    )
    code = payload.get("code")
    if code != 0:
        message = str(payload.get("message") or payload.get("msg") or f"code={code}")
        raise InvVolError("NOTIFY_DELIVERY_FAILED", f"Server酱 rejected message: {message[:200]}")
    extra = payload.get("data")
    if isinstance(extra, dict) and extra.get("errno") not in (None, 0):
        message = str(extra.get("error") or extra.get("message") or f"errno={extra.get('errno')}")
        raise InvVolError("NOTIFY_DELIVERY_FAILED", f"Server酱 rejected message: {message[:200]}")
    return payload


def feishu_sign(timestamp: int, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float,
) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    merged = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        merged.update(headers)
    return _post(url, data, merged, timeout=timeout)


def _feishu_ok(response: dict[str, Any]) -> bool:
    return response.get("code", response.get("StatusCode")) == 0


def _feishu_error(response: dict[str, Any]) -> str:
    code = response.get("code", response.get("StatusCode"))
    message = str(response.get("msg") or response.get("StatusMessage") or "unknown error")
    return f"code={code}, msg={message[:200]}"


def _tenant_token(app_id: str, app_secret: str, *, timeout: float) -> str:
    cache_key = hashlib.sha256(f"{app_id}\0{app_secret}".encode("utf-8")).hexdigest()
    now = time.time()
    cached = _TOKEN_CACHE.get(cache_key)
    if cached and cached[1] > now + 60:
        return cached[0]
    response = _post_json(
        FEISHU_TOKEN_URL,
        {"app_id": app_id, "app_secret": app_secret},
        timeout=timeout,
    )
    if not _feishu_ok(response):
        raise InvVolError("NOTIFY_DELIVERY_FAILED", f"飞书 token rejected: {_feishu_error(response)}")
    token = response.get("tenant_access_token")
    if not isinstance(token, str) or not token:
        raise InvVolError("NOTIFY_DELIVERY_FAILED", "飞书 token response missing tenant_access_token")
    expire = float(response.get("expire") or 7200)
    _TOKEN_CACHE[cache_key] = (token, now + expire)
    return token


def _feishu_webhook_post(
    webhook: str,
    payload: dict[str, Any],
    secret: str,
    *,
    timeout: float,
) -> dict[str, Any]:
    body = dict(payload)
    if secret:
        timestamp = int(time.time())
        body["timestamp"] = str(timestamp)
        body["sign"] = feishu_sign(timestamp, secret)
    return _post_json(webhook, body, timeout=timeout)


def _feishu_app_post(
    token: str,
    receive_id: str,
    receive_id_type: str,
    msg_type: str,
    content: str,
    *,
    timeout: float,
) -> dict[str, Any]:
    url = f"{FEISHU_MESSAGE_URL}?receive_id_type={urllib.parse.quote(receive_id_type)}"
    return _post_json(
        url,
        {"receive_id": receive_id, "msg_type": msg_type, "content": content},
        headers={"Authorization": f"Bearer {token}"},
        timeout=timeout,
    )


def _text_fallback(title: str, body: str) -> str:
    return f"{title}\n{body}" if title else body


def send_feishu_webhook(
    webhook: str,
    card: dict[str, Any],
    title: str,
    body: str,
    secret: str = "",
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Send a JSON 2.0 interactive card through a custom bot webhook.

    Official custom-bot card payloads use the top-level ``card`` field (not
    ``content``).  If the card is rejected by business validation, fall back to
    a plain text message once so the reminder is not lost.
    """
    webhook = webhook.strip()
    if not webhook.startswith("https://"):
        fail("NOTIFY_CONFIG_INVALID", "feishu webhook URL must start with https://")
    response = _feishu_webhook_post(
        webhook, {"msg_type": "interactive", "card": card}, secret, timeout=timeout
    )
    if _feishu_ok(response):
        return response
    card_error = _feishu_error(response)
    fallback = _feishu_webhook_post(
        webhook,
        {"msg_type": "text", "content": {"text": _text_fallback(title, body)}},
        secret,
        timeout=timeout,
    )
    if _feishu_ok(fallback):
        return fallback
    raise InvVolError(
        "NOTIFY_DELIVERY_FAILED",
        f"飞书 rejected card ({card_error}) and text fallback ({_feishu_error(fallback)})",
    )


def send_feishu_app(
    app_id: str,
    app_secret: str,
    receive_id: str,
    receive_id_type: str,
    card: dict[str, Any],
    title: str,
    body: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Send an interactive card via the Feishu app API (im/v1/messages)."""
    token = _tenant_token(app_id, app_secret, timeout=timeout)
    response = _feishu_app_post(
        token, receive_id, receive_id_type, "interactive",
        json.dumps(card, ensure_ascii=False), timeout=timeout,
    )
    if _feishu_ok(response):
        return response
    card_error = _feishu_error(response)
    fallback = _feishu_app_post(
        token, receive_id, receive_id_type, "text",
        json.dumps({"text": _text_fallback(title, body)}, ensure_ascii=False),
        timeout=timeout,
    )
    if _feishu_ok(fallback):
        return fallback
    raise InvVolError(
        "NOTIFY_DELIVERY_FAILED",
        f"飞书 rejected card ({card_error}) and text fallback ({_feishu_error(fallback)})",
    )


def deliver(
    notify: NotifyConfig,
    title: str,
    body: str,
    *,
    card: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    if notify.channel == "serverchan":
        key = os.environ.get(notify.key_env, "").strip()
        if not key:
            fail(
                "NOTIFY_SECRET_MISSING",
                f"environment variable {notify.key_env} is not set; "
                "notify.key_env holds the variable name, not the SendKey",
            )
        try:
            send_serverchan(key, title, body, timeout=timeout)
        except InvVolError as exc:
            raise InvVolError(exc.code, _redact(exc.message, [key])) from None
        return notify.channel
    if notify.channel == "feishu":
        payload_card = card or _feishu_card(
            title,
            "",
            [{"tag": "markdown", "content": body}],
            summary=title,
        )
        if notify.webhook_env:
            webhook = os.environ.get(notify.webhook_env, "").strip()
            if not webhook:
                fail(
                    "NOTIFY_SECRET_MISSING",
                    f"environment variable {notify.webhook_env} is not set; "
                    "notify.webhook_env holds the variable name, not the webhook URL",
                )
            secret = os.environ.get(notify.secret_env, "").strip() if notify.secret_env else ""
            if notify.secret_env and not secret:
                fail("NOTIFY_SECRET_MISSING", f"environment variable {notify.secret_env} is not set")
            try:
                send_feishu_webhook(webhook, payload_card, title, body, secret, timeout=timeout)
            except InvVolError as exc:
                raise InvVolError(exc.code, _redact(exc.message, [webhook, secret])) from None
            return notify.channel
        if notify.app_id_env:
            app_id = os.environ.get(notify.app_id_env, "").strip()
            app_secret = os.environ.get(notify.app_secret_env, "").strip()
            receive_id = os.environ.get(notify.receive_id_env, "").strip()
            for env_name, value in (
                (notify.app_id_env, app_id),
                (notify.app_secret_env, app_secret),
                (notify.receive_id_env, receive_id),
            ):
                if not value:
                    fail("NOTIFY_SECRET_MISSING", f"environment variable {env_name} is not set")
            try:
                send_feishu_app(
                    app_id, app_secret, receive_id, notify.receive_id_type,
                    payload_card, title, body, timeout=timeout,
                )
            except InvVolError as exc:
                raise InvVolError(exc.code, _redact(exc.message, [app_secret])) from None
            return notify.channel
        fail("CONFIG_INVALID", "feishu notify mode is not configured")
    fail("CONFIG_INVALID", f"unsupported notify channel: {notify.channel}")


def _deliver_recorded(
    account: AccountConfig,
    state_path: Path,
    delivery_key: str,
    base: dict[str, Any],
    title: str,
    body: str,
    card: dict[str, Any] | None,
) -> dict[str, Any]:
    """Deliver once under the caller's account lock and record the receipt."""
    state = _load_state(state_path)
    previous = state["deliveries"].get(delivery_key)
    previous = previous if isinstance(previous, dict) else {}
    attempts = int(previous.get("attempts") or 0) + 1
    now = _now()
    try:
        channel = deliver(account.notify, title, body, card=card)
    except InvVolError as exc:
        state["deliveries"][delivery_key] = {
            "status": "failed",
            "event_type": base.get("event_type"),
            "signal_date": base.get("signal_date"),
            "effective_date": base.get("effective_date"),
            "plan_hash": base.get("plan_hash"),
            "channel": account.notify.channel,
            "attempts": attempts,
            "first_attempt_at": previous.get("first_attempt_at") or now,
            "last_attempt_at": now,
            "error_code": exc.code,
            "error": exc.message,
        }
        _save_state(state_path, state)
        base.update(status="failed", attempts=attempts, error_code=exc.code, error=exc.message)
        return base
    state["deliveries"][delivery_key] = {
        "status": "sent",
        "event_type": base.get("event_type"),
        "signal_date": base.get("signal_date"),
        "effective_date": base.get("effective_date"),
        "plan_hash": base.get("plan_hash"),
        "channel": channel,
        "attempts": attempts,
        "first_attempt_at": previous.get("first_attempt_at") or now,
        "last_attempt_at": now,
        "sent_at": now,
    }
    _save_state(state_path, state)
    base.update(status="sent", attempts=attempts, sent_at=now)
    return base


def _base_result(account: AccountConfig, **fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "account_id": account.id,
        "channel": account.notify.channel if account.notify else None,
    }
    result.update(fields)
    return result


def notify_account(
    root: str | Path,
    account_id: str,
    as_of: str | pd.Timestamp | None = None,
    *,
    source: str | None = None,
    dry_run: bool = False,
    test: bool = False,
) -> dict[str, Any]:
    """Deliver the pending signal-day plan message for one account.

    The caller is expected to have run ``run_due`` first for the same date so
    a fresh plan exists.  Retrying after a failed delivery does not depend on
    ``run-due``'s event dedupe state: the delivery ledger decides.
    """
    root = Path(root)
    load_env_file(root / ".env.local")
    account, system, assets = load_account(root, account_id)
    if account.notify is None and (not dry_run or test):
        return _base_result(
            account,
            status="unconfigured",
            reason="notify is not configured in account.yaml",
        )

    if test:
        title, body = render_test_message(account)
        if dry_run:
            return _base_result(account, status="would_send", event_type="TEST", title=title, message=body)
        try:
            deliver(account.notify, title, body, card=render_test_card(account))
        except InvVolError as exc:
            return _base_result(
                account, status="failed", event_type="TEST", attempts=1,
                title=title, message=body, error_code=exc.code, error=exc.message,
            )
        return _base_result(
            account, status="sent", event_type="TEST", attempts=1,
            title=title, message=body, sent_at=_now(),
        )

    if as_of is None:
        fail("CONFIG_INVALID", "notify requires --as-of")
    stamp = as_timestamp(as_of)
    stamp_text = stamp.strftime("%Y-%m-%d")
    account_dir = root / "accounts" / account_id
    try:
        plan_dir, plan = plan_for(account_dir, stamp)
    except InvVolError as exc:
        return _base_result(account, status="no_plan", reason=f"{exc.code}: {exc.message}")

    if plan.get("account_id") != account.id:
        return _base_result(
            account, status="blocked", event_type=PLAN_EVENT, error_code="PLAN_INVALID",
            error="latest plan belongs to a different account",
        )
    if not plan.get("plan_hash"):
        return _base_result(
            account, status="blocked", event_type=PLAN_EVENT, error_code="PLAN_INVALID",
            error="latest plan has no plan_hash",
        )
    signal_date = str(plan.get("signal_date") or "")
    effective_date = str(plan.get("effective_date") or "")
    if not signal_date or not effective_date or signal_date > stamp_text:
        return _base_result(
            account, status="not_due", event_type=PLAN_EVENT,
            signal_date=signal_date or None, effective_date=effective_date or None,
            reason="plan is not due yet",
        )
    if effective_date < stamp_text:
        return _base_result(
            account, status="expired", event_type=PLAN_EVENT,
            signal_date=signal_date, effective_date=effective_date,
            reason="execution date has passed",
        )

    warnings = [str(item) for item in plan.get("warnings") or []]
    if plan.get("source") == "fixture" or any(item.startswith("SYNTHETIC_DATA") for item in warnings):
        return _base_result(
            account, status="blocked", event_type=PLAN_EVENT,
            signal_date=signal_date, effective_date=effective_date,
            plan_hash=plan.get("plan_hash"), error_code="SYNTHETIC_DATA",
            error="synthetic fixture data cannot be sent as real trade guidance",
        )

    adjustments = plan_adjustments(plan)
    if not adjustments:
        return _base_result(
            account, status="no_trades", event_type=PLAN_EVENT,
            signal_date=signal_date, effective_date=effective_date,
            plan_hash=plan.get("plan_hash"), reason="plan has no trade adjustments",
        )

    try:
        holdings = load_holdings(holdings_path(root, account_id))
    except InvVolError as exc:
        return _base_result(
            account, status="blocked", event_type=PLAN_EVENT,
            signal_date=signal_date, effective_date=effective_date,
            plan_hash=plan.get("plan_hash"), error_code=exc.code, error=exc.message,
        )
    if holdings.confirmed(plan):
        return _base_result(
            account, status="already_confirmed", event_type=PLAN_EVENT,
            signal_date=signal_date, effective_date=effective_date,
            plan_hash=plan.get("plan_hash"), reason="holdings already confirm this plan",
        )

    expected_source = source or account.spec.data_source
    try:
        validate_execution_plan(root, account, system, holdings, plan, source=expected_source)
    except InvVolError as exc:
        message = exc.message
        plan_source = str(plan.get("source") or "")
        if source is None and plan_source and plan_source != expected_source:
            message += (
                f"；该计划记录的数据源为 {plan_source}（账户/预设默认是 {expected_source}），"
                f"若当天 `ivw plan` 使用了 `--source {plan_source}`，"
                f"请给 notify 传入相同的 `--source {plan_source}`"
            )
        return _base_result(
            account, status="blocked", event_type=PLAN_EVENT,
            signal_date=signal_date, effective_date=effective_date,
            plan_hash=plan.get("plan_hash"), error_code=exc.code, error=message,
        )

    delivery_key = f"{PLAN_EVENT}:{effective_date}:{plan['plan_hash']}"
    title, body = render_plan_message(account, plan, assets)
    card = render_plan_card(account, plan, assets)
    state_path = notify_state_path(root, account_id)
    state = _load_state(state_path)
    record = state["deliveries"].get(delivery_key)
    base = _base_result(
        account, event_type=PLAN_EVENT, signal_date=signal_date,
        effective_date=effective_date, plan_hash=plan["plan_hash"],
        delivery_key=delivery_key, title=title, message=body,
    )
    if isinstance(record, dict) and record.get("status") == "sent":
        base.update(
            status="already_sent",
            attempts=record.get("attempts", 1),
            sent_at=record.get("sent_at"),
        )
        return base
    if dry_run:
        base.update(
            status="would_send",
            attempts=int(record.get("attempts") or 0) if isinstance(record, dict) else 0,
        )
        return base

    try:
        with _account_lock(state_path):
            state = _load_state(state_path)
            record = state["deliveries"].get(delivery_key)
            if isinstance(record, dict) and record.get("status") == "sent":
                base.update(
                    status="already_sent",
                    attempts=record.get("attempts", 1),
                    sent_at=record.get("sent_at"),
                )
                return base
            return _deliver_recorded(account, state_path, delivery_key, base, title, body, card)
    except InvVolError as exc:
        base.update(
            status="failed", error_code=exc.code, error=exc.message,
            attempts=int(record.get("attempts") or 0) if isinstance(record, dict) else 0,
        )
        return base


def send_alert(
    root: str | Path,
    account_id: str,
    as_of: str | pd.Timestamp | None,
    *,
    error_code: str,
    error: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Push one operational alert per account/day/error when a reminder is blocked.

    Without this a signal-day failure (missing market data, stale holdings, ...)
    would leave the user with no message at all.  Dedupe lives in the same
    delivery ledger as plan messages so retries never spam the channel.
    """
    root = Path(root)
    load_env_file(root / ".env.local")
    account, _, _ = load_account(root, account_id)
    if account.notify is None:
        return {"status": "unconfigured"}
    day = str(as_of or datetime.now().astimezone().date().isoformat())
    state_path = notify_state_path(root, account_id)
    key = f"ALERT:{error_code}:{day}"
    title = f"{account.label} · ivw 提醒未发出"
    body = f"{day} 的调仓提醒被拦截：{error_code}: {error}"
    state = _load_state(state_path)
    record = state["deliveries"].get(key)
    if isinstance(record, dict) and record.get("status") == "sent":
        return {"status": "already_sent", "event_key": key, "sent_at": record.get("sent_at")}
    if dry_run:
        return {"status": "would_send", "event_key": key, "title": title, "message": body}
    try:
        with _account_lock(state_path):
            state = _load_state(state_path)
            record = state["deliveries"].get(key)
            if isinstance(record, dict) and record.get("status") == "sent":
                return {"status": "already_sent", "event_key": key, "sent_at": record.get("sent_at")}
            previous = record if isinstance(record, dict) else {}
            attempts = int(previous.get("attempts") or 0) + 1
            now = _now()
            try:
                channel = deliver(account.notify, title, body)
            except InvVolError as exc:
                state["deliveries"][key] = {
                    "status": "failed",
                    "event_type": "ALERT",
                    "date": day,
                    "blocked_code": error_code,
                    "channel": account.notify.channel,
                    "attempts": attempts,
                    "first_attempt_at": previous.get("first_attempt_at") or now,
                    "last_attempt_at": now,
                    "error_code": exc.code,
                    "error": exc.message,
                }
                _save_state(state_path, state)
                return {
                    "status": "failed", "event_key": key, "attempts": attempts,
                    "error_code": exc.code, "error": exc.message,
                }
            state["deliveries"][key] = {
                "status": "sent",
                "event_type": "ALERT",
                "date": day,
                "blocked_code": error_code,
                "channel": channel,
                "attempts": attempts,
                "first_attempt_at": previous.get("first_attempt_at") or now,
                "last_attempt_at": now,
                "sent_at": now,
            }
            _save_state(state_path, state)
            return {"status": "sent", "event_key": key, "attempts": attempts, "sent_at": now}
    except InvVolError as exc:
        return {"status": "failed", "event_key": key, "error_code": exc.code, "error": exc.message}


def send_delivery_failure_alert(
    root: str | Path,
    account_id: str,
    as_of: str | pd.Timestamp | None,
    *,
    event_type: str,
    error_code: str,
    error: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Send one operational alert when a primary channel delivery fails.

    Strictly non-recursive: this function calls ``deliver`` directly and only
    records its own result.  A failure of this alert is logged in the same
    ledger and never triggers another alert.  Dedupe key uses account (via the
    ledger path), date, event type, error code and channel.
    """
    root = Path(root)
    load_env_file(root / ".env.local")
    account, _, _ = load_account(root, account_id)
    if account.notify is None or account.notify.failure_alert is None:
        return {"status": "skipped", "reason": "notify.failure_alert is not configured"}
    day = str(as_of or datetime.now().astimezone().date().isoformat())
    alert_config = account.notify.failure_alert
    key = f"FAILURE_ALERT:{event_type}:{day}:{error_code}:{account.notify.channel}"
    state_path = notify_state_path(root, account_id)
    secrets = [
        os.environ.get(name, "").strip()
        for name in required_notify_envs(account.notify)
    ]
    safe_error = _redact(str(error)[:300], secrets)
    title = f"{account.label} · 推送失败告警"
    body = (
        f"{day} {event_type} 主渠道 {account.notify.channel} 投递失败："
        f"{error_code}: {safe_error}。请检查渠道配置与网络后重试相应命令。"
    )
    state = _load_state(state_path)
    record = state["deliveries"].get(key)
    if isinstance(record, dict) and record.get("status") == "sent":
        return {"status": "already_sent", "event_key": key, "sent_at": record.get("sent_at")}
    if dry_run:
        return {"status": "would_send", "event_key": key, "title": title, "message": body}
    try:
        with _account_lock(state_path):
            state = _load_state(state_path)
            record = state["deliveries"].get(key)
            if isinstance(record, dict) and record.get("status") == "sent":
                return {"status": "already_sent", "event_key": key, "sent_at": record.get("sent_at")}
            previous = record if isinstance(record, dict) else {}
            attempts = int(previous.get("attempts") or 0) + 1
            now = _now()
            try:
                channel = deliver(alert_config, title, body)
            except InvVolError as exc:
                state["deliveries"][key] = {
                    "status": "failed",
                    "event_type": "FAILURE_ALERT",
                    "date": day,
                    "blocked_code": error_code,
                    "channel": alert_config.channel,
                    "attempts": attempts,
                    "first_attempt_at": previous.get("first_attempt_at") or now,
                    "last_attempt_at": now,
                    "error_code": exc.code,
                    "error": exc.message,
                }
                _save_state(state_path, state)
                return {
                    "status": "failed", "event_key": key, "attempts": attempts,
                    "error_code": exc.code, "error": exc.message,
                    "recursion_guarded": True,
                }
            state["deliveries"][key] = {
                "status": "sent",
                "event_type": "FAILURE_ALERT",
                "date": day,
                "blocked_code": error_code,
                "channel": channel,
                "attempts": attempts,
                "first_attempt_at": previous.get("first_attempt_at") or now,
                "last_attempt_at": now,
                "sent_at": now,
            }
            _save_state(state_path, state)
            return {"status": "sent", "event_key": key, "attempts": attempts, "sent_at": now}
    except InvVolError as exc:
        return {
            "status": "failed", "event_key": key, "error_code": exc.code,
            "error": exc.message, "recursion_guarded": True,
        }


def _validation_hint(source: str | None, plan: dict, expected_source: str) -> str:
    plan_source = str(plan.get("source") or "")
    if source is None and plan_source and plan_source != expected_source:
        return (
            f"；该计划记录的数据源为 {plan_source}（账户/预设默认是 {expected_source}），"
            f"若当天 `ivw plan` 使用了 `--source {plan_source}`，"
            f"请给本命令传入相同的 `--source {plan_source}`"
        )
    return ""


def morning_account(
    root: str | Path,
    account_id: str,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Push one idempotent execution-day 09:00 checklist for one account.

    Separate from the signal-day ``PLAN_DUE`` message: the same plan can produce
    one signal-day notice and one execution-day checklist, each deduped by its
    own ledger key.  Safety gates mirror ``notify_account``.
    """
    root = Path(root)
    load_env_file(root / ".env.local")
    account, system, assets = load_account(root, account_id)
    if account.notify is None and not dry_run:
        return _base_result(
            account, status="unconfigured",
            reason="notify is not configured in account.yaml",
        )
    stamp = as_timestamp(as_of)
    stamp_text = stamp.strftime("%Y-%m-%d")
    account_dir = root / "accounts" / account_id
    try:
        plan_dir, plan = plan_for(account_dir, stamp)
    except InvVolError as exc:
        return _base_result(account, status="no_plan", reason=f"{exc.code}: {exc.message}")

    signal_date = str(plan.get("signal_date") or "")
    effective_date = str(plan.get("effective_date") or "")
    base_plan = _base_result(
        account, event_type=MORNING_EVENT, signal_date=signal_date or None,
        effective_date=effective_date or None, plan_hash=plan.get("plan_hash"),
    )
    if plan.get("account_id") != account.id or not plan.get("plan_hash"):
        base_plan.update(status="blocked", error_code="PLAN_INVALID",
                         error="latest plan is invalid or belongs to a different account")
        return base_plan
    if effective_date != stamp_text:
        base_plan.update(
            status="not_due",
            reason=f"plan effective date is {effective_date or 'unknown'}, not {stamp_text}",
        )
        return base_plan
    if not signal_date or signal_date > stamp_text:
        base_plan.update(status="blocked", error_code="PLAN_INVALID",
                         error="plan signal date is missing or in the future")
        return base_plan
    warnings = [str(item) for item in plan.get("warnings") or []]
    if plan.get("source") == "fixture" or any(item.startswith("SYNTHETIC_DATA") for item in warnings):
        base_plan.update(
            status="blocked", error_code="SYNTHETIC_DATA",
            error="synthetic fixture data cannot be sent as real trade guidance",
        )
        return base_plan
    try:
        holdings = load_holdings(holdings_path(root, account_id))
    except InvVolError as exc:
        base_plan.update(status="blocked", error_code=exc.code, error=exc.message)
        return base_plan
    if holdings.confirmed(plan):
        base_plan.update(status="already_confirmed", reason="holdings already confirm this plan")
        return base_plan
    if not plan_adjustments(plan):
        base_plan.update(status="no_action", reason="plan has no trade adjustments")
        return base_plan

    expected_source = source or account.spec.data_source
    try:
        validate_execution_plan(root, account, system, holdings, plan, source=expected_source)
    except InvVolError as exc:
        base_plan.update(
            status="blocked", error_code=exc.code,
            error=exc.message + _validation_hint(source, plan, expected_source),
        )
        return base_plan

    delivery_key = f"{MORNING_EVENT}:{stamp_text}:{plan['plan_hash']}"
    title, body = render_morning_message(account, plan, assets)
    card = render_morning_card(account, plan, assets)
    state_path = notify_state_path(root, account_id)
    state = _load_state(state_path)
    record = state["deliveries"].get(delivery_key)
    base = _base_result(
        account, event_type=MORNING_EVENT, signal_date=signal_date,
        effective_date=effective_date, plan_hash=plan["plan_hash"],
        delivery_key=delivery_key, as_of=stamp_text, title=title, message=body,
    )
    if isinstance(record, dict) and record.get("status") == "sent":
        base.update(
            status="already_sent",
            attempts=record.get("attempts", 1),
            sent_at=record.get("sent_at"),
        )
        return base
    if dry_run:
        base.update(
            status="would_send",
            attempts=int(record.get("attempts") or 0) if isinstance(record, dict) else 0,
        )
        return base
    try:
        with _account_lock(state_path):
            state = _load_state(state_path)
            record = state["deliveries"].get(delivery_key)
            if isinstance(record, dict) and record.get("status") == "sent":
                base.update(
                    status="already_sent",
                    attempts=record.get("attempts", 1),
                    sent_at=record.get("sent_at"),
                )
                return base
            return _deliver_recorded(account, state_path, delivery_key, base, title, body, card)
    except InvVolError as exc:
        base.update(
            status="failed", error_code=exc.code, error=exc.message,
            attempts=int(record.get("attempts") or 0) if isinstance(record, dict) else 0,
        )
        return base
