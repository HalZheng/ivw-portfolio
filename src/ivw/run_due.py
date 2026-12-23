"""Scheduler-agnostic due checks.

The strategy layer runs first and emits one signal event per strategy, reading
only the strategy config and its market data, with no dependency on any
holdings snapshot or account setting.  The personal layer then turns that
signal into per-account plans and reminders, and values holdings with the
account's own data source.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp, is_session, signal_date
from .config import AccountConfig, StrategySpec, SystemConfig, load_account
from .errors import SYNTHETIC_DATA_WARNING, InvVolError
from .fsutil import atomic_write_text
from .holdings import Holdings, held_assets, holdings_path, load_holdings
from .locks import file_lock
from .planner import latest_plan_dir, load_plan
from .service import (
    MarketSource, build_account_plan, load_market_source, resolve_signal, validate_execution_plan,
)
from .signal import signal_key, signal_root
from .valuation import load_quotes, value_portfolio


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
    atomic_write_text(path, json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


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
    if event_type == "PLAN_DUE" and payload:
        key += ":" + payload["plan_hash"]
    elif event_type == "SIGNAL_DUE" and payload:
        key += ":" + payload["signal_hash"]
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
        return directory, load_plan(directory)
    except InvVolError:
        return None


def _render_markdown(
    scope: str,
    as_of: pd.Timestamp,
    events: list[dict[str, Any]],
    sources: dict[str, str],
) -> str:
    lines = [f"# run-due · {scope} · {as_of.date()}", ""]
    lines.append("- 数据源：" + "｜".join(f"{label}={value}" for label, value in sources.items()))
    lines.append("")
    if "fixture" in sources.values():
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
    if error.code in ("PLAN_STALE", "DATA_STALE"):
        return error.code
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
    root: Path,
    events: list[dict[str, Any]],
    state: dict[str, str],
    *,
    force: bool,
    account: AccountConfig,
    system: SystemConfig,
    signal_source: str,
    stamp: pd.Timestamp,
    plan: dict[str, Any],
    plan_dir: Path,
    holdings: Holdings,
) -> None:
    effective = as_timestamp(plan["effective_date"])
    if holdings.confirmed(plan):
        return
    if stamp == effective:
        try:
            validate_execution_plan(root, account, system, holdings, plan, source=signal_source)
        except InvVolError as exc:
            event_type = _holdings_event_type(exc)
            if event_type == "PLAN_STALE":
                message = (
                    f"{exc.code}: {exc.message}。请核对持仓与信号日数据，确认后运行 "
                    f"`ivw plan --account {account.id} --as-of {plan['signal_date']} --force` "
                    "重建；暂停使用旧清单。"
                )
            else:
                message = f"{exc.code}: {exc.message}。请用 gap 重新核对，暂停使用旧清单。"
            guidance = None
        else:
            event_type = "EXECUTION_DUE"
            message = "今天是执行日；成交后请确认实际余额和持仓，或标记跳过。"
            guidance = plan.get("guidance")
        _push(
            events,
            state,
            force=force,
            scope=account.id,
            scope_field="account_id",
            event_type=event_type,
            as_of=stamp,
            message=message,
            payload={
                "plan_dir": str(plan_dir),
                "guidance": guidance,
                "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
                "effective_date": plan["effective_date"],
            },
        )
    if stamp > effective:
        _push(
            events,
            state,
            force=force,
            scope=account.id,
            scope_field="account_id",
            event_type="HOLDINGS_STALE",
            as_of=stamp,
            message=f"请确认 {plan['effective_date']} 调仓结果，或完整更新现金和持仓。局部更新不代表已执行。",
            payload={
                "plan_dir": str(plan_dir),
                "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
                "effective_date": plan["effective_date"],
            },
        )


def _try_market(
    root: Path,
    system: SystemConfig,
    universe: tuple[str, ...],
    source: str,
    stamp: pd.Timestamp,
) -> tuple[MarketSource | None, InvVolError | None]:
    try:
        return load_market_source(root, system, universe, source, stamp), None
    except InvVolError as exc:
        return None, exc


def _try_holdings(root: Path, account_id: str) -> tuple[Holdings | None, InvVolError | None]:
    try:
        return load_holdings(holdings_path(root, account_id)), None
    except InvVolError as exc:
        return None, exc


def _load_contexts(
    root: Path,
    account_ids: list[str],
    stamp: pd.Timestamp,
    source: str | None,
) -> list[dict[str, Any]]:
    """Load the personal layer of every account.

    ``source`` here is the personal valuation source; the strategy layer
    resolves its own source from the strategy config.
    """
    contexts: list[dict[str, Any]] = []
    for account_id in account_ids:
        account, system, _ = load_account(root, account_id)
        selected_source = source or account.data_source
        holdings, holdings_error = _try_holdings(root, account_id)
        symbols = list(account.universe)
        if holdings is not None:
            symbols.extend(sorted(held_assets(holdings) - set(symbols)))
        market, market_error = _try_market(root, system, tuple(symbols), selected_source, stamp)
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
    source: str | None,
    force: bool,
) -> list[dict[str, Any]]:
    """One event per strategy, resolved from the strategy layer only.

    Grouping uses the strategy key and the strategy's own data source, so
    accounts sharing a preset always share one signal, whatever personal data
    source they configure.
    """
    grouped: dict[str, dict[str, Any]] = {}
    for context in contexts:
        spec: StrategySpec = context["account"].spec
        strategy_source = source or spec.data_source
        key = signal_key(spec, strategy_source)
        grouped.setdefault(key, {
            "spec": spec,
            "source": strategy_source,
            "system": context["system"],
        })

    results: list[dict[str, Any]] = []
    for key, entry in grouped.items():
        spec = entry["spec"]
        strategy_source = entry["source"]
        base = signal_root(root, spec, strategy_source)
        state_path = base / "state.json"
        state = _load_state(state_path)
        events: list[dict[str, Any]] = []
        market, market_error = _try_market(
            root, entry["system"], spec.universe, strategy_source, stamp
        )

        if market is None:
            error: InvVolError = market_error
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
                bundle = resolve_signal(
                    root, spec, entry["system"], stamp, source=strategy_source
                )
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
        atomic_write_text(
            report_path,
            _render_markdown(key, stamp, events, {"信号": strategy_source}),
        )
        _save_state(state_path, state)
        results.append({
            "strategy_key": key,
            "preset": spec.preset,
            "universe": list(spec.universe),
            "source": strategy_source,
            "events": events,
            "report": str(report_path),
        })
    return results


def _account_events(
    root: Path,
    contexts: list[dict[str, Any]],
    stamp: pd.Timestamp,
    *,
    source: str | None,
    force: bool,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for context in contexts:
        account_id: str = context["account_id"]
        account: AccountConfig = context["account"]
        valuation_source: str = context["source"]
        signal_source = source or account.spec.data_source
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
        same_strategy = (plan is not None and plan.get("strategy_hash") == account.spec.strategy_hash
                         and plan.get("source") == signal_source)
        outstanding = (holdings is not None and same_strategy and
                       plan["signal_date"] < str(stamp.date()) and not holdings.confirmed(plan))
        if plan is not None and not same_strategy and plan["effective_date"] != str(stamp.date()):
            plan = None
        if holdings is not None and not outstanding and _is_signal_day(
            account.schedule,
            stamp,
            events,
            state,
            force=force,
            scope=account_id,
            scope_field="account_id",
        ):
            try:
                bundle = build_account_plan(
                    root, account_id, stamp, source=signal_source
                )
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
                        "source": plan["source"],
                        "targets": plan["targets"],
                        "orders": plan["orders"],
                        "mode": plan["mode"],
                        "guidance": plan["guidance"],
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
                root,
                events,
                state,
                force=force,
                account=account,
                system=context["system"],
                signal_source=signal_source,
                stamp=stamp,
                plan=plan,
                plan_dir=plan_dir,
                holdings=holdings,
            )
            effective = as_timestamp(plan["effective_date"])
            if stamp > effective and holdings.confirmed(plan) and market is not None:
                try:
                    current = value_portfolio(holdings, account.universe, market.panel, stamp,
                                              market.actions, load_quotes(account_dir),
                                              source=valuation_source, require_fresh=True)["weights"]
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

        report_path = account_dir / "reports" / f"run-due-{stamp.strftime('%Y-%m-%d')}.md"
        atomic_write_text(
            report_path,
            _render_markdown(
                account_id,
                stamp,
                events,
                {"信号": signal_source, "估值": valuation_source},
            ),
        )
        _save_state(state_path, state)
        results.append({
            "account_id": account_id,
            "as_of": stamp.strftime("%Y-%m-%d"),
            "signal_source": signal_source,
            "source": valuation_source,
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
    """Emit due reminders for the strategy layer and then for every account.

    ``source`` overrides both layers; without it the strategy layer uses the
    strategy config's ``data_source`` and the personal layer the account's.
    """
    stamp = as_timestamp(as_of)
    if not is_session(stamp):
        return {
            "as_of": stamp.strftime("%Y-%m-%d"),
            "status": "not_session",
            "signals": [],
            "accounts": [],
        }
    lock_path = Path(root) / "out" / ".run_due.lock"
    with file_lock(
        lock_path,
        busy_code="RUN_DUE_BUSY",
        busy_message="another run-due or notify run is in progress",
    ):
        contexts = _load_contexts(root, account_ids, stamp, source)
        return {
            "as_of": stamp.strftime("%Y-%m-%d"),
            "status": "ok",
            "signals": _strategy_events(root, contexts, stamp, source=source, force=force),
            "accounts": _account_events(root, contexts, stamp, source=source, force=force),
        }
