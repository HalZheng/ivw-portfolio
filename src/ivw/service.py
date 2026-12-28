"""Orchestration for the two layers: strategy signals and personal plans."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .calendar import (
    as_timestamp,
    calendar_status,
    effective_date,
    is_session,
    latest_signal_date,
    require_market_closed,
    shanghai_now,
    shanghai_today,
    signal_date,
)
from .config import (
    BOND_STRATEGIES,
    AccountConfig,
    StrategySpec,
    SystemConfig,
    load_account,
    load_assets,
    load_strategy_spec,
    load_system,
)
from .data import load_actions, load_panel, market_fingerprint
from .errors import SYNTHETIC_DATA_WARNING, InvVolError, fail
from .holdings import (
    Holdings,
    held_assets,
    holdings_hash,
    holdings_path,
    load_holdings,
    snapshot_date,
)
from .market import (
    check_data,
    inspect_seed_actions,
    load_snapshot,
    read_action_seed,
    read_actions,
    read_bars,
    sync_bars,
    write_snapshot,
)
from .observe import CANDIDATES, observe
from .planner import build_plan, load_plan, write_plan
from .rebalance import rebalance
from .signal import (
    STRATEGY_ALGORITHM_VERSION,
    Signal,
    build_signal,
    load_signal,
    signal_dir,
    signal_to_dict,
    verify_signal,
    write_signal,
)
from .valuation import load_quotes, value_portfolio


@dataclass(frozen=True)
class MarketSource:
    panel: pd.DataFrame
    actions: pd.DataFrame
    fingerprint: str


@dataclass(frozen=True)
class SignalBundle:
    spec: StrategySpec
    system: SystemConfig
    signal: Signal
    signal_dir: Path
    actions: pd.DataFrame


@dataclass(frozen=True)
class PlanBundle:
    account: AccountConfig
    system: SystemConfig
    plan: dict
    plan_dir: Path
    holdings: Holdings
    signal: Signal
    signal_dir: Path


def load_market_source(
    root: Path,
    system: SystemConfig,
    universe: tuple[str, ...] | list[str],
    source: str,
    as_of: pd.Timestamp,
) -> MarketSource:
    symbols = list(universe)
    if source == "fixture":
        panel_path = root / system.panel
        panel = load_panel(panel_path)
        actions = load_actions(root / system.actions)
        return MarketSource(
            panel=panel,
            actions=actions,
            fingerprint=market_fingerprint(panel, actions, as_of, symbols),
        )
    if source == "snapshot":
        panel, actions, meta = load_snapshot(root / system.snapshot_dir)
        missing = [symbol for symbol in symbols if symbol not in panel.columns]
        if missing:
            fail("DATA_MISSING", f"snapshot missing symbols: {', '.join(missing)}")
        return MarketSource(
            panel=panel,
            actions=actions,
            fingerprint=market_fingerprint(panel, actions, as_of, symbols),
        )
    if source == "db":
        db_path = root / system.db
        panel = read_bars(db_path, symbols, end=as_of)
        missing = [symbol for symbol in symbols
                   if symbol not in panel.columns or panel[symbol].dropna().empty]
        if missing:
            fail("DATA_MISSING", f"database missing symbols: {', '.join(missing)}")
        actions = read_actions(db_path, symbols)
        fingerprint = market_fingerprint(panel, actions, as_of, symbols)
        return MarketSource(panel=panel, actions=actions, fingerprint=fingerprint)
    fail("CONFIG_INVALID", f"unknown data source: {source}")


def resolve_signal(
    root: Path,
    spec: StrategySpec,
    system: SystemConfig,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> SignalBundle:
    """Return the signal for ``as_of``, reusing a matching artifact on disk.

    The signal layer reads market data only, from the strategy config's
    ``data_source`` unless ``source`` overrides it.  An existing artifact is
    reused when strategy and data fingerprints match; otherwise it is rebuilt,
    because a signal is fully determined by those two inputs.
    """
    stamp = as_timestamp(as_of)
    selected = source or spec.data_source
    day = signal_date(spec.schedule, stamp)
    if selected != "fixture":
        require_market_closed(day)
    market = load_market_source(root, system, spec.universe, selected, day)
    directory = signal_dir(root, spec, selected, day)
    if directory.exists() and not force:
        try:
            existing = load_signal(directory)
            verify_signal(existing)
        except InvVolError:
            existing = None
        if (
            existing is not None
            and existing.preset == spec.preset
            and existing.strategy_hash == spec.strategy_hash
            and existing.signal_date == day
            and existing.effective_date == effective_date(spec.schedule, day)
            and existing.data_hash == market.fingerprint
            and existing.source == selected
            and existing.algorithm_version == STRATEGY_ALGORITHM_VERSION
        ):
            return SignalBundle(spec, system, existing, directory, market.actions)
    signal = build_signal(
        spec,
        market.panel.loc[:stamp],
        market.actions,
        stamp,
        source=selected,
        data_hash=market.fingerprint,
    )
    write_signal(directory, signal)
    return SignalBundle(spec, system, signal, directory, market.actions)


def build_strategy_signal(
    root: Path,
    preset: str,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> SignalBundle:
    """Build a signal from one strategy config, without any account or holdings."""
    system = load_system(root)
    spec = load_strategy_spec(root, preset)
    return resolve_signal(root, spec, system, as_of, source=source, force=force)


def account_gap(root, account_id, as_of, *, source=None, change=0., mode="both",
                sell_threshold=None):
    account, system, _ = load_account(root, account_id)
    stamp = as_timestamp(as_of)
    path = holdings_path(root, account_id)
    holdings = load_holdings(path)
    selected = source or account.data_source
    outside = sorted(held_assets(holdings) - set(account.universe))
    market = load_market_source(root, system, [*account.universe, *outside], selected, stamp)
    view = value_portfolio(holdings, account.universe, market.panel, stamp,
                           market.actions, load_quotes(path.parent), source=selected, allow_empty=change > 0)
    signal_day = latest_signal_date(account.schedule, view["market_date"])
    signal_source = source or account.spec.data_source
    directory = signal_dir(root, account.spec, signal_source, signal_day)
    signal = None
    if (directory / "signal.json").exists():
        try:
            candidate = load_signal(directory)
            verify_signal(candidate)
        except InvVolError:
            candidate = None
        expected_data_hash = market_fingerprint(
            market.panel, market.actions, signal_day, account.spec.universe
        )
        if (
            candidate is not None
            and candidate.preset == account.spec.preset
            and candidate.strategy_hash == account.spec.strategy_hash
            and candidate.source == signal_source
            and candidate.signal_date == signal_day
            and candidate.effective_date == effective_date(account.schedule, signal_day)
            and candidate.data_hash == expected_data_hash
            and candidate.algorithm_version == STRATEGY_ALGORITHM_VERSION
        ):
            signal = candidate
    if signal is None:
        signal = resolve_signal(root, account.spec, system, signal_day, source=signal_source).signal
    targets = {**signal.targets, **{symbol: 0.0 for symbol in view.get("outside", [])}}
    result = rebalance(
        view,
        targets,
        lot=account.execution.lot,
        min_trade=account.execution.min_trade,
        max_order_pct=account.execution.max_order_pct,
        min_cash_ratio=account.strategy.min_cash_ratio,
        execution_buffer=account.strategy.execution_buffer,
        fee_bps=account.fees.bps,
        fee_minimum=account.fees.minimum,
        preferences=account.preferences,
        change=change,
        direction=mode,
        include_buy_now=True,
        sell_threshold=sell_threshold,
    )
    result.update(account=account_id, signal_date=str(signal_day.date()), signal_hash=signal.signal_hash,
                  as_of=str(stamp.date()), valuation=view, holdings_hash=holdings_hash(holdings),
                  signal_source=signal.source, valuation_source=selected)
    if "fixture" in (signal.source, selected):
        result["warnings"].append(SYNTHETIC_DATA_WARNING)
    return result


def _valued_plan(root: Path, account: AccountConfig, holdings: Holdings, signal: Signal,
                 actions: pd.DataFrame, system: SystemConfig) -> dict:
    day = signal.signal_date
    if holdings.as_of > day:
        fail(
            "HOLDINGS_AFTER_SIGNAL",
            f"holdings snapshot {holdings.as_of.date()} is after signal date "
            f"{day.date()}; use gap for current holdings, or plan for a later signal date",
        )
    outside = sorted(held_assets(holdings) - set(account.universe))
    frozen_prices = dict(signal.prices)
    valuation_actions = actions
    if outside:
        try:
            market = load_market_source(root, system, [*account.universe, *outside],
                                        signal.source, day)
        except InvVolError as exc:
            hint = "；请先同步并用 --account 生成包含当前持仓的快照" if exc.code == "DATA_MISSING" else ""
            fail(exc.code, f"资产池外持仓 {', '.join(outside)} 的行情不可用：{exc.message}{hint}")
        for symbol in outside:
            if (symbol not in market.panel.columns or day not in market.panel.index
                    or pd.isna(market.panel.at[day, symbol])):
                fail("DATA_MISSING_SIGNAL", f"signal-day close missing for held symbol {symbol}")
            frozen_prices[symbol] = float(market.panel.at[day, symbol])
        valuation_actions = market.actions
    # Monthly planning uses frozen signal prices, including for the ETF proxy.
    frozen = pd.DataFrame([frozen_prices], index=[day])
    quotes = load_quotes(holdings_path(root, account.id).parent)
    view = value_portfolio(holdings, account.universe, frozen, day, valuation_actions, quotes,
                           source=signal.source, require_fresh=True)
    return build_plan(account, holdings, signal, holdings_hash=holdings_hash(holdings), view=view)


def validate_execution_plan(root: Path, account: AccountConfig, system: SystemConfig,
                            holdings: Holdings, plan: dict, *, source: str) -> None:
    """Recheck signal-day inputs without rewriting the published signal or plan."""
    if plan.get("holdings_hash") != holdings_hash(holdings):
        fail("PLAN_STALE", "持仓快照已变化")
    if (plan.get("execution_hash") != account.execution_hash
            or plan.get("strategy_hash") != account.spec.strategy_hash or plan.get("source") != source):
        fail("PLAN_STALE", "策略、信号源或个人执行配置已变化")
    day = as_timestamp(plan["signal_date"])
    market = load_market_source(root, system, account.universe, source, day)
    # Recompute from signal-day inputs only: later closes or actions do not
    # change the fingerprint, while edits through the signal date still do.
    signal = build_signal(account.spec, market.panel.loc[:day], market.actions, day,
                          source=source, data_hash=market.fingerprint)
    candidate = _valued_plan(root, account, holdings, signal, market.actions, system)
    if candidate["plan_hash"] != plan["plan_hash"]:
        fail("PLAN_STALE", "信号日行情、产品报价、估值或计划内容已变化")


def build_account_plan(
    root: Path,
    account_id: str,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> PlanBundle:
    """Turn the account's strategy signal plus its holdings into orders.

    The signal comes from the strategy config the account is bound to, so the
    account's own ``data_source`` never changes the target weights it receives.
    """
    account, system, _ = load_account(root, account_id)
    stamp = as_timestamp(as_of)
    signal_bundle = resolve_signal(
        root, account.spec, system, stamp, source=source, force=force
    )
    signal = signal_bundle.signal
    holdings = load_holdings(holdings_path(root, account_id))
    plan = _valued_plan(root, account, holdings, signal, signal_bundle.actions, system)
    plan_dir = root / "accounts" / account_id / "plans" / signal.signal_date.strftime("%Y-%m-%d")
    if plan_dir.exists() and not force:
        existing = load_plan(plan_dir)
        unchanged = (
            existing.get("holdings_hash") == plan["holdings_hash"]
            and existing.get("signal_hash") == signal.signal_hash
            and existing.get("execution_hash") == account.execution_hash
            and existing.get("plan_hash") == plan["plan_hash"]
        )
        if unchanged:
            return PlanBundle(
                account, system, existing, plan_dir, holdings, signal, signal_bundle.signal_dir
            )
        fail(
            "PLAN_STALE",
            "an existing plan was generated from different holdings, signal, execution settings or "
            "valuation; rerun `ivw plan --account "
            f"{account_id} --as-of {signal.signal_date.strftime('%Y-%m-%d')} --force`",
        )
    write_plan(plan_dir, plan, account)
    return PlanBundle(account, system, plan, plan_dir, holdings, signal, signal_bundle.signal_dir)


def signal_payload(bundle: SignalBundle) -> dict:
    """Serialize the full signal artifact plus its directory for CLI stdout."""
    return {**signal_to_dict(bundle.signal), "signal_dir": str(bundle.signal_dir)}


def plan_payload(bundle: PlanBundle) -> dict:
    """Serialize the full plan document plus bundle directories for CLI stdout."""
    payload = {"account": bundle.account.id, **bundle.plan}
    payload["plan_dir"] = str(bundle.plan_dir)
    payload["signal_dir"] = str(bundle.signal_dir)
    return payload


def list_accounts(root: str | Path) -> list[str]:
    accounts = Path(root) / "accounts"
    if not accounts.is_dir():
        fail("CONFIG_INVALID", f"accounts directory not found: {accounts}")
    return sorted(
        path.name for path in accounts.iterdir()
        if path.is_dir() and (path / "account.yaml").exists()
    )


def resolve_market_scope(
    root: Path,
    *,
    account_id: str | None = None,
    preset: str | None = None,
):
    if preset:
        return load_strategy_spec(root, preset), load_system(root)
    account, system, _assets = load_account(root, account_id)
    return account, system


def collect_market_symbols(
    root: Path,
    *,
    account_id: str | None,
    preset: str | None,
    universe,
) -> tuple[str, ...]:
    symbols = list(universe)
    if preset:
        return tuple(symbols)
    path = holdings_path(root, account_id)
    if path.exists():
        symbols.extend(sorted(held_assets(load_holdings(path)) - set(symbols)))
    return tuple(symbols)


def sync_market_data(
    root: Path,
    system: SystemConfig,
    symbols,
    *,
    start: str,
    end: str,
    no_verify: bool = False,
    strict: bool = False,
) -> dict:
    """Build the single sync_bars argument set shared by data sync and ops."""
    exchanges = {symbol: asset.exchange for symbol, asset in load_assets(root).items()}
    seed_path = root / system.seed_actions
    seed_exists = seed_path.exists()
    action_rows = read_action_seed(seed_path) if seed_exists else None
    report = sync_bars(
        root / system.db,
        symbols,
        start,
        end,
        verify=not no_verify,
        strict=strict or system.strict_verify,
        exchanges=exchanges,
        action_rows=action_rows,
        replace_actions=seed_exists,
    )
    report["actions_imported"] = len(action_rows or [])
    notice = inspect_seed_actions(seed_path)
    if notice["level"] != "OK":
        report["warnings"].append(f"{notice['code']}: {notice['message']}")
    return report


def data_sync(
    root: str | Path,
    *,
    account_id: str | None = None,
    preset: str | None = None,
    start: str | None = None,
    end: str | None = None,
    no_verify: bool = False,
    strict: bool = False,
) -> dict:
    base = Path(root)
    account, system = resolve_market_scope(base, account_id=account_id, preset=preset)
    symbols = collect_market_symbols(
        base, account_id=account_id, preset=preset, universe=account.universe
    )
    report = sync_market_data(
        base,
        system,
        symbols,
        start=start or system.history_start,
        end=end or shanghai_today().isoformat(),
        no_verify=no_verify,
        strict=strict,
    )
    report["db"] = str(base / system.db)
    return report


def write_market_snapshot(
    root: Path,
    system: SystemConfig,
    symbols,
    as_of: str,
    *,
    sessions: int,
    allow_missing: bool = False,
    rebuild: bool = False,
) -> dict:
    return write_snapshot(
        root / system.db,
        root / system.snapshot_dir,
        symbols,
        as_of,
        sessions=sessions,
        seed_actions=root / system.seed_actions,
        allow_missing=allow_missing,
        rebuild=rebuild,
    )


def data_snapshot(
    root: str | Path,
    *,
    account_id: str | None = None,
    preset: str | None = None,
    as_of: str,
    sessions: int | None = None,
    allow_missing: bool = False,
    rebuild: bool = False,
) -> dict:
    base = Path(root)
    account, system = resolve_market_scope(base, account_id=account_id, preset=preset)
    symbols = collect_market_symbols(
        base, account_id=account_id, preset=preset, universe=account.universe
    )
    default_sessions = system.snapshot_sessions
    if account.strategy.type in BOND_STRATEGIES:
        default_sessions = max(default_sessions, 500)
    meta = write_market_snapshot(
        base,
        system,
        symbols,
        as_of,
        sessions=sessions or default_sessions,
        allow_missing=allow_missing,
        rebuild=rebuild,
    )
    output = dict(meta)
    output["action_check"] = inspect_seed_actions(base / system.seed_actions)
    return output


def data_check(
    root: str | Path,
    *,
    account_id: str | None = None,
    preset: str | None = None,
    as_of: str,
) -> list[dict]:
    base = Path(root)
    account, system = resolve_market_scope(base, account_id=account_id, preset=preset)
    symbols = collect_market_symbols(
        base, account_id=account_id, preset=preset, universe=account.universe
    )
    return check_data(
        base / system.db, symbols, as_of, seed_actions=base / system.seed_actions
    )


BLOCKING_NOTIFY_EVENTS = {
    "DATA_MISSING", "DATA_STALE", "HOLDINGS_MISSING", "HOLDINGS_INVALID", "PLAN_STALE",
}


def notify_result_failed(item: dict) -> bool:
    """Blocked reminders are failures unless they are an intentional fixture guard."""
    status = item.get("status")
    if status == "failed":
        return True
    if status == "blocked":
        return item.get("error_code") != "SYNTHETIC_DATA"
    return False


def _attach_delivery_failure_alert(
    root: Path,
    account_id: str,
    as_of: str | pd.Timestamp | None,
    result: dict,
    *,
    dry_run: bool,
    test: bool = False,
) -> dict:
    """Alert on primary-channel delivery failures; never recurses."""
    if test or result.get("status") != "failed" or result.get("error_code") == "NOTIFY_BUSY":
        return result
    from .notify import send_delivery_failure_alert

    try:
        result["failure_alert"] = send_delivery_failure_alert(
            root, account_id, as_of,
            event_type=str(result.get("event_type") or "UNKNOWN"),
            error_code=str(result.get("error_code") or "NOTIFY_FAILED"),
            error=str(result.get("error") or ""),
            dry_run=dry_run,
        )
    except InvVolError as exc:
        result["failure_alert"] = {
            "status": "failed", "error_code": exc.code, "error": exc.message,
            "recursion_guarded": True,
        }
    return result


def notify_accounts(
    root: Path,
    accounts: list[str],
    as_of: str | None,
    *,
    source: str | None = None,
    dry_run: bool = False,
    test: bool = False,
) -> list[dict]:
    # Imported lazily: notify and run_due both depend on this module.
    from .notify import notify_account, send_alert
    from .run_due import run_due

    due_accounts: dict[str, list[dict]] = {}
    if not test:
        # force=True keeps today's blocking events visible on retries too; run_due's
        # own dedupe is for event logging, while notify needs the current status.
        due = run_due(root, accounts, as_of, source=source, force=True)
        if due.get("status") == "ok":
            due_accounts = {
                item["account_id"]: item.get("events", [])
                for item in due.get("accounts", [])
            }
    results: list[dict] = []
    for account_id in accounts:
        try:
            result = notify_account(
                root,
                account_id,
                as_of,
                source=source,
                dry_run=dry_run,
                test=test,
            )
        except InvVolError as exc:
            result = {
                "account_id": account_id,
                "status": "failed",
                "error_code": exc.code,
                "error": exc.message,
            }
        blocking = next(
            (event for event in due_accounts.get(account_id, [])
             if event.get("event_type") in BLOCKING_NOTIFY_EVENTS),
            None,
        )
        if blocking and result.get("status") in {"no_plan", "expired", "not_due"}:
            result.pop("reason", None)
            result.update(
                status="blocked",
                error_code=blocking["event_type"],
                error=blocking.get("message"),
            )
        if (
            not test
            and result.get("status") == "blocked"
            and result.get("error_code") != "SYNTHETIC_DATA"
        ):
            try:
                result["alert"] = send_alert(
                    root,
                    account_id,
                    as_of,
                    error_code=str(result.get("error_code") or "BLOCKED"),
                    error=str(result.get("error") or ""),
                    dry_run=dry_run,
                )
            except InvVolError as exc:
                result["alert"] = {
                    "status": "failed",
                    "error_code": exc.code,
                    "error": exc.message,
                }
        _attach_delivery_failure_alert(root, account_id, as_of, result, dry_run=dry_run, test=test)
        results.append(result)
    return results


def morning_accounts(
    root: Path,
    accounts: list[str],
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    dry_run: bool = False,
) -> list[dict]:
    """Push the execution-day 09:00 checklist for each configured account."""
    from .notify import morning_account

    results: list[dict] = []
    for account_id in accounts:
        try:
            result = morning_account(
                root, account_id, as_of, source=source, dry_run=dry_run
            )
        except InvVolError as exc:
            result = {
                "account_id": account_id,
                "status": "failed",
                "error_code": exc.code,
                "error": exc.message,
            }
        _attach_delivery_failure_alert(root, account_id, as_of, result, dry_run=dry_run)
        results.append(result)
    return results


def _chat_deliveries(
    base: Path,
    accounts: list[str],
    stamp: pd.Timestamp,
    *,
    source: str | None,
    force: bool,
) -> list[dict]:
    """Render due messages without delivery, deduped by run_due event keys."""
    from .notify import notify_account
    from .run_due import run_due

    due = run_due(base, accounts, stamp, source=source, force=force)
    events_by_account = {
        item["account_id"]: item.get("events", []) for item in due.get("accounts", [])
    }
    deliveries: list[dict] = []
    for account_id in accounts:
        events = events_by_account.get(account_id, [])
        if not events:
            deliveries.append({"account_id": account_id, "status": "no_action", "events": []})
            continue
        types = [str(event.get("event_type")) for event in events]
        plan_event = next(
            (event for event in events if event.get("event_type") == "PLAN_DUE"), None,
        )
        if plan_event is not None:
            try:
                rendered = notify_account(
                    base, account_id, stamp, source=source, dry_run=True,
                )
            except InvVolError as exc:
                rendered = {
                    "account_id": account_id,
                    "status": "failed",
                    "error_code": exc.code,
                    "error": exc.message,
                }
            rendered["event_types"] = types
            deliveries.append(rendered)
            continue
        label = load_account(base, account_id)[0].label
        primary = events[0]
        deliveries.append({
            "account_id": account_id,
            "status": "action_required",
            "event_types": types,
            "title": f"{label} · {primary.get('event_type')}",
            "message": "\n".join(str(event.get("message") or "") for event in events),
            "events": events,
        })
    return deliveries


def run_ops(
    root: str | Path,
    *,
    as_of: str,
    account: str | None = None,
    start: str | None = None,
    sessions: int | None = None,
    source: str | None = None,
    allow_missing: bool = False,
    no_verify: bool = False,
    strict: bool = False,
    skip_data: bool = False,
    skip_notify: bool = False,
    observe_all: bool = False,
    dry_run: bool = False,
    deliver: str | None = None,
    code_policy: str = "auto",
    force: bool = False,
) -> tuple[dict, bool]:
    """Scheduled one-stop workflow: preflight -> sync -> check -> snapshot -> deliver.

    Non-trading days return ``status: "not_session"`` with ``failed=False`` before
    any network or filesystem work. ``deliver`` selects ``push`` (notify channel),
    ``chat`` (rendered message without delivery, deduped by run_due event keys) or
    ``none`` (same as ``--skip-notify``). Preflight blocks (code/seed/market/quotes)
    stop before computing signals or sending anything.
    """
    from . import preflight as preflight_module

    base = Path(root).resolve()
    stamp = snapshot_date(as_of)
    if observe_all:
        today = shanghai_now().date().isoformat()
        if stamp != today:
            fail(
                "CONFIG_INVALID",
                f"ops --observe is real-time only: --as-of must be today ({today}), got {stamp}",
            )
    if account:
        accounts = [account]
    else:
        accounts = list_accounts(base)
        if len(accounts) > 1:
            # The tracked demo account is for offline drills; skip it for every
            # delivery mode once any real account exists.
            accounts = [item for item in accounts if item != "demo"]
    loaded = [(load_account(base, account_id), account_id) for account_id in accounts]
    result: dict = {
        "as_of": stamp,
        "status": "ok",
        "accounts": accounts,
        "calendar": calendar_status(),
    }
    if not is_session(stamp):
        result["status"] = "not_session"
        result["data"] = {"skipped": True, "reason": "not_session"}
        return result, False
    deliver_mode = deliver or ("none" if skip_notify else "push")
    if deliver_mode == "none":
        skip_notify = True
    elif deliver_mode == "push":
        skip_notify = False
    effective_sources = {source or cfg.spec.data_source for (cfg, _, _), _ in loaded}
    real_source = any(item != "fixture" for item in effective_sources)
    if real_source:
        require_market_closed(stamp)
    preflight_report: dict = {"status": "ok", "checks": [], "freshness": {}, "actions": []}

    def _finish_blocked(code: str, message: str) -> tuple[dict, bool]:
        preflight_report["status"] = "blocked"
        preflight_report["blocked_code"] = code
        preflight_report["blocked_message"] = message
        result["status"] = "blocked"
        result["blocked_code"] = code
        result["blocked_message"] = message
        result["preflight"] = preflight_report
        return result, True

    def _strategy_hashes() -> dict[str, str]:
        names = {cfg.preset for (cfg, _, _), _ in loaded}
        output: dict[str, str] = {}
        for name in sorted(names):
            try:
                value = getattr(load_strategy_spec(base, name), "strategy_hash", None)
            except InvVolError:
                value = None
            if value:
                output[name] = value
        return output

    code_result = preflight_module.check_git_code(
        base,
        policy=code_policy,
        strategy_hashes=_strategy_hashes(),
        reload_hashes=_strategy_hashes,
    )
    preflight_report["checks"].append(code_result["check"])
    preflight_report["freshness"].update(code_result["freshness"])
    if code_result["updated"]:
        preflight_report["actions"].append("code_updated")
        loaded = [(load_account(base, account_id), account_id) for account_id in accounts]
    if code_result["check"]["level"] == "ERROR":
        return _finish_blocked(
            str(code_result["check"]["code"]), str(code_result["check"]["message"]),
        )

    if not skip_data:
        _, system, _ = loaded[0][0]
        symbols: list[str] = []
        has_bond = False
        for (account_cfg, _, _), account_id in loaded:
            has_bond = has_bond or account_cfg.strategy.type in BOND_STRATEGIES
            for symbol in account_cfg.universe:
                if symbol not in symbols:
                    symbols.append(symbol)
            path = holdings_path(base, account_id)
            if path.exists():
                try:
                    held = held_assets(load_holdings(path))
                except InvVolError:
                    held = set()
                for symbol in sorted(held - set(symbols)):
                    symbols.append(symbol)
        if observe_all:
            # Forward observations cover every candidate preset, so the snapshot
            # must carry each candidate universe even when no account uses it.
            for preset in CANDIDATES:
                for symbol in load_strategy_spec(base, preset).universe:
                    if symbol not in symbols:
                        symbols.append(symbol)
        if real_source:
            seed_result = preflight_module.run_seed_check(
                base, system, symbols, shanghai_today().isoformat(), repair=True, source=None,
            )
            preflight_report["checks"].append(seed_result["check"])
            preflight_report["freshness"].update(seed_result["freshness"])
            if seed_result.get("summary") and seed_result["summary"].get("written"):
                preflight_report["actions"].append("seed_merged")
            if seed_result["check"]["level"] == "ERROR":
                return _finish_blocked(
                    str(seed_result["check"]["code"]), str(seed_result["check"]["message"]),
                )
        sync_report = sync_market_data(
            base,
            system,
            symbols,
            start=start or system.history_start,
            end=stamp,
            no_verify=no_verify,
            strict=strict,
        )
        checks = check_data(
            base / system.db, symbols, stamp, seed_actions=base / system.seed_actions
        )
        errors = [item for item in checks if item.get("level") == "ERROR"]
        if errors:
            fail(
                errors[0].get("code", "DATA_INVALID"),
                errors[0].get("message", "data check failed"),
            )
        default_sessions = system.snapshot_sessions
        if has_bond:
            default_sessions = max(default_sessions, 500)
        meta = write_market_snapshot(
            base,
            system,
            symbols,
            stamp,
            sessions=sessions or default_sessions,
            allow_missing=allow_missing,
        )
        result["data"] = {
            "symbols": symbols,
            "sync": sync_report,
            "checks": checks,
            "snapshot": meta,
        }
        assessed = preflight_module.assess_market_data(
            base, system, symbols, stamp,
            required_sessions=sessions or default_sessions,
            checks=checks, snapshot_meta=meta,
        )
        if real_source:
            preflight_report["checks"].append(assessed["check"])
            preflight_report["freshness"].update(assessed["freshness"])
            if assessed["check"]["level"] == "ERROR":
                return _finish_blocked(
                    str(assessed["check"]["code"]), str(assessed["check"]["message"]),
                )
        if real_source:
            quotes_result = preflight_module.run_quotes_check(
                base, [cfg for (cfg, _, _), _ in loaded], stamp, repair=True,
            )
            preflight_report["checks"].append(quotes_result["check"])
            preflight_report["freshness"].update(quotes_result["freshness"])
            if quotes_result["check"]["level"] == "ERROR":
                return _finish_blocked(
                    str(quotes_result["check"]["code"]), str(quotes_result["check"]["message"]),
                )
            if quotes_result.get("refreshed"):
                preflight_report["actions"].append("quotes_synced")
    else:
        result["data"] = {"skipped": True}

    if observe_all:
        now = shanghai_now()
        result["observe"] = {preset: observe(base, preset, now) for preset in CANDIDATES}

    errors = [item for item in preflight_report["checks"] if item.get("level") == "ERROR"]
    warnings = [item for item in preflight_report["checks"] if item.get("level") == "WARN"]
    preflight_report["status"] = "blocked" if errors else ("warnings" if warnings else "ok")
    result["preflight"] = preflight_report

    failed = False
    if not skip_notify and deliver_mode == "chat":
        deliveries = _chat_deliveries(base, accounts, stamp, source=source, force=force)
        result["delivery"] = {"mode": "chat", "accounts": deliveries}
        failed = any(notify_result_failed(item) for item in deliveries)
    elif not skip_notify:
        results = notify_accounts(
            base,
            accounts,
            stamp,
            source=source,
            dry_run=dry_run,
        )
        result["notify"] = {"dry_run": bool(dry_run), "accounts": results}
        failed = any(notify_result_failed(item) for item in results)
        if account and results and results[0].get("status") == "unconfigured":
            failed = True
    return result, failed
