"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

from .backtest import (
    load_backtest_config,
    load_backtest_data,
    run_backtest,
    with_preset,
    write_backtest_outputs,
)
from .calendar import as_timestamp, calendar_status
from .cashflow import add_flow, list_flows, set_opening, void_flow
from .config import (
    BOND_STRATEGIES, PRESET_ALIASES, SystemConfig, load_account, load_assets,
    load_strategy_spec, load_system,
)
from .data import load_actions, load_panel
from .errors import SYNTHETIC_DATA_WARNING, InvVolError, fail
from .holdings import (
    held_assets,
    historical_holdings,
    holdings_hash,
    holdings_path,
    holdings_to_dict,
    load_holdings,
    replace_holdings,
    restore_holdings,
    snapshot_date,
)
from .market import (
    check_data,
    detect_actions,
    import_actions,
    inspect_seed_actions,
    load_snapshot,
    read_action_seed,
    sync_bars,
    write_snapshot,
)
from .report import account_summary, render_summary, write_report
from .observe import CANDIDATES, COMPARISONS, FEATURED, observe
from .notify import notify_account, send_alert
from .performance import (
    compute_performance,
    refresh_after_write,
    render_performance_text,
    snapshot_timeline,
    write_performance_report,
)
from .run_due import run_due
from .snapshots import write_snapshot as write_personal_snapshot
from .valuation import load_quotes, update_quotes


def _account_paths(root: Path, account_id: str) -> dict[str, Path]:
    base = root / "accounts" / account_id
    return {
        "base": base,
        "holdings": holdings_path(root, account_id),
        "plans": base / "plans",
        "reports": base / "reports",
    }


def _load(root: Path, account_id: str):
    return load_account(root, account_id)


def _all_accounts(root: Path) -> list[str]:
    accounts = root / "accounts"
    if not accounts.is_dir():
        fail("CONFIG_INVALID", f"accounts directory not found: {accounts}")
    return sorted(
        path.name for path in accounts.iterdir()
        if path.is_dir() and (path / "account.yaml").exists()
    )


def _resolve_source(root: Path, account_id: str, requested: str | None) -> str:
    """Personal valuation source: the CLI override or the account default."""
    if requested:
        return requested
    account, _, _ = _load(root, account_id)
    return account.data_source


def _source_requirement(root: Path, system: SystemConfig, source: str) -> tuple[str, bool, str]:
    if source == "fixture":
        path = root / system.panel
        try:
            panel = load_panel(path)
            load_actions(root / system.actions)
        except InvVolError as exc:
            return "panel", False, f"{path} ({exc.code}: {exc.message})"
        return "panel", True, f"{path} ({len(panel)} rows)"
    if source == "snapshot":
        path = root / system.snapshot_dir
        try:
            panel, _actions, _meta = load_snapshot(path)
        except InvVolError as exc:
            return "snapshot", False, f"{path} ({exc.code}: {exc.message})"
        return "snapshot", True, f"{path} ({len(panel)} sessions)"
    path = root / system.db
    return "db", path.exists(), str(path)


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, _, _ = _load(root, args.account)
    path = _account_paths(root, args.account)["holdings"]
    if path.exists():
        print(f"holdings snapshot already exists: {path}")
        return 0
    if args.capital <= 0:
        raise InvVolError("CONFIG_INVALID", "initial capital must be positive")
    event_date = args.date or date.today().isoformat()
    holdings = replace_holdings(path, as_of=event_date, cash=args.capital, positions={})
    print(json.dumps(holdings_to_dict(holdings), ensure_ascii=False, indent=2))
    print(f"initialized {account.id}: cash {holdings.cash:,.2f} on {event_date}")
    return 0


def cmd_signal(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    from .service import build_strategy_signal

    bundle = build_strategy_signal(
        root,
        args.preset,
        args.as_of,
        source=args.source,
        force=args.force,
    )
    signal = bundle.signal
    print(json.dumps({
        "preset": signal.preset,
        "universe": list(signal.universe),
        "signal_date": signal.signal_date.strftime("%Y-%m-%d"),
        "effective_date": signal.effective_date.strftime("%Y-%m-%d"),
        "source": signal.source,
        "targets": signal.targets,
        "prices": signal.prices,
        "volatility_annualized": signal.volatility_annualized,
        "strategy_hash": signal.strategy_hash,
        "data_hash": signal.data_hash,
        "signal_hash": signal.signal_hash,
        "warnings": list(signal.warnings),
        "signal_dir": str(bundle.signal_dir),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    from .service import build_account_plan

    bundle = build_account_plan(
        root,
        args.account,
        args.as_of,
        source=args.source,
        force=args.force,
    )
    plan = bundle.plan
    print(json.dumps({
        "account": bundle.account.id,
        "mode": plan["mode"],
        "guidance": plan["guidance"],
        "valuation": plan["valuation"],
        "signal_date": plan["signal_date"],
        "effective_date": plan["effective_date"],
        "source": plan["source"],
        "preset": plan["preset"],
        "strategy_hash": plan["strategy_hash"],
        "signal_hash": plan["signal_hash"],
        "holdings_as_of": plan["holdings_as_of"],
        "holdings": plan["holdings"],
        "equity": plan["equity"],
        "cash_before": plan["cash_before"],
        "cash_after": plan["cash_after"],
        "targets": plan["targets"],
        "achieved_weights": plan["achieved_weights"],
        "residual_drift": plan["residual_drift"],
        "max_abs_drift": plan["max_abs_drift"],
        "orders": plan["orders"],
        "shortfalls": plan["shortfalls"],
        "warnings": plan["warnings"],
        "plan_dir": str(bundle.plan_dir),
        "signal_dir": str(bundle.signal_dir),
        "plan_hash": plan["plan_hash"],
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_holdings_show(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    _load(root, args.account)
    path = holdings_path(root, args.account)
    holdings = historical_holdings(path, args.snapshot) if args.snapshot else load_holdings(path)
    _print_snapshot(holdings)
    return 0


def _print_snapshot(holdings):
    print(json.dumps({**holdings_to_dict(holdings), "holdings_hash": holdings_hash(holdings)},
                     ensure_ascii=False, indent=2))


def _refresh_after_write(root: Path, account_id: str) -> dict | None:
    """Best-effort live performance refresh; never fails the state-changing command."""
    result = refresh_after_write(root, account_id)
    if result and not result.get("refreshed"):
        print(f"WARN performance report refresh failed: {result.get('error')}", file=sys.stderr)
    return result


def cmd_holdings_write(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    _print_snapshot(write_personal_snapshot(root, args))
    _refresh_after_write(root, args.account)
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    _load(root, args.account)
    path = holdings_path(root, args.account)
    if args.holdings_command == "restore":
        _print_snapshot(restore_holdings(path, args.snapshot))
        _refresh_after_write(root, args.account)
    else:
        records = sorted((path.parent / "history").glob("*.json"), reverse=True)
        print(json.dumps([p.name for p in records], indent=2))
    return 0


def cmd_quotes(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    _load(root, args.account)
    path = holdings_path(root, args.account)
    products = load_holdings(path).products if args.quotes_command == "sync" else {}
    changed = update_quotes(path.parent, snapshot_date(args.date or date.today()),
                            getattr(args, "price", []), products)
    refresh = _refresh_after_write(root, args.account)
    print(json.dumps({"changed": changed, "performance": refresh}, ensure_ascii=False, indent=2))
    return 0


def cmd_gap(args: argparse.Namespace) -> int:
    from .gap import render_amounts
    from .service import account_gap

    result = account_gap(Path(args.root).resolve(), args.account, snapshot_date(args.as_of or date.today()),
                         source=args.source, change=args.cash_change, mode=args.mode)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{args.account} · 目标信号 {result['signal_date']} · 行情 {result['valuation']['market_date']}")
        print(render_amounts(result))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, system, _ = _load(root, args.account)
    holdings = load_holdings(_account_paths(root, args.account)["holdings"])
    from .service import load_market_source

    source = _resolve_source(root, args.account, args.source)
    as_of = as_timestamp(args.as_of) if args.as_of else as_timestamp(date.today().isoformat())
    symbols = list(account.universe)
    symbols.extend(sorted(held_assets(holdings) - set(symbols)))
    market = load_market_source(root, system, symbols, source, as_of)
    summary = account_summary(account, holdings, market.panel, as_of, market.actions,
                              load_quotes(holdings_path(root, args.account).parent), source)
    if source == "fixture":
        summary["warnings"].append(SYNTHETIC_DATA_WARNING)
    print(render_summary(summary))
    write_report(_account_paths(root, args.account)["reports"] / f"{as_of.strftime('%Y-%m-%d')}.md", summary)
    return 0


def cmd_cashflow_add(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    result = add_flow(
        root,
        args.account,
        date_value=args.date,
        amount=args.amount,
        note=args.note or "",
        source=args.source,
        request_id=args.request_id or "",
        expected_hash=args.if_hash,
        also_cash=args.also_cash,
        already_in_cash=args.already_in_cash,
    )
    if not result.get("duplicate"):
        result["performance"] = _refresh_after_write(root, args.account)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_cashflow_list(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    print(json.dumps(list_flows(root, args.account), ensure_ascii=False, indent=2))
    return 0


def cmd_cashflow_void(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    result = void_flow(
        root,
        args.account,
        args.id,
        note=args.note or "",
        expected_hash=args.if_hash,
        also_cash=args.also_cash,
    )
    result["performance"] = _refresh_after_write(root, args.account)
    if result.get("cash_reversed"):
        result["reminder"] = "已把冲正金额反向计入持仓快照现金，请核对实际可用现金"
    else:
        result["reminder"] = (
            "原流水未同步持仓现金；如需校正实际可用现金，请用 ivw holdings update --cash <实际现金>"
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_cashflow_opening(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.date:
        day = snapshot_date(args.date)
    else:
        timeline, _ = snapshot_timeline(root, args.account)
        day = str(timeline[0].as_of.date())
    payload = compute_performance(root, args.account, as_of=day, source=args.source)
    equity = payload["ending_equity"]
    if args.equity is not None and abs(args.equity - equity) > 1.0:
        fail(
            "CASHFLOW_INVALID",
            f"opening equity {args.equity:,.2f} differs from snapshot-reconstructed equity "
            f"{equity:,.2f} on {day}; fix the holdings snapshot or omit --equity",
        )
    result = set_opening(
        root,
        args.account,
        date_value=day,
        equity=equity,
        note=args.note or "",
        expected_hash=args.if_hash,
        force=args.force,
    )
    result["performance"] = _refresh_after_write(root, args.account)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_performance(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    payload = write_performance_report(root, args.account, as_of=args.as_of, source=args.source)
    if args.open:
        import webbrowser
        try:
            webbrowser.open(Path(payload["html_report"]).resolve().as_uri())
        except (OSError, RuntimeError, ValueError):
            pass
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_performance_text(payload))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, system, assets = _load(root, args.account)
    paths = _account_paths(root, args.account)
    signal_source = args.source or account.spec.data_source
    valuation_source = args.source or account.data_source
    holdings_ok = paths["holdings"].exists()
    holdings_detail = str(paths["holdings"])
    if holdings_ok:
        try:
            snapshot = load_holdings(paths["holdings"])
            holdings_detail = (
                f"{paths['holdings']} (as_of {snapshot.as_of.date()}, cash {snapshot.cash:,.2f})"
            )
        except InvVolError as exc:
            holdings_ok = False
            holdings_detail = f"{paths['holdings']} ({exc.code}: {exc.message})"
    required = [
        ("config", True, f"{account.id} / {account.preset}"),
        ("assets", all(symbol in assets for symbol in account.universe), ",".join(account.universe)),
        ("holdings", holdings_ok, holdings_detail),
    ]
    layers = (
        {"data": signal_source}
        if signal_source == valuation_source
        else {"signal": signal_source, "valuation": valuation_source}
    )
    for layer, source in layers.items():
        name, ok, detail = _source_requirement(root, system, source)
        required.append((f"{layer} {name}", ok, detail))
    failed = False
    for name, ok, detail in required:
        print(f"{'OK' if ok else 'ERROR'} {name}: {detail}")
        failed = failed or not ok
    if {signal_source, valuation_source} & {"snapshot", "db"}:
        notice = inspect_seed_actions(root / system.seed_actions)
        if notice["level"] != "OK":
            print(f"WARN {notice['code']}: {notice['message']}")
    status = calendar_status()
    if status["warning"]:
        print(f"WARN CALENDAR_HOLIDAYS: {status['warning']}")
    return 1 if failed else 0


def _market_scope(root: Path, args: argparse.Namespace):
    if args.preset:
        return load_strategy_spec(root, args.preset), load_system(root)
    return _load(root, args.account)[:2]


def _market_symbols(root: Path, args: argparse.Namespace, universe) -> tuple[str, ...]:
    symbols = list(universe)
    if args.preset:
        return tuple(symbols)
    path = holdings_path(root, args.account)
    if path.exists():
        symbols.extend(sorted(held_assets(load_holdings(path)) - set(symbols)))
    return tuple(symbols)


def cmd_data_sync(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, system = _market_scope(root, args)
    exchanges = {symbol: asset.exchange for symbol, asset in load_assets(root).items()}
    start = args.start or system.history_start
    end = args.end or date.today().isoformat()
    seed_path = root / system.seed_actions
    seed_exists = seed_path.exists()
    action_rows = read_action_seed(seed_path) if seed_exists else None
    report = sync_bars(
        root / system.db,
        _market_symbols(root, args, account.universe),
        start,
        end,
        verify=not args.no_verify,
        strict=args.strict or system.strict_verify,
        exchanges=exchanges,
        action_rows=action_rows,
        replace_actions=seed_exists,
    )
    report["actions_imported"] = len(action_rows or [])
    report["db"] = str(root / system.db)
    notice = inspect_seed_actions(root / system.seed_actions)
    if notice["level"] != "OK":
        report["warnings"].append(f"{notice['code']}: {notice['message']}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_data_snapshot(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, system = _market_scope(root, args)
    sessions = system.snapshot_sessions
    if account.strategy.type in BOND_STRATEGIES:
        sessions = max(sessions, 500)
    meta = write_snapshot(
        root / system.db,
        root / system.snapshot_dir,
        _market_symbols(root, args, account.universe),
        args.as_of,
        sessions=args.sessions or sessions,
        seed_actions=root / system.seed_actions,
        allow_missing=args.allow_missing,
        rebuild=args.rebuild,
    )
    output = dict(meta)
    output["action_check"] = inspect_seed_actions(root / system.seed_actions)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_data_check(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, system = _market_scope(root, args)
    checks = check_data(
        root / system.db,
        _market_symbols(root, args, account.universe),
        args.as_of,
        seed_actions=root / system.seed_actions,
    )
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if all(item["level"] != "ERROR" for item in checks) else 1


def cmd_actions_detect(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    account, system, assets = _load(root, args.account)
    exchanges = {symbol: asset.exchange for symbol, asset in assets.items()}
    frame = detect_actions(
        root / system.db,
        account.universe,
        args.start,
        args.end,
        threshold=args.threshold,
        exchanges=exchanges,
    )
    out = Path(args.out) if args.out else root / "data" / "actions" / f"{args.end[:4]}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(out, index=False)
    print(json.dumps({
        "events": len(frame),
        "out": str(out),
        "rows": frame.to_dict(orient="records"),
        "note": "derived from Tencent raw/qfq; review every row against fund announcements before import",
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_actions_import(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    _, system, _ = _load(root, args.account)
    count = import_actions(root / system.db, args.file)
    print(json.dumps({"imported": count, "db": str(root / system.db), "file": args.file}, ensure_ascii=False, indent=2))
    return 0


def cmd_run_due(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.all:
        accounts = _all_accounts(root)
    elif args.account:
        accounts = [args.account]
    else:
        raise InvVolError("CONFIG_INVALID", "use --account or --all")
    result = run_due(root, accounts, args.as_of, source=args.source, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


BLOCKING_NOTIFY_EVENTS = {
    "DATA_MISSING", "DATA_STALE", "HOLDINGS_MISSING", "HOLDINGS_INVALID", "PLAN_STALE",
}


def _notify_accounts(
    root: Path,
    accounts: list[str],
    as_of: str | None,
    *,
    source: str | None = None,
    dry_run: bool = False,
    test: bool = False,
) -> list[dict]:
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
        results.append(result)
    return results


def _notify_result_failed(item: dict) -> bool:
    """Blocked reminders are failures unless they are an intentional fixture guard."""
    status = item.get("status")
    if status == "failed":
        return True
    if status == "blocked":
        return item.get("error_code") != "SYNTHETIC_DATA"
    return False


def cmd_notify(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.all:
        accounts = _all_accounts(root)
    elif args.account:
        accounts = [args.account]
    else:
        raise InvVolError("CONFIG_INVALID", "use --account or --all")
    if not args.test:
        if not args.as_of:
            raise InvVolError("CONFIG_INVALID", "notify requires --as-of (or use --test)")
        try:
            as_timestamp(args.as_of)
        except (TypeError, ValueError):
            raise InvVolError("CONFIG_INVALID", f"invalid --as-of date: {args.as_of}") from None
    results = _notify_accounts(
        root,
        accounts,
        args.as_of,
        source=args.source,
        dry_run=args.dry_run,
        test=args.test,
    )
    print(json.dumps({
        "as_of": args.as_of,
        "dry_run": bool(args.dry_run),
        "test": bool(args.test),
        "accounts": results,
    }, ensure_ascii=False, indent=2))
    failed = any(_notify_result_failed(item) for item in results)
    if args.account and results and results[0].get("status") == "unconfigured":
        failed = True
    return 1 if failed else 0


def cmd_ops(args: argparse.Namespace) -> int:
    """Scheduled one-stop workflow: data update -> snapshot -> notify."""
    root = Path(args.root).resolve()
    as_of = snapshot_date(args.as_of)
    if args.observe:
        import pandas as pd

        today = pd.Timestamp.now(tz="Asia/Shanghai").date().isoformat()
        if as_of != today:
            raise InvVolError(
                "CONFIG_INVALID",
                f"ops --observe is real-time only: --as-of must be today ({today}), got {as_of}",
            )
    if args.account:
        accounts = [args.account]
    else:
        accounts = _all_accounts(root)
    loaded = [(_load(root, account_id), account_id) for account_id in accounts]
    result: dict = {"as_of": as_of, "accounts": accounts, "calendar": calendar_status()}
    if not args.skip_data:
        _, system, _ = loaded[0][0]
        assets = load_assets(root)
        symbols: list[str] = []
        has_bond = False
        for (account, _, _), account_id in loaded:
            has_bond = has_bond or account.strategy.type in BOND_STRATEGIES
            for symbol in account.universe:
                if symbol not in symbols:
                    symbols.append(symbol)
            path = holdings_path(root, account_id)
            if path.exists():
                try:
                    held = held_assets(load_holdings(path))
                except InvVolError:
                    held = set()
                for symbol in sorted(held - set(symbols)):
                    symbols.append(symbol)
        if args.observe:
            # Forward observations cover every candidate preset, so the snapshot
            # must carry each candidate universe even when no account uses it.
            for preset in CANDIDATES:
                for symbol in load_strategy_spec(root, preset).universe:
                    if symbol not in symbols:
                        symbols.append(symbol)
        exchanges = {symbol: asset.exchange for symbol, asset in assets.items()}
        seed_path = root / system.seed_actions
        seed_exists = seed_path.exists()
        action_rows = read_action_seed(seed_path) if seed_exists else None
        sync_report = sync_bars(
            root / system.db,
            symbols,
            args.start or system.history_start,
            as_of,
            verify=not args.no_verify,
            strict=args.strict or system.strict_verify,
            exchanges=exchanges,
            action_rows=action_rows,
            replace_actions=seed_exists,
        )
        sync_report["actions_imported"] = len(action_rows or [])
        notice = inspect_seed_actions(seed_path)
        if notice["level"] != "OK":
            sync_report["warnings"].append(f"{notice['code']}: {notice['message']}")
        checks = check_data(root / system.db, symbols, as_of, seed_actions=seed_path)
        errors = [item for item in checks if item.get("level") == "ERROR"]
        if errors:
            fail(errors[0].get("code", "DATA_INVALID"), errors[0].get("message", "data check failed"))
        sessions = args.sessions or max(system.snapshot_sessions, 500 if has_bond else 0)
        meta = write_snapshot(
            root / system.db,
            root / system.snapshot_dir,
            symbols,
            as_of,
            sessions=sessions,
            seed_actions=seed_path,
            allow_missing=args.allow_missing,
        )
        result["data"] = {
            "symbols": symbols,
            "sync": sync_report,
            "checks": checks,
            "snapshot": meta,
        }
    else:
        result["data"] = {"skipped": True}
    if args.observe:
        import pandas as pd

        now = pd.Timestamp.now(tz="Asia/Shanghai")
        result["observe"] = {preset: observe(root, preset, now) for preset in CANDIDATES}
    failed = False
    if not args.skip_notify:
        results = _notify_accounts(
            root,
            accounts,
            as_of,
            source=args.source,
            dry_run=args.dry_run,
        )
        result["notify"] = {"dry_run": bool(args.dry_run), "accounts": results}
        failed = any(_notify_result_failed(item) for item in results)
        if args.account and results and results[0].get("status") == "unconfigured":
            failed = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if failed else 0


def cmd_observe(args: argparse.Namespace) -> int:
    import pandas as pd

    root = Path(args.root).resolve()
    now = pd.Timestamp.now(tz="Asia/Shanghai")
    if args.all_candidates:
        results = {preset: observe(root, preset, now) for preset in CANDIDATES}
        print(json.dumps({
            "as_of": now.strftime("%Y-%m-%d"),
            "presets": results,
        }, ensure_ascii=False, indent=2))
        return 0
    result = observe(root, args.preset, now)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = root / config_path
    config = load_backtest_config(config_path, apply_preset=not args.preset, root=root)
    if args.preset:
        config = with_preset(config, root, args.preset, target_cash_weight=args.target_cash)
    close, open_, actions, fingerprint, data_warnings = load_backtest_data(config, root)
    if config.end_latest:
        if close.empty:
            raise InvVolError("DATA_MISSING", "cannot resolve end=latest: snapshot has no sessions")
        config = replace(config, end=close.index.max())
    result = run_backtest(config, close, open_, actions, fingerprint, data_warnings)
    out = Path(args.out) if args.out else root / config.out
    if args.preset and not args.out:
        label = args.preset if args.target_cash is None else f"{args.preset}-cash{args.target_cash:g}"
        out = out / label
    if not out.is_absolute():
        out = root / out
    write_backtest_outputs(out, config, result)
    print(json.dumps({
        "period": {"start": config.start.strftime("%Y-%m-%d"), "end": config.end.strftime("%Y-%m-%d")},
        "source": config.source,
        "metrics": result.metrics,
        "benchmark": result.benchmark,
        "final_state": result.final_state,
        "warnings": result.warnings,
        "out": str(out),
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ivw")
    parser.add_argument("--root", default=".", help="repository root")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create an empty latest-holdings snapshot")
    init.add_argument("--account", required=True)
    init.add_argument("--capital", type=float, required=True)
    init.add_argument("--date")
    init.set_defaults(func=cmd_init)

    signal = sub.add_parser("signal", help="compute target weights for one strategy config")
    signal.add_argument("--preset", required=True, help="strategy config name under config/presets")
    signal.add_argument("--as-of", required=True)
    signal.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="market data for the signal (default: data_source in the strategy config)",
    )
    signal.add_argument("--force", action="store_true")
    signal.set_defaults(func=cmd_signal)

    plan = sub.add_parser("plan", help="generate a rebalance from the latest holdings")
    plan.add_argument("--account", required=True)
    plan.add_argument("--as-of", required=True)
    plan.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="market data for the signal (default: data_source in the strategy config)",
    )
    plan.add_argument("--force", action="store_true")
    plan.set_defaults(func=cmd_plan)

    holdings = sub.add_parser("holdings", help="show or replace the latest holdings snapshot")
    holdings_sub = holdings.add_subparsers(dest="holdings_command", required=True)
    holdings_show = holdings_sub.add_parser("show")
    holdings_show.add_argument("--account", required=True)
    holdings_show.add_argument("--snapshot", help="inspect a filename from holdings history")
    holdings_show.set_defaults(func=cmd_holdings_show)
    for name in ("set", "update", "confirm"):
        write = holdings_sub.add_parser(name)
        write.add_argument("--account", required=True)
        write.add_argument("--date", required=name == "set")
        balance = write.add_mutually_exclusive_group(required=name == "set")
        balance.add_argument("--cash", type=float)
        write.set_defaults(cash_change=None, empty=False, settle=None)
        if name == "set":
            write.add_argument("--empty", action="store_true")
        else:
            balance.add_argument("--cash-change", type=float)
            write.add_argument("--settle", action="append", metavar="PENDING_ID")
        write.add_argument("--position", action="append", metavar="CODE=SHARES")
        for option in ("exchange", "otc", "value", "pending-buy", "pending-sell"):
            write.add_argument("--" + option, action="append", metavar="ID:ASSET=NUMBER")
        write.add_argument("--notes")
        write.add_argument("--source", choices=["fixture", "snapshot", "db"])
        write.add_argument("--if-hash")
        write.add_argument("--plan-hash")
        write.add_argument("--status" if name == "confirm" else "--confirm", dest="confirm",
                           choices=["executed", "partial", "skipped"], required=name == "confirm")
        write.set_defaults(func=cmd_holdings_write)
    for name in ("history", "restore"):
        history = holdings_sub.add_parser(name)
        history.add_argument("--account", required=True)
        if name == "restore":
            history.add_argument("--snapshot", required=True)
        history.set_defaults(func=cmd_history)

    quotes = sub.add_parser("quotes", help="personal product prices and OTC NAVs")
    quote_sub = quotes.add_subparsers(dest="quotes_command", required=True)
    for name in ("set", "sync"):
        command = quote_sub.add_parser(name)
        command.add_argument("--account", required=True)
        command.add_argument("--date", required=name == "set")
        if name == "set":
            command.add_argument("--price", action="append", required=True, metavar="PRODUCT=PRICE")
        command.set_defaults(func=cmd_quotes)

    gap = sub.add_parser("gap", help="preview RMB adjustments using the latest strategy signal")
    gap.add_argument("--account", required=True)
    gap.add_argument("--as-of")
    gap.add_argument("--source", choices=["fixture", "snapshot", "db"])
    gap.add_argument("--json", action="store_true")
    direction = gap.add_mutually_exclusive_group()
    direction.add_argument("--buy-only", action="store_const", dest="mode", const="buy")
    direction.add_argument("--sell-only", action="store_const", dest="mode", const="sell",
                           help="只卖出补足目标现金缺口所需的金额（取款/生活费场景），不卖出其他高配方向")
    direction.add_argument("--cash-change", type=float, default=0.)
    gap.set_defaults(func=cmd_gap, mode="both")

    report = sub.add_parser("report", help="value the latest holdings snapshot")
    report.add_argument("--account", required=True)
    report.add_argument("--as-of")
    report.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="market data for valuation (default: data_source in the account config)",
    )
    report.set_defaults(func=cmd_report)

    performance = sub.add_parser(
        "performance",
        help="rebuild live unit NAV / TWRR / MWRR and write reports/performance.html",
    )
    performance.add_argument("--account", required=True)
    performance.add_argument("--as-of")
    performance.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="market data for history rebuild (defaults to db for snapshot accounts)",
    )
    performance.add_argument("--json", action="store_true", help="print the full payload as JSON")
    performance.add_argument("--open", action="store_true", help="open performance.html in a browser")
    performance.set_defaults(func=cmd_performance)

    cashflow = sub.add_parser("cashflow", help="append-only external money in/out ledger")
    cashflow_sub = cashflow.add_subparsers(dest="cashflow_command", required=True)
    flow_add = cashflow_sub.add_parser("add", help="record one external inflow (+) or outflow (-)")
    flow_add.add_argument("--account", required=True)
    flow_add.add_argument("--date", help="actual transfer date YYYY-MM-DD (default: today)")
    flow_add.add_argument("--amount", type=float, required=True, help="positive = money in, negative = money out")
    flow_add.add_argument("--note", default="")
    flow_add.add_argument("--also-cash", action="store_true",
                          help="also adjust holdings snapshot cash (keeps snapshot in sync)")
    flow_add.add_argument("--already-in-cash", action="store_true",
                          help="snapshot cash already includes this flow; do not adjust it again")
    flow_add.add_argument("--if-hash", help="expected ledger hash (optimistic lock)")
    flow_add.add_argument("--request-id", default="", help="idempotency key; repeated calls return the same entry")
    flow_add.add_argument("--source", choices=["manual", "agent", "bot"], default="manual")
    flow_add.set_defaults(func=cmd_cashflow_add)
    flow_list = cashflow_sub.add_parser("list", help="show ledger entries and status")
    flow_list.add_argument("--account", required=True)
    flow_list.set_defaults(func=cmd_cashflow_list)
    flow_void = cashflow_sub.add_parser("void", help="cancel an entry by appending a reversal")
    flow_void.add_argument("--account", required=True)
    flow_void.add_argument("--id", required=True)
    flow_void.add_argument("--note", default="")
    flow_void.add_argument("--also-cash", action="store_true",
                           help="reverse snapshot cash for legacy entries without recorded cash_applied")
    flow_void.add_argument("--if-hash")
    flow_void.set_defaults(func=cmd_cashflow_void)
    flow_opening = cashflow_sub.add_parser("opening", help="set the one-time tracking start date/equity")
    flow_opening.add_argument("--account", required=True)
    flow_opening.add_argument("--date", help="tracking start date (default: earliest holdings snapshot)")
    flow_opening.add_argument("--equity", type=float,
                              help="expected opening equity; validated against snapshot reconstruction")
    flow_opening.add_argument("--note", default="")
    flow_opening.add_argument("--if-hash")
    flow_opening.add_argument("--force", action="store_true")
    flow_opening.add_argument("--source", choices=["fixture", "snapshot", "db"])
    flow_opening.set_defaults(func=cmd_cashflow_opening)

    doctor = sub.add_parser("doctor", help="check required files for the selected source")
    doctor.add_argument("--account", required=True)
    doctor.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="override the data source of both layers",
    )
    doctor.set_defaults(func=cmd_doctor)

    watch = sub.add_parser("observe", help="freeze today's close and value prior forward signals")
    preset_help = "presets: " + ", ".join(FEATURED) + "; comparisons: " + ", ".join(COMPARISONS)
    watch_scope = watch.add_mutually_exclusive_group(required=True)
    watch_scope.add_argument("--preset", choices=(*CANDIDATES, *PRESET_ALIASES),
                             metavar="ID", help=preset_help)
    watch_scope.add_argument("--all-candidates", action="store_true",
                             help="record/replay all observation presets in one run")
    watch.set_defaults(func=cmd_observe)

    backtest = sub.add_parser("backtest", help="run a backtest from the selected config")
    backtest.add_argument("--config", default="config/backtest.yaml")
    backtest.add_argument("--preset", help=preset_help + "; regime-4 (backtest only)")
    backtest.add_argument("--target-cash", type=float,
                          help="derive a backtest variant with this target_cash_weight, e.g. 0")
    backtest.add_argument("--out")
    backtest.set_defaults(func=cmd_backtest)

    data = sub.add_parser("data", help="refresh and inspect market data")
    data_sub = data.add_subparsers(dest="data_command", required=True)
    sync = data_sub.add_parser("sync")
    sync.add_argument("--start")
    sync.add_argument("--end")
    sync.add_argument("--no-verify", action="store_true")
    sync.add_argument("--strict", action="store_true")
    sync.set_defaults(func=cmd_data_sync)
    snapshot = data_sub.add_parser("snapshot")
    snapshot.add_argument("--as-of", required=True)
    snapshot.add_argument("--sessions", type=int)
    snapshot.add_argument("--allow-missing", action="store_true")
    snapshot.add_argument(
        "--rebuild", action="store_true",
        help="ignore the existing snapshot and regenerate from the database only, "
             "so deleted or corrected bars and actions propagate",
    )
    snapshot.set_defaults(func=cmd_data_snapshot)
    check = data_sub.add_parser("check")
    for command in (sync, snapshot, check):
        scope = command.add_mutually_exclusive_group(required=True)
        scope.add_argument("--account")
        scope.add_argument("--preset")
    check.add_argument("--as-of", required=True)
    check.set_defaults(func=cmd_data_check)
    actions = data_sub.add_parser("actions")
    actions_sub = actions.add_subparsers(dest="actions_command", required=True)
    detect = actions_sub.add_parser("detect")
    detect.add_argument("--account", required=True)
    detect.add_argument("--start", required=True)
    detect.add_argument("--end", required=True)
    detect.add_argument("--out")
    detect.add_argument("--threshold", type=float, default=0.0005)
    detect.set_defaults(func=cmd_actions_detect)
    action_import = actions_sub.add_parser("import")
    action_import.add_argument("--account", required=True)
    action_import.add_argument("--file", required=True)
    action_import.set_defaults(func=cmd_actions_import)

    due = sub.add_parser("run-due", help="emit idempotent reminders")
    due_group = due.add_mutually_exclusive_group()
    due_group.add_argument("--account")
    due_group.add_argument("--all", action="store_true")
    due.add_argument("--as-of", required=True)
    due.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="override the data source of both layers",
    )
    due.add_argument("--force", action="store_true")
    due.set_defaults(func=cmd_run_due)

    ops = sub.add_parser(
        "ops",
        help="scheduled one-stop run: sync -> check -> snapshot -> notify (optional observe)",
    )
    ops.add_argument("--account")
    ops.add_argument("--as-of", required=True)
    ops.add_argument("--start")
    ops.add_argument("--sessions", type=int)
    ops.add_argument("--source", choices=["fixture", "snapshot", "db"])
    ops.add_argument("--allow-missing", action="store_true")
    ops.add_argument("--no-verify", action="store_true")
    ops.add_argument("--strict", action="store_true")
    ops.add_argument("--skip-data", action="store_true")
    ops.add_argument("--skip-notify", action="store_true")
    ops.add_argument("--observe", action="store_true",
                     help="also run observe for all candidates (real-time only; --as-of must be today)")
    ops.add_argument("--dry-run", action="store_true")
    ops.set_defaults(func=cmd_ops)

    notify = sub.add_parser("notify", help="run due checks and push the actionable plan message")
    notify_group = notify.add_mutually_exclusive_group()
    notify_group.add_argument("--account")
    notify_group.add_argument("--all", action="store_true")
    notify.add_argument("--as-of")
    notify.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="override the data source of both layers",
    )
    notify.add_argument("--dry-run", action="store_true",
                        help="render what would be sent without contacting the channel")
    notify.add_argument("--test", action="store_true",
                        help="send a channel test message instead of a plan")
    notify.set_defaults(func=cmd_notify)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except InvVolError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
