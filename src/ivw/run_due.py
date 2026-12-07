"""Scheduler-agnostic due checks.

The strategy layer runs first and emits one signal event per strategy, with no
dependency on any holdings snapshot.  The personal layer then turns that signal
into per-account plans and reminders.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp, is_session, signal_date
from .config import AccountConfig, StrategySpec, load_account
from .errors import SYNTHETIC_DATA_WARNING, InvVolError
from .holdings import Holdings, holdings_path, load_holdings, weights_at
from .planner import latest_plan_dir, load_plan
from .service import MarketSource, build_account_plan, load_market_source, resolve_signal
from .signal import signal_key, signal_root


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
    scope: str,
    scope_field: str,
    event_type: str,
    as_of: pd.Timestamp,
    message: str,
    payload: dict[str, Any] | None = None,
) -> None:
    key = f"{scope}:{event_type}:{as_of.strftime('%Y-%m-%d')}"
    if not force and key in state:
        return
    events.append({
        "event_key": key,
        scope_field: scope,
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


def _render_markdown(scope: str, as_of: pd.Timestamp, events: list[dict[str, Any]], source: str) -> str:
    lines = [f"# run-due · {scope} · {as_of.date()}", ""]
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
    if error.code == "HOLDINGS_MISSING":
        return "HOLDINGS_MISSING"
    if error.code.startswith("HOLDINGS_"):
        return "HOLDINGS_INVALID"
    return "DATA_MISSING"


def _is_signal_day(schedule, stamp: pd.Timestamp, events, state, *, force, scope, scope_field) -> bool:
    try:
        return signal_date(schedule, stamp) == stamp
    except InvVolError as exc:
        if exc.code != "NOT_SIGNAL_DATE":
            _push(
                events,
                state,
                force=force,
                scope=scope,
                scope_field=scope_field,
                event_type="DATA_MISSING",
                as_of=stamp,
                message=f"{exc.code}: {exc.message}",
            )
        return False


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
            scope=account_id,
            scope_field="account_id",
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
            scope=account_id,
            scope_field="account_id",
            event_type="HOLDINGS_STALE",
            as_of=stamp,
            message=f"持仓快照仍早于执行日 {plan['effective_date']}，请更新最新现金和份额。",
            payload={
                "plan_dir": str(plan_dir),
                "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
                "effective_date": plan["effective_date"],
            },
        )


def _load_contexts(
    root: Path,
    account_ids: list[str],
    stamp: pd.Timestamp,
    source: str | None,
) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    for account_id in account_ids:
        account, system, _ = load_account(root, account_id)
        selected_source = source or account.data_source
        market: MarketSource | None = None
        market_error: InvVolError | None = None
        try:
            market = load_market_source(root, system, account.universe, selected_source, stamp)
        except InvVolError as exc:
            market_error = exc
        holdings: Holdings | None = None
        holdings_error: InvVolError | None = None
        try:
            holdings = load_holdings(holdings_path(root, account_id))
        except InvVolError as exc:
            holdings_error = exc
        contexts.append({
            "account_id": account_id,
            "account": account,
            "system": system,
            "source": selected_source,
            "market": market,
            "market_error": market_error,
            "holdings": holdings,
            "holdings_error": holdings_error,
        })
    return contexts


def _strategy_events(
    root: Path,
    contexts: list[dict[str, Any]],
    stamp: pd.Timestamp,
    *,
    force: bool,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for context in contexts:
        account: AccountConfig = context["account"]
        spec: StrategySpec = account.spec
        key = signal_key(spec, context["source"])
        entry = grouped.setdefault(key, {
            "spec": spec,
            "source": context["source"],
            "system": context["system"],
            "market": context["market"],
            "market_error": context["market_error"],
        })
        if entry["market"] is None and context["market"] is not None:
            entry["market"] = context["market"]
            entry["market_error"] = None

    results: list[dict[str, Any]] = []
    for key, entry in grouped.items():
        spec = entry["spec"]
        source = entry["source"]
        base = signal_root(root, spec, source)
        state_path = base / "state.json"
        state = _load_state(state_path)
        events: list[dict[str, Any]] = []

        if entry["market"] is None:
            error: InvVolError = entry["market_error"]
            _push(
                events,
                state,
                force=force,
                scope=key,
                scope_field="strategy_key",
                event_type="DATA_MISSING",
                as_of=stamp,
                message=f"{error.code}: {error.message}",
            )
        elif _is_signal_day(
            spec.schedule,
            stamp,
            events,
            state,
            force=force,
            scope=key,
            scope_field="strategy_key",
        ):
            try:
                bundle = resolve_signal(root, spec, entry["system"], stamp, source=source, force=True)
                signal = bundle.signal
                _push(
                    events,
                    state,
                    force=force,
                    scope=key,
                    scope_field="strategy_key",
                    event_type="SIGNAL_DUE",
                    as_of=stamp,
                    message=(
                        f"信号日目标权重：{signal.signal_date.strftime('%Y-%m-%d')} → "
                        f"{signal.effective_date.strftime('%Y-%m-%d')}"
                    ),
                    payload={
                        "signal_dir": str(bundle.signal_dir),
                        "signal_hash": signal.signal_hash,
                        "strategy_hash": signal.strategy_hash,
                        "preset": signal.preset,
                        "universe": list(signal.universe),
                        "signal_date": signal.signal_date.strftime("%Y-%m-%d"),
                        "effective_date": signal.effective_date.strftime("%Y-%m-%d"),
                        "targets": signal.targets,
                        "prices": signal.prices,
                        "volatility_annualized": signal.volatility_annualized,
                        "source": signal.source,
                        "data_hash": signal.data_hash,
                        "warnings": list(signal.warnings),
                    },
                )
            except InvVolError as exc:
                _push(
                    events,
                    state,
                    force=force,
                    scope=key,
                    scope_field="strategy_key",
                    event_type="DATA_MISSING",
                    as_of=stamp,
                    message=f"{exc.code}: {exc.message}",
                )

        report_path = base / "reports" / f"run-due-{stamp.strftime('%Y-%m-%d')}.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(_render_markdown(key, stamp, events, source), encoding="utf-8")
        _save_state(state_path, state)
        results.append({
            "strategy_key": key,
            "preset": spec.preset,
            "universe": list(spec.universe),
            "source": source,
            "events": events,
            "report": str(report_path),
        })
    return results


def _account_events(
    root: Path,
    contexts: list[dict[str, Any]],
    stamp: pd.Timestamp,
    *,
    force: bool,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for context in contexts:
        account_id: str = context["account_id"]
        account: AccountConfig = context["account"]
        source: str = context["source"]
        market: MarketSource | None = context["market"]
        holdings: Holdings | None = context["holdings"]
        account_dir = root / "accounts" / account_id
        state_path = _state_path(root, account_id)
        state = _load_state(state_path)
        events: list[dict[str, Any]] = []

        if context["market_error"] is not None:
            error = context["market_error"]
            _push(
                events,
                state,
                force=force,
                scope=account_id,
                scope_field="account_id",
                event_type="DATA_MISSING",
                as_of=stamp,
                message=f"{error.code}: {error.message}",
            )
        if context["holdings_error"] is not None:
            error = context["holdings_error"]
            _push(
                events,
                state,
                force=force,
                scope=account_id,
                scope_field="account_id",
                event_type=_holdings_event_type(error),
                as_of=stamp,
                message=f"{error.code}: {error.message}",
            )

        latest = _latest_plan(account_dir)
        plan = None
        plan_dir = None
        if latest:
            plan_dir, plan = latest

        if market is not None and holdings is not None and _is_signal_day(
            account.schedule,
            stamp,
            events,
            state,
            force=force,
            scope=account_id,
            scope_field="account_id",
        ):
            try:
                bundle = build_account_plan(root, account_id, stamp, source=source, force=True)
                plan = bundle.plan
                plan_dir = bundle.plan_dir
                _push(
                    events,
                    state,
                    force=force,
                    scope=account_id,
                    scope_field="account_id",
                    event_type="PLAN_DUE",
                    as_of=stamp,
                    message=(
                        f"个人调仓计划：{plan['signal_date']} → {plan['effective_date']}"
                        f"（信号 {plan['signal_hash']}）"
                    ),
                    payload={
                        "plan_dir": str(plan_dir),
                        "signal_dir": str(bundle.signal_dir),
                        "plan_hash": plan["plan_hash"],
                        "signal_hash": plan["signal_hash"],
                        "strategy_hash": plan["strategy_hash"],
                        "targets": plan["targets"],
                        "orders": plan["orders"],
                        "shortfalls": plan["shortfalls"],
                        "max_abs_drift": plan["max_abs_drift"],
                        "warnings": plan["warnings"],
                    },
                )
            except InvVolError as exc:
                _push(
                    events,
                    state,
                    force=force,
                    scope=account_id,
                    scope_field="account_id",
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
                            scope=account_id,
                            scope_field="account_id",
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
                        scope=account_id,
                        scope_field="account_id",
                        event_type=_holdings_event_type(exc),
                        as_of=stamp,
                        message=f"{exc.code}: {exc.message}",
                    )

        report_dir = account_dir / "reports"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"run-due-{stamp.strftime('%Y-%m-%d')}.md"
        report_path.write_text(_render_markdown(account_id, stamp, events, source), encoding="utf-8")
        _save_state(state_path, state)
        results.append({
            "account_id": account_id,
            "as_of": stamp.strftime("%Y-%m-%d"),
            "source": source,
            "events": events,
            "report": str(report_path),
        })
    return results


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
            "signals": [],
            "accounts": [],
        }
    contexts = _load_contexts(root, account_ids, stamp, source)
    return {
        "as_of": stamp.strftime("%Y-%m-%d"),
        "status": "ok",
        "signals": _strategy_events(root, contexts, stamp, force=force),
        "accounts": _account_events(root, contexts, stamp, force=force),
    }
