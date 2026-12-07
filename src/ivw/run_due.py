"""Scheduler-agnostic due checks based on the latest holdings snapshot."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp, is_session
from .calendar import signal_date as account_signal_date
from .config import load_account
from .errors import SYNTHETIC_DATA_WARNING, InvVolError
from .holdings import Holdings, holdings_path, load_holdings, weights_at
from .planner import latest_plan_dir, load_plan
from .service import build_account_plan, load_market_source


def _state_path(root: Path, account_id: str) -> Path:
    return root / "accounts" / account_id / "state" / "run_due.json"


def _load_state(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _save_state(path: Path, state: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    return value


def _push(
    events: list[dict[str, Any]],
    state: dict[str, str],
    *,
    force: bool,
    account_id: str,
    event_type: str,
    as_of: pd.Timestamp,
    message: str,
    payload: dict[str, Any] | None = None,
) -> None:
    key = f"{account_id}:{event_type}:{as_of.strftime('%Y-%m-%d')}"
    if not force and key in state:
        return
    events.append({
        "event_key": key,
        "account_id": account_id,
        "event_type": event_type,
        "event_date": as_of.strftime("%Y-%m-%d"),
        "message": message,
        "payload": _jsonable(payload or {}),
    })
    state[key] = datetime.now().astimezone().isoformat(timespec="seconds")


def _latest_plan(account_dir: Path) -> tuple[Path, dict[str, Any]] | None:
    try:
        directory = latest_plan_dir(account_dir)
    except InvVolError:
        return None
    return directory, load_plan(directory)


def _render_markdown(
    account_id: str,
    as_of: pd.Timestamp,
    events: list[dict[str, Any]],
    source: str,
) -> str:
    lines = [f"# run-due · {account_id} · {as_of.date()}", ""]
    if source == "fixture":
        lines.extend([f"> {SYNTHETIC_DATA_WARNING}", ""])
    if not events:
        lines.append("无待处理事件。")
    for event in events:
        lines.append(f"## {event['event_type']}")
        lines.append("")
        lines.append(event["message"])
        payload = event.get("payload") or {}
        if payload:
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
            lines.append("```")
        lines.append("")
    return "\n".join(lines)


def _holdings_event_type(error: InvVolError) -> str:
    return "HOLDINGS_INVALID" if error.code.startswith("HOLDINGS_") else "DATA_MISSING"


def _check_plan_state(
    events: list[dict[str, Any]],
    state: dict[str, str],
    *,
    force: bool,
    account_id: str,
    stamp: pd.Timestamp,
    plan: dict[str, Any],
    plan_dir: Path,
    holdings: Holdings,
) -> None:
    effective = as_timestamp(plan["effective_date"])
    if holdings.as_of < effective and stamp == effective:
        _push(
            events,
            state,
            force=force,
            account_id=account_id,
            event_type="EXECUTION_DUE",
            as_of=stamp,
            message="今天是执行日；成交后请覆盖最新现金和全部持仓。",
            payload={
                "plan_dir": str(plan_dir),
                "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
                "effective_date": plan["effective_date"],
            },
        )
    if holdings.as_of < effective and stamp > effective:
        _push(
            events,
            state,
            force=force,
            account_id=account_id,
            event_type="HOLDINGS_STALE",
            as_of=stamp,
            message=f"持仓快照仍早于执行日 {plan['effective_date']}，请更新最新现金和份额。",
            payload={
                "plan_dir": str(plan_dir),
                "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
                "effective_date": plan["effective_date"],
            },
        )


def run_due(
    root: Path,
    account_ids: list[str],
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    stamp = as_timestamp(as_of)
    if not is_session(stamp):
        return {
            "as_of": stamp.strftime("%Y-%m-%d"),
            "status": "not_session",
            "accounts": [],
        }
    results: list[dict[str, Any]] = []
    for account_id in account_ids:
        account, system, _ = load_account(root, account_id)
        selected_source = source or account.data_source
        account_dir = root / "accounts" / account_id
        state_path = _state_path(root, account_id)
        state = _load_state(state_path)
        events: list[dict[str, Any]] = []

        market = None
        try:
            market = load_market_source(root, system, account, selected_source, stamp)
        except InvVolError as exc:
            _push(
                events,
                state,
                force=force,
                account_id=account_id,
                event_type="DATA_MISSING",
                as_of=stamp,
                message=f"{exc.code}: {exc.message}",
            )

        holdings: Holdings | None = None
        try:
            holdings = load_holdings(holdings_path(root, account_id))
        except InvVolError as exc:
            _push(
                events,
                state,
                force=force,
                account_id=account_id,
                event_type="HOLDINGS_MISSING",
                as_of=stamp,
                message=f"{exc.code}: {exc.message}",
            )

        latest = _latest_plan(account_dir)
        plan = None
        plan_dir = None
        if latest:
            plan_dir, plan = latest

        if market is not None and holdings is not None:
            try:
                is_signal = account_signal_date(account, stamp) == stamp
            except InvVolError as exc:
                if exc.code != "NOT_SIGNAL_DATE":
                    _push(
                        events,
                        state,
                        force=force,
                        account_id=account_id,
                        event_type="DATA_MISSING",
                        as_of=stamp,
                        message=f"{exc.code}: {exc.message}",
                    )
                is_signal = False
            if is_signal:
                try:
                    bundle = build_account_plan(root, account_id, stamp, source=selected_source, force=True)
                    plan = bundle.plan
                    plan_dir = bundle.plan_dir
                    _push(
                        events,
                        state,
                        force=force,
                        account_id=account_id,
                        event_type="SIGNAL_DUE",
                        as_of=stamp,
                        message=f"信号日计划：{plan['signal_date']} → {plan['effective_date']}",
                        payload={
                            "plan_dir": str(plan_dir),
                            "plan_hash": plan["plan_hash"],
                            "targets": plan["targets"],
                            "orders": plan["orders"],
                            "warnings": plan["warnings"],
                        },
                    )
                except InvVolError as exc:
                    _push(
                        events,
                        state,
                        force=force,
                        account_id=account_id,
                        event_type=_holdings_event_type(exc),
                        as_of=stamp,
                        message=f"{exc.code}: {exc.message}",
                    )

        if plan is not None and plan_dir is not None and holdings is not None:
            _check_plan_state(
                events,
                state,
                force=force,
                account_id=account_id,
                stamp=stamp,
                plan=plan,
                plan_dir=plan_dir,
                holdings=holdings,
            )
            effective = as_timestamp(plan["effective_date"])
            if stamp > effective and holdings.as_of >= effective and market is not None:
                try:
                    prices = market.panel.loc[stamp] if stamp in market.panel.index else market.panel.iloc[-1]
                    current = weights_at(holdings, prices, account.universe)
                    target = {key: float(value) for key, value in plan["targets"].items()}
                    max_drift = max(
                        abs(current.get(key, 0.0) - target.get(key, 0.0))
                        for key in set(current) | set(target)
                    )
                    threshold = float(account.alerts.get("drift", 0.05))
                    if max_drift > threshold:
                        _push(
                            events,
                            state,
                            force=force,
                            account_id=account_id,
                            event_type="DRIFT_ALERT",
                            as_of=stamp,
                            message=f"实际权重最大偏离 {max_drift:.2%}，超过阈值 {threshold:.2%}。",
                            payload={"actual": current, "target": target, "max_drift": max_drift},
                        )
                except InvVolError as exc:
                    _push(
                        events,
                        state,
                        force=force,
                        account_id=account_id,
                        event_type=_holdings_event_type(exc),
                        as_of=stamp,
                        message=f"{exc.code}: {exc.message}",
                    )

        report_dir = account_dir / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"run-due-{stamp.strftime('%Y-%m-%d')}.md"
        report_path.write_text(_render_markdown(account_id, stamp, events, selected_source), encoding="utf-8")
        _save_state(state_path, state)
        results.append({
            "account_id": account_id,
            "as_of": stamp.strftime("%Y-%m-%d"),
            "source": selected_source,
            "events": events,
            "report": str(report_path),
        })
    return {
        "as_of": stamp.strftime("%Y-%m-%d"),
        "status": "ok",
        "accounts": results,
    }
