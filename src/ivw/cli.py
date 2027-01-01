"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from .backtest import (
    load_backtest_config,
    load_backtest_data,
    run_backtest,
    with_preset,
    write_backtest_outputs,
)
from .calendar import as_timestamp, calendar_status, shanghai_now, shanghai_today
from .cashflow import add_flow, list_flows, set_opening, void_flow
from .config import PRESET_ALIASES, SystemConfig, load_account
from .data import load_actions, load_panel
from .dividends import build_dividend_draft, merge_dividend_seed
from .errors import SYNTHETIC_DATA_WARNING, InvVolError, fail
from .gap import render_amounts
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
    check_universe_dividends,
    detect_actions,
    import_actions,
    inspect_seed_actions,
    load_snapshot,
)
from .notify import load_env_file, notify_env_check
from .observe import CANDIDATES, COMPARISONS, FEATURED, observe
from .report import account_summary, render_summary, write_report
from .service import (
    account_gap,
    build_account_plan,
    build_strategy_signal,
    data_check,
    data_snapshot,
    data_sync,
    list_accounts,
    load_market_source,
    morning_accounts,
    notify_accounts,
    notify_result_failed,
    plan_payload,
    resolve_market_scope,
    run_ops,
    signal_payload,
)
from .performance import (
    compute_performance,
    refresh_after_write,
    render_performance_text,
    snapshot_timeline,
    write_performance_report,
)
from .preflight import run_preflight
from .run_due import run_due
from .snapshots import write_fills, write_snapshot as write_personal_snapshot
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
    return list_accounts(root)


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
    event_date = args.date or shanghai_today().isoformat()
    holdings = replace_holdings(path, as_of=event_date, cash=args.capital, positions={})
    print(json.dumps(holdings_to_dict(holdings), ensure_ascii=False, indent=2))
    print(f"initialized {account.id}: cash {holdings.cash:,.2f} on {event_date}")
    return 0


def cmd_signal(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    bundle = build_strategy_signal(
        root,
        args.preset,
        args.as_of,
        source=args.source,
        force=args.force,
    )
    print(json.dumps(signal_payload(bundle), ensure_ascii=False, indent=2))
    for warning in bundle.signal.warnings:
        print(f"WARN {warning}", file=sys.stderr)
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    bundle = build_account_plan(
        root,
        args.account,
        args.as_of,
        source=args.source,
        force=args.force,
    )
    print(json.dumps(plan_payload(bundle), ensure_ascii=False, indent=2))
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


def cmd_fill(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    result = write_fills(root, args)
    result["performance"] = _refresh_after_write(root, args.account)
    print(json.dumps(result, ensure_ascii=False, indent=2))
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
    changed = update_quotes(path.parent, snapshot_date(args.date or shanghai_today()),
                            getattr(args, "price", []), products)
    refresh = _refresh_after_write(root, args.account)
    print(json.dumps({"changed": changed, "performance": refresh}, ensure_ascii=False, indent=2))
    return 0


def cmd_gap(args: argparse.Namespace) -> int:
    result = account_gap(Path(args.root).resolve(), args.account, snapshot_date(args.as_of or shanghai_today()),
                         source=args.source, change=args.cash_change, mode=args.mode,
                         sell_threshold=args.sell_threshold)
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

    source = _resolve_source(root, args.account, args.source)
    as_of = as_timestamp(args.as_of) if args.as_of else as_timestamp(shanghai_today().isoformat())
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
        result["reminder"] = (
            "已把冲正金额反向计入持仓快照现金，请核对实际可用现金；"
            "快照日期不会随冲正回退，若需补报更早日期的成交请先 holdings restore 恢复对应快照"
        )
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


def _overdue_plan_check(root: Path, account_id: str, holdings, as_of: str) -> str | None:
    """Describe the most recent past-due plan that has not been confirmed."""
    plans_dir = root / "accounts" / account_id / "plans"
    if not plans_dir.is_dir() or holdings is None:
        return None
    candidates: list[tuple[str, str, dict]] = []
    for path in plans_dir.glob("*/plan.json"):
        try:
            plan = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(plan, dict):
            continue
        effective = str(plan.get("effective_date") or "")
        if effective and effective < as_of:
            candidates.append((effective, path.parent.name, plan))
    if not candidates:
        return None
    _effective, signal_day, plan = max(candidates, key=lambda item: (item[0], item[1]))
    if plan.get("plan_hash") and holdings.confirmed(plan):
        return None
    return (
        f"计划 {signal_day}（执行日 {plan.get('effective_date')}，"
        f"plan_hash {plan.get('plan_hash')}）已过执行日但未确认；"
        f"请用 `ivw fill --account {account_id} --date {plan.get('effective_date')} ...` "
        f"或 `ivw holdings confirm --account {account_id} "
        f"--status executed|partial|skipped` 确认实际结果；"
        f"如持仓或行情已变化，请先 `ivw plan --account {account_id} "
        f"--as-of {signal_day} --force` 重建"
    )


def cmd_doctor(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    as_of = snapshot_date(args.as_of) if args.as_of else shanghai_today().isoformat()
    load_env_file(root / ".env.local")
    account, system, assets = _load(root, args.account)
    paths = _account_paths(root, args.account)
    signal_source = args.source or account.spec.data_source
    valuation_source = args.source or account.data_source
    holdings_ok = paths["holdings"].exists()
    holdings_detail = str(paths["holdings"])
    holdings = None
    if holdings_ok:
        try:
            holdings = load_holdings(paths["holdings"])
            holdings_detail = (
                f"{paths['holdings']} (as_of {holdings.as_of.date()}, cash {holdings.cash:,.2f})"
            )
        except InvVolError as exc:
            holdings_ok = False
            holdings_detail = f"{paths['holdings']} ({exc.code}: {exc.message})"
    required = [
        ("config", True, f"{account.id} / {account.preset}"),
        ("assets", all(symbol in assets for symbol in account.universe), ",".join(account.universe)),
        ("holdings", holdings_ok, holdings_detail),
    ]
    env_ok, env_detail = notify_env_check(account.notify)
    required.append(("notify env", env_ok, env_detail))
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
    action_source = signal_source if signal_source != "fixture" else valuation_source
    if action_source != "fixture":
        notice = check_universe_dividends(
            root, system, action_source, list(account.universe), assets
        )
        if notice:
            if notice["level"] == "OK":
                print(f"OK universe actions: {len(notice['missing'])} missing dividend records")
            else:
                print(f"WARN {notice['code']}: {notice['message']}")
    overdue = _overdue_plan_check(root, args.account, holdings, as_of)
    if overdue:
        print(f"WARN PLAN_UNCONFIRMED: {overdue}")
    status = calendar_status()
    if status["warning"]:
        print(f"WARN CALENDAR_HOLIDAYS: {status['warning']}")
    return 1 if failed else 0


def cmd_data_sync(args: argparse.Namespace) -> int:
    report = data_sync(
        Path(args.root).resolve(),
        account_id=args.account,
        preset=args.preset,
        start=args.start,
        end=args.end,
        no_verify=args.no_verify,
        strict=args.strict,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_data_snapshot(args: argparse.Namespace) -> int:
    output = data_snapshot(
        Path(args.root).resolve(),
        account_id=args.account,
        preset=args.preset,
        as_of=args.as_of,
        sessions=args.sessions,
        allow_missing=args.allow_missing,
        rebuild=args.rebuild,
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


def cmd_data_check(args: argparse.Namespace) -> int:
    checks = data_check(
        Path(args.root).resolve(),
        account_id=args.account,
        preset=args.preset,
        as_of=args.as_of,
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


def cmd_actions_dividends(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    scope, system = resolve_market_scope(root, account_id=args.account, preset=args.preset)
    summary = build_dividend_draft(
        root,
        system,
        list(scope.universe),
        args.start or system.history_start,
        args.end or shanghai_today().isoformat(),
        out=args.out,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_actions_seed(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    scope, system = resolve_market_scope(root, account_id=args.account, preset=args.preset)
    summary = merge_dividend_seed(
        root,
        system,
        list(scope.universe),
        args.start or system.history_start,
        args.end or shanghai_today().isoformat(),
        out=args.out,
        dry_run=args.dry_run,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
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


def cmd_notify(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.all:
        accounts = list_accounts(root)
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
    results = notify_accounts(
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
    failed = any(notify_result_failed(item) for item in results)
    if args.account and results and results[0].get("status") == "unconfigured":
        failed = True
    return 1 if failed else 0


def cmd_morning(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.all:
        accounts = list_accounts(root)
    elif args.account:
        accounts = [args.account]
    else:
        raise InvVolError("CONFIG_INVALID", "use --account or --all")
    try:
        as_timestamp(args.as_of)
    except (TypeError, ValueError):
        raise InvVolError("CONFIG_INVALID", f"invalid --as-of date: {args.as_of}") from None
    results = morning_accounts(
        root, accounts, args.as_of, source=args.source, dry_run=args.dry_run
    )
    print(json.dumps({
        "as_of": args.as_of,
        "dry_run": bool(args.dry_run),
        "accounts": results,
    }, ensure_ascii=False, indent=2))
    failed = any(notify_result_failed(item) for item in results)
    if args.account and results and results[0].get("status") == "unconfigured":
        failed = True
    return 1 if failed else 0


def cmd_preflight(args: argparse.Namespace) -> int:
    result = run_preflight(
        Path(args.root).resolve(),
        as_of=args.as_of,
        account_id=args.account,
        preset=args.preset,
        mode=args.mode,
        repair=args.repair,
        code_policy=args.code_policy,
        allow_missing=args.allow_missing,
        source=args.source,
        no_verify=args.no_verify,
        strict=args.strict,
        skip_data=args.skip_data,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("status") == "blocked" else 0


def cmd_ops(args: argparse.Namespace) -> int:
    """Scheduled one-stop workflow: data update -> snapshot -> notify."""
    result, failed = run_ops(
        Path(args.root).resolve(),
        as_of=args.as_of,
        account=args.account,
        start=args.start,
        sessions=args.sessions,
        source=args.source,
        allow_missing=args.allow_missing,
        no_verify=args.no_verify,
        strict=args.strict,
        skip_data=args.skip_data,
        skip_notify=args.skip_notify,
        observe_all=args.observe,
        dry_run=args.dry_run,
        deliver=args.deliver,
        code_policy=args.code_policy,
        force=args.force,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if failed else 0


def cmd_observe(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    now = shanghai_now()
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

    fill = sub.add_parser(
        "fill", help="record actual plan-order fills and update holdings + cash in one step",
    )
    fill.add_argument("--account", required=True)
    fill.add_argument("--date")
    fill.add_argument(
        "--fill", action="append", required=True, metavar="ORDER[=SHARES][@PRICE]",
        help="actual fill, e.g. O-20260130-001=500@4.123, O-20260130-002=all, or sequence 1=500",
    )
    fill.add_argument("--fee", type=float,
                      help="actual total commission/taxes for this run (default: account-fee estimate)")
    fill.add_argument("--plan-hash")
    fill.add_argument("--if-hash")
    fill.add_argument("--notes")
    fill.set_defaults(func=cmd_fill)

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
    gap.add_argument("--sell-threshold", type=float, default=None, metavar="WEIGHT",
                     help="入金优先补欠配；仅权重高于目标该比例的资产卖出超出部分（0..1）")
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
    doctor.add_argument("--as-of", help="date for overdue-plan checks (default: today)")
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
    dividends = actions_sub.add_parser(
        "dividends", help="write a pending-review dividend draft from Eastmoney F10",
    )
    dividend_scope = dividends.add_mutually_exclusive_group(required=True)
    dividend_scope.add_argument("--account")
    dividend_scope.add_argument("--preset")
    dividends.add_argument("--start", help="start date (default: system.data.history_start)")
    dividends.add_argument("--end", help="end date (default: today)")
    dividends.add_argument("--out", help="draft CSV path (default: data/actions/dividends_draft.csv)")
    dividends.set_defaults(func=cmd_actions_dividends)
    action_seed = actions_sub.add_parser(
        "seed",
        help="merge Eastmoney F10 cash dividends/splits into seed.csv without overwriting conflicts",
    )
    seed_scope = action_seed.add_mutually_exclusive_group(required=True)
    seed_scope.add_argument("--account")
    seed_scope.add_argument("--preset")
    action_seed.add_argument("--start", help="start date (default: system.data.history_start)")
    action_seed.add_argument("--end", help="end date (default: today)")
    action_seed.add_argument(
        "--out", help="seed CSV path (default: system data.seed_actions, data/actions/seed.csv)",
    )
    action_seed.add_argument(
        "--dry-run", action="store_true", help="preview the merge summary without writing seed.csv",
    )
    action_seed.set_defaults(func=cmd_actions_seed)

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

    preflight = sub.add_parser(
        "preflight",
        help="check code/session/market/seed/OTC freshness before scheduled live runs",
    )
    preflight_scope = preflight.add_mutually_exclusive_group()
    preflight_scope.add_argument("--account")
    preflight_scope.add_argument("--preset")
    preflight.add_argument("--as-of", help="target session date (default: derived from mode/today)")
    preflight.add_argument("--mode", choices=["signal", "morning", "daily"], default="daily")
    preflight.add_argument(
        "--repair", action="store_true",
        help="attempt safe repairs (merge clean seed rows, sync data, write snapshot, refresh quotes)",
    )
    preflight.add_argument("--code-policy", choices=["off", "check", "auto"], default="auto")
    preflight.add_argument("--allow-missing", action="store_true")
    preflight.add_argument("--source", choices=["fixture", "snapshot", "db"])
    preflight.add_argument("--no-verify", action="store_true")
    preflight.add_argument("--strict", action="store_true")
    preflight.add_argument("--skip-data", action="store_true")
    preflight.set_defaults(func=cmd_preflight)

    ops = sub.add_parser(
        "ops",
        help="scheduled one-stop run: preflight -> sync -> check -> snapshot -> notify (optional observe)",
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
    ops.add_argument(
        "--deliver", choices=["push", "chat", "none"], default=None,
        help="result delivery: push=notify channel, chat=rendered message only, none=skip",
    )
    ops.add_argument("--code-policy", choices=["off", "check", "auto"], default="auto")
    ops.add_argument("--force", action="store_true",
                     help="chat delivery: re-emit run_due events even if already recorded")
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
    notify.add_argument(
        "--dry-run", action="store_true",
        help="render what would be sent without contacting or requiring a notify channel",
    )
    notify.add_argument("--test", action="store_true",
                        help="send a channel test message instead of a plan")
    notify.set_defaults(func=cmd_notify)

    morning = sub.add_parser("morning", help="push execution-day 09:00 checklist")
    morning_group = morning.add_mutually_exclusive_group()
    morning_group.add_argument("--account")
    morning_group.add_argument("--all", action="store_true")
    morning.add_argument("--as-of", required=True, help="execution date YYYY-MM-DD")
    morning.add_argument(
        "--source",
        choices=["fixture", "snapshot", "db"],
        default=None,
        help="override the signal data source (must match the plan's source)",
    )
    morning.add_argument(
        "--dry-run", action="store_true",
        help="render the checklist without contacting or requiring a notify channel",
    )
    morning.set_defaults(func=cmd_morning)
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
