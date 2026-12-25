"""Scheduled-run preflight gates: code, session close, market data, seed, OTC NAVs.

Every scheduled entry (``ivw preflight`` / ``ivw ops`` / scripts / agent tasks)
runs these deterministic checks before computing signals, plans or notifications.
All time decisions use Asia/Shanghai; network calls are injectable for offline tests.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .calendar import (
    MARKET_CLOSE_HOUR,
    as_timestamp,
    calendar_status,
    is_session,
    previous_session,
    require_market_closed,
    sessions_since,
    shanghai_now,
    shanghai_today,
)
from .config import (
    BOND_STRATEGIES,
    AccountConfig,
    SystemConfig,
    load_account,
    load_strategy_spec,
    load_system,
)
from .dividends import merge_dividend_seed
from .errors import InvVolError, fail
from .fsutil import atomic_write_text
from .holdings import held_assets, holdings_path, load_holdings
from .market import check_data, load_snapshot
from .valuation import NAV_MAX_LAG, account_quote_products, load_quotes, update_quotes

CHECK_OK = "OK"
CHECK_WARN = "WARN"
CHECK_ERROR = "ERROR"

GitRunner = Callable[[list[str]], tuple[int, str, str]]


def _check(name: str, level: str, code: str, message: str, **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"name": name, "level": level, "code": code, "message": message}
    item.update(extra)
    return item


def _default_git_runner(root: Path) -> GitRunner:
    def run(args: list[str]) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), *args],
                capture_output=True, text=True, timeout=20, check=False,
            )
            return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", str(exc)

    return run


def _default_pip_runner(root: Path) -> GitRunner:
    def run(args: list[str]) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                [sys.executable, "-m", *args],
                cwd=str(root), capture_output=True, text=True, timeout=180, check=False,
            )
            return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", str(exc)

    return run


def check_git_code(
    root: Path,
    *,
    policy: str = "auto",
    strategy_hashes: dict[str, str] | None = None,
    reload_hashes: Callable[[], dict[str, str]] | None = None,
    git_runner: GitRunner | None = None,
    pip_runner: GitRunner | None = None,
) -> dict[str, Any]:
    """Compare local git HEAD with origin; in ``auto`` mode fast-forward clean trees."""
    freshness: dict[str, Any] = {"git_available": False}
    if policy == "off":
        return {
            "check": _check("code", CHECK_OK, "CODE_CHECK_OFF", "code freshness check disabled"),
            "freshness": freshness,
            "updated": False,
        }
    if not (root / ".git").exists():
        return {
            "check": _check(
                "code", CHECK_WARN, "CODE_CHECK_UNAVAILABLE",
                "not a git checkout; code freshness cannot be verified",
            ),
            "freshness": freshness,
            "updated": False,
        }
    run = git_runner or _default_git_runner(root)
    freshness["git_available"] = True
    code, branch, _ = run(["rev-parse", "--abbrev-ref", "HEAD"])
    if code != 0 or not branch:
        return {
            "check": _check("code", CHECK_WARN, "CODE_CHECK_UNAVAILABLE", "git repository unreadable"),
            "freshness": freshness,
            "updated": False,
        }
    _, head, _ = run(["rev-parse", "HEAD"])
    _, status_out, _ = run(["status", "--porcelain"])
    dirty = bool(status_out.strip())
    freshness.update({"git_branch": branch, "git_head": head, "git_dirty": dirty})
    if branch == "HEAD":
        return {
            "check": _check(
                "code", CHECK_WARN, "CODE_CHECK_UNAVAILABLE",
                "detached HEAD; cannot compare with origin",
            ),
            "freshness": freshness,
            "updated": False,
        }
    fetch_code, _, fetch_err = run(["fetch", "origin"])
    if fetch_code != 0:
        return {
            "check": _check(
                "code", CHECK_WARN, "CODE_CHECK_UNREACHABLE",
                f"git fetch failed: {fetch_err or 'origin unreachable'}",
            ),
            "freshness": freshness,
            "updated": False,
        }
    remote_ref = f"origin/{branch}"
    code, remote_head, _ = run(["rev-parse", remote_ref])
    if code != 0 or not remote_head:
        return {
            "check": _check(
                "code", CHECK_WARN, "CODE_CHECK_UNREACHABLE", f"cannot resolve {remote_ref}",
            ),
            "freshness": freshness,
            "updated": False,
        }
    _, count_out, _ = run(["rev-list", "--count", f"HEAD..{remote_ref}"])
    try:
        behind = int(count_out or 0)
    except ValueError:
        behind = 0
    _, ahead_out, _ = run(["rev-list", "--count", f"{remote_ref}..HEAD"])
    try:
        ahead = int(ahead_out or 0)
    except ValueError:
        ahead = 0
    freshness.update({"git_remote_head": remote_head, "git_behind": behind, "git_ahead": ahead})
    if behind == 0:
        if ahead > 0:
            return {
                "check": _check(
                    "code", CHECK_WARN, "CODE_AHEAD",
                    f"local HEAD is ahead of {remote_ref} by {ahead} commit(s); not pushed",
                ),
                "freshness": freshness,
                "updated": False,
            }
        return {
            "check": _check("code", CHECK_OK, "CODE_OK", "code is up to date with origin"),
            "freshness": freshness,
            "updated": False,
        }
    if policy != "auto" or dirty:
        reason = "working tree dirty; auto-pull skipped" if dirty else "run git pull manually"
        return {
            "check": _check(
                "code", CHECK_WARN, "CODE_BEHIND",
                f"behind {remote_ref} by {behind} commit(s); {reason}",
            ),
            "freshness": freshness,
            "updated": False,
        }
    pull_code, _, pull_err = run(["pull", "--ff-only"])
    if pull_code != 0:
        return {
            "check": _check(
                "code", CHECK_WARN, "CODE_PULL_FAILED",
                f"git pull --ff-only failed: {pull_err or 'cannot fast-forward'}",
            ),
            "freshness": freshness,
            "updated": False,
        }
    _, new_head, _ = run(["rev-parse", "HEAD"])
    _, changed_out, _ = run(["diff", "--name-only", head, new_head])
    changed_files = [line for line in changed_out.splitlines() if line.strip()]
    freshness.update({
        "git_head": new_head,
        "git_behind": 0,
        "git_updated_from": head,
        "git_changed_files": changed_files,
    })
    notes = [f"updated {head[:8]}..{new_head[:8]} ({len(changed_files)} files)"]
    if "pyproject.toml" in changed_files:
        pip = pip_runner or _default_pip_runner(root)
        pip_code, _, pip_err = pip(["pip", "install", "-e", "."])
        if pip_code != 0:
            return {
                "check": _check(
                    "code", CHECK_ERROR, "CODE_UPDATE_FAILED",
                    "; ".join([*notes, f"pip install -e . failed: {pip_err[:200]}"]),
                ),
                "freshness": freshness,
                "updated": True,
            }
        freshness["dependencies_reinstalled"] = True
        notes.append("dependencies reinstalled")
    restart_files = [
        name for name in changed_files
        if name.startswith("src/") or name == "pyproject.toml"
    ]
    if restart_files:
        freshness["restart_required"] = True
        notes.append(
            "running process still uses previous code for " + ", ".join(restart_files[:5])
            + "; rerun the command in a new process to apply the update"
        )
        return {
            "check": _check("code", CHECK_ERROR, "CODE_UPDATED_RESTART_REQUIRED", "; ".join(notes)),
            "freshness": freshness,
            "updated": True,
        }
    level, check_code = CHECK_OK, "CODE_UPDATED"
    if strategy_hashes and reload_hashes:
        after = reload_hashes()
        changed = [p for p, h in strategy_hashes.items() if after.get(p) not in (None, h)]
        if changed:
            level, check_code = CHECK_WARN, "CODE_STRATEGY_CHANGED"
            notes.append(
                "strategy hash changed for: " + ", ".join(sorted(changed))
                + "; review and rebuild plan with --force if intended"
            )
    return {
        "check": _check("code", level, check_code, "; ".join(notes)),
        "freshness": freshness,
        "updated": True,
    }


def resolve_session(
    mode: str,
    as_of: str | None = None,
    now: pd.Timestamp | None = None,
) -> dict[str, Any]:
    """Resolve the target session date for signal/daily/morning preflight runs."""
    current = pd.Timestamp(now) if now is not None else shanghai_now()
    if current.tzinfo is None:
        current = current.tz_localize("Asia/Shanghai")
    today = current.date()
    today_stamp = as_timestamp(today)
    base = {"today": str(today), "now": current.isoformat()}
    if as_of is not None:
        target = as_timestamp(as_of)
        if not is_session(target):
            return {**base, "status": "blocked", "code": "NOT_SESSION", "target": None,
                    "message": f"{target.date()} is not an XSHG trading session"}
        if mode in {"signal", "daily"} and target == today_stamp:
            try:
                require_market_closed(target, now=current)
            except InvVolError as exc:
                return {**base, "status": "blocked", "code": exc.code,
                        "target": str(target.date()), "message": exc.message}
        return {**base, "status": "ok", "code": None, "target": str(target.date()),
                "message": f"target session {target.date()}"}
    if not is_session(today_stamp):
        return {**base, "status": "not_session", "code": "NOT_SESSION", "target": None,
                "message": "today is not an XSHG trading session"}
    if mode == "morning":
        target = previous_session(today_stamp)
        return {**base, "status": "ok", "code": None, "target": str(target.date()),
                "message": f"premarket target session {target.date()}"}
    if current.hour < MARKET_CLOSE_HOUR:
        return {**base, "status": "blocked", "code": "NOT_CLOSED", "target": None,
                "message": (
                    f"market has not closed yet on {today} (Asia/Shanghai close 15:00); "
                    "wait until after 15:00"
                )}
    return {**base, "status": "ok", "code": None, "target": str(today),
            "message": f"target session {today}"}


def run_seed_check(
    root: Path,
    system: SystemConfig,
    symbols: list[str],
    end: str,
    *,
    repair: bool = False,
    source: str | None = None,
) -> dict[str, Any]:
    """Verify seed.csv freshness against Eastmoney F10; optionally merge clean rows."""
    freshness: dict[str, Any] = {}
    seed_path = root / system.seed_actions
    meta_path = seed_path.parent / "seed.meta.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            freshness["seed_last_ok_at"] = meta.get("checked_at")
            freshness["seed_last_ok_rows"] = meta.get("rows")
        except (OSError, json.JSONDecodeError):
            pass
    if not symbols or source == "fixture":
        freshness["seed_check_status"] = "SEED_CHECK_SKIPPED"
        return {
            "check": _check(
                "seed", CHECK_OK, "SEED_CHECK_SKIPPED", "fixture source or empty universe; skipped",
            ),
            "freshness": freshness,
            "summary": None,
        }
    try:
        summary = merge_dividend_seed(
            root, system, symbols, system.history_start, end, dry_run=not repair,
        )
    except InvVolError as exc:
        freshness["seed_check_status"] = "SEED_CHECK_UNAVAILABLE"
        return {
            "check": _check(
                "seed", CHECK_ERROR, "SEED_CHECK_UNAVAILABLE", f"{exc.code}: {exc.message}",
            ),
            "freshness": freshness,
            "summary": None,
        }
    failed = list(summary.get("failed_symbols") or [])
    conflicts = list(summary.get("conflict_details") or [])
    review = list(summary.get("review_skipped") or [])
    added = int(summary.get("added") or 0)
    freshness["seed_rows"] = summary.get("rows")
    freshness["seed_added"] = added
    if failed:
        check = _check(
            "seed", CHECK_ERROR, "SEED_CHECK_UNAVAILABLE",
            f"F10 fetch failed for {', '.join(failed)}; cannot verify seed freshness",
            failed_symbols=failed,
        )
    elif conflicts:
        check = _check(
            "seed", CHECK_ERROR, "SEED_CONFLICT",
            f"{len(conflicts)} seed value conflict(s) with F10; existing value kept",
            conflict_details=conflicts,
        )
    elif review:
        check = _check(
            "seed", CHECK_ERROR, "SEED_REVIEW_REQUIRED",
            f"{len(review)} dividend/split row(s) need manual review before trading",
            review_skipped=review,
        )
    elif added > 0 and not repair:
        check = _check(
            "seed", CHECK_WARN, "SEED_OUTDATED",
            f"F10 has {added} new action row(s) not in seed.csv; run ivw data actions seed",
        )
    else:
        suffix = f" ({added} added)" if added else ""
        check = _check("seed", CHECK_OK, "SEED_OK", f"seed fresh: {summary.get('rows')} rows{suffix}")
    freshness["seed_check_status"] = check["code"]
    clean = not failed and not conflicts and not review
    if clean and (repair or added == 0):
        meta = {
            "checked_at": shanghai_now().isoformat(timespec="seconds"),
            "start": summary.get("start"),
            "end": summary.get("end"),
            "symbols": list(symbols),
            "rows": summary.get("rows"),
            "added": added,
            "conflicts": len(conflicts),
            "review_skipped": len(review),
        }
        atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
        freshness["seed_checked_at"] = meta["checked_at"]
    return {"check": check, "freshness": freshness, "summary": summary}


def run_quotes_check(
    root: Path,
    accounts: list[AccountConfig],
    target: str,
    *,
    repair: bool = False,
    update: Callable[..., dict] | None = None,
) -> dict[str, Any]:
    """Refresh (optional) and verify held/preferred OTC NAVs and mapped prices."""
    update_fn = update or update_quotes
    details: list[dict[str, Any]] = []
    freshness: dict[str, Any] = {}
    errors: list[tuple[str, str]] = []
    refresh_failed: list[str] = []
    target_stamp = as_timestamp(target)
    for account in accounts:
        products = account_quote_products(root, account)
        if not products:
            continue
        account_dir = holdings_path(root, account.id).parent
        if repair:
            try:
                update_fn(account_dir, target, [], products)
            except InvVolError as exc:
                refresh_failed.append(f"{account.id}: {exc.code}: {exc.message}")
        quotes = load_quotes(account_dir)
        for product, meta in products.items():
            kind = meta.get("kind", "otc")
            series = quotes.get(product) or {}
            dates = [day for day in series if day <= target]
            latest = max(dates) if dates else None
            limit = 0 if kind == "exchange" else NAV_MAX_LAG
            lag = sessions_since(latest, target_stamp) if latest else None
            ok = latest is not None and (lag or 0) <= limit
            details.append({
                "account": account.id,
                "product": product,
                "kind": kind,
                "latest_date": latest,
                "lag_sessions": lag,
                "limit": limit,
                "ok": ok,
            })
            if latest:
                freshness.setdefault("otc_quotes", {})[product] = latest
            if latest is None:
                errors.append(("DATA_MISSING", f"{account.id}/{product}: no NAV/price by {target}"))
            elif lag is not None and lag > limit:
                errors.append((
                    "DATA_STALE",
                    f"{account.id}/{product}: NAV/price {latest} lags {lag} session(s) "
                    f"(limit {limit})",
                ))
    if refresh_failed:
        freshness["otc_refresh_failed"] = refresh_failed
    extra: dict[str, Any] = {}
    if refresh_failed:
        extra["refresh_failed"] = refresh_failed
    if errors:
        code = errors[0][0]
        message = "; ".join(item for _, item in errors[:3])
        if len(errors) > 3:
            message += f" (+{len(errors) - 3} more)"
        if refresh_failed:
            message += "; refresh failed: " + "; ".join(refresh_failed[:2])
        level = CHECK_ERROR
    elif not details:
        return {
            "check": _check("otc_quotes", CHECK_OK, "QUOTES_SKIPPED", "no OTC/mapped products"),
            "freshness": freshness,
            "details": [],
            "refreshed": False,
        }
    elif refresh_failed:
        level, code = CHECK_WARN, "QUOTES_REFRESH_FAILED"
        message = "quote refresh failed (existing quotes kept): " + "; ".join(refresh_failed[:3])
        if len(refresh_failed) > 3:
            message += f" (+{len(refresh_failed) - 3} more)"
    else:
        level, code, message = CHECK_OK, "QUOTES_OK", f"{len(details)} product quote(s) fresh"
    return {
        "check": _check("otc_quotes", level, code, message, details=details, **extra),
        "freshness": freshness,
        "details": details,
        "refreshed": bool(repair and not refresh_failed and details),
    }


def assess_market_data(
    root: Path,
    system: SystemConfig,
    symbols: list[str],
    target: str,
    *,
    required_sessions: int,
    checks: list[dict[str, Any]] | None = None,
    snapshot_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assess on-disk market DB and snapshot freshness against the target session."""
    freshness: dict[str, Any] = {}
    db_path = root / system.db
    if not db_path.exists():
        return {
            "check": _check(
                "market_data", CHECK_ERROR, "DATA_MISSING", f"market database not found: {db_path}",
            ),
            "freshness": freshness,
        }
    if checks is None:
        checks = check_data(db_path, symbols, target, seed_actions=root / system.seed_actions)
    errors = [item for item in checks if item.get("level") == CHECK_ERROR]
    action_missing = [item for item in checks if item.get("code") == "ACTION_MISSING"]
    warnings = [
        item for item in checks
        if item.get("level") == CHECK_WARN and item.get("code") != "ACTION_MISSING"
    ]
    panel = None
    if snapshot_meta is None:
        try:
            panel, _actions, snapshot_meta = load_snapshot(root / system.snapshot_dir)
        except InvVolError as exc:
            return {
                "check": _check(
                    "market_data", CHECK_ERROR, "DATA_MISSING",
                    f"snapshot unavailable: {exc.code}: {exc.message}",
                ),
                "freshness": freshness,
            }
    asof = str(snapshot_meta.get("asof") or "")
    sessions = snapshot_meta.get("sessions")
    if panel is not None:
        sessions = len(panel)
    freshness.update({"snapshot_asof": asof, "snapshot_sessions": sessions})
    problems: list[tuple[str, str]] = []
    if errors:
        problems.append((str(errors[0].get("code", "DATA_INVALID")), str(errors[0].get("message", ""))))
    if asof and asof < target:
        problems.append(("DATA_STALE", f"snapshot asof {asof} is older than target {target}"))
    if sessions is not None and int(sessions) < required_sessions:
        problems.append((
            "SNAPSHOT_STALE",
            f"snapshot has {sessions} sessions; need at least {required_sessions}",
        ))
    if panel is not None:
        if target not in panel.index:
            problems.append(("DATA_MISSING_SIGNAL", f"snapshot has no session on {target}"))
        missing_symbols = [symbol for symbol in symbols if symbol not in panel.columns]
        if missing_symbols:
            problems.append(("DATA_MISSING", f"snapshot missing symbols: {', '.join(missing_symbols)}"))
    if action_missing:
        problems.append((
            "SEED_ACTION_MISSING",
            "; ".join(str(item.get("message")) for item in action_missing[:3]),
        ))
    if problems:
        code, message = problems[0]
        if len(problems) > 1:
            message = " | ".join(f"{item_code}: {item_message}" for item_code, item_message in problems[:3])
        return {"check": _check("market_data", CHECK_ERROR, code, message), "freshness": freshness}
    if warnings:
        return {
            "check": _check(
                "market_data", CHECK_WARN, str(warnings[0].get("code", "DATA_WARN")),
                str(warnings[0].get("message", "")),
            ),
            "freshness": freshness,
        }
    return {
        "check": _check(
            "market_data", CHECK_OK, "DATA_OK",
            f"data through {target}; snapshot {asof} ({sessions} sessions)",
        ),
        "freshness": freshness,
    }


def refresh_market_data(
    root: Path,
    system: SystemConfig,
    symbols: list[str],
    target: str,
    *,
    sessions: int,
    allow_missing: bool = False,
    no_verify: bool = False,
    strict: bool = False,
) -> dict[str, Any]:
    """Sync bars, verify checks and write the snapshot for the target session."""
    from .service import sync_market_data, write_market_snapshot

    report = sync_market_data(
        root, system, symbols, start=system.history_start, end=target,
        no_verify=no_verify, strict=strict,
    )
    checks = check_data(root / system.db, symbols, target, seed_actions=root / system.seed_actions)
    errors = [item for item in checks if item.get("level") == CHECK_ERROR]
    if errors:
        fail(str(errors[0].get("code", "DATA_INVALID")), str(errors[0].get("message", "data check failed")))
    meta = write_market_snapshot(
        root, system, symbols, target, sessions=sessions, allow_missing=allow_missing,
    )
    return {"sync": report, "checks": checks, "snapshot": meta}


def required_snapshot_sessions(
    system: SystemConfig,
    accounts: list[AccountConfig],
    spec: Any = None,
) -> int:
    sessions = system.snapshot_sessions
    types = [account.strategy.type for account in accounts]
    if spec is not None:
        types.append(spec.strategy.type)
    if any(kind in BOND_STRATEGIES for kind in types):
        sessions = max(sessions, 500)
    return sessions


def run_preflight(
    root: str | Path,
    *,
    as_of: str | None = None,
    account_id: str | None = None,
    preset: str | None = None,
    mode: str = "daily",
    repair: bool = False,
    code_policy: str = "auto",
    allow_missing: bool = False,
    source: str | None = None,
    no_verify: bool = False,
    strict: bool = False,
    skip_data: bool = False,
    now: pd.Timestamp | None = None,
    git_runner: GitRunner | None = None,
    pip_runner: GitRunner | None = None,
    quote_updater: Callable[..., dict] | None = None,
) -> dict[str, Any]:
    """Run all scheduled-run preflight gates and return a structured report."""
    base = Path(root).resolve()
    system = load_system(base)
    accounts: list[AccountConfig] = []
    spec = None
    if preset:
        spec = load_strategy_spec(base, preset)
    elif account_id:
        accounts = [load_account(base, account_id)[0]]
    else:
        from .service import list_accounts

        names = list_accounts(base)
        if len(names) > 1:
            # The tracked demo account is for offline drills; skip it for every
            # scheduled gate once any real account exists (same rule as run_ops).
            names = [name for name in names if name != "demo"]
        accounts = [load_account(base, aid)[0] for aid in names]
    session = resolve_session(mode, as_of, now)
    result: dict[str, Any] = {
        "mode": mode,
        "today": session["today"],
        "now": session["now"],
        "as_of": session.get("target"),
        "checks": [],
        "freshness": {},
        "actions": [],
    }
    if session["status"] == "not_session":
        result["status"] = "not_session"
        result["checks"].append(_check("calendar", CHECK_OK, "NOT_SESSION", session["message"]))
        return result
    if session["status"] == "blocked":
        result["status"] = "blocked"
        result["blocked_code"] = session["code"]
        result["blocked_message"] = session["message"]
        result["checks"].append(
            _check("session_close", CHECK_ERROR, str(session["code"]), session["message"]),
        )
        return result
    target = str(session["target"])
    result["checks"].append(
        _check("session_close", CHECK_OK, "SESSION_OK", session["message"], target=target),
    )
    calendar_note = calendar_status(as_of=target)
    if calendar_note.get("warning"):
        result["checks"].append(
            _check("calendar", CHECK_WARN, "CALENDAR_HOLIDAYS", calendar_note["warning"]),
        )

    def _hashes() -> dict[str, str]:
        names = {spec.preset} if spec else {account.preset for account in accounts}
        output: dict[str, str] = {}
        for name in sorted(names):
            try:
                output[name] = load_strategy_spec(base, name).strategy_hash
            except InvVolError:
                pass
        return output

    code_result = check_git_code(
        base,
        policy=code_policy,
        strategy_hashes=_hashes(),
        reload_hashes=_hashes,
        git_runner=git_runner,
        pip_runner=pip_runner,
    )
    result["checks"].append(code_result["check"])
    result["freshness"].update(code_result["freshness"])
    if code_result["updated"]:
        result["actions"].append("code_updated")
        system = load_system(base)
        if spec is not None:
            spec = load_strategy_spec(base, preset or spec.preset)
        else:
            accounts = [load_account(base, account.id)[0] for account in accounts]

    symbols: list[str] = []
    universes = [list(spec.universe)] if spec is not None else []
    for account in accounts:
        universes.append(list(account.universe))
        path = holdings_path(base, account.id)
        if path.exists():
            try:
                universes.append(sorted(held_assets(load_holdings(path))))
            except InvVolError:
                pass
    for universe in universes:
        for symbol in universe:
            if symbol not in symbols:
                symbols.append(symbol)
    effective_sources = (
        {source or spec.data_source} if spec is not None
        else {source or account.spec.data_source for account in accounts}
    )
    real_source = any(item != "fixture" for item in effective_sources)
    sessions = required_snapshot_sessions(system, accounts, spec)

    seed_result = run_seed_check(
        base, system, symbols, shanghai_today().isoformat(),
        repair=repair and not skip_data, source=None if real_source else "fixture",
    )
    result["checks"].append(seed_result["check"])
    result["freshness"].update(seed_result["freshness"])
    if seed_result.get("summary") and repair and seed_result["summary"].get("written"):
        result["actions"].append("seed_merged")

    if not skip_data and real_source:
        if repair:
            try:
                refreshed = refresh_market_data(
                    base, system, symbols, target, sessions=sessions,
                    allow_missing=allow_missing, no_verify=no_verify, strict=strict,
                )
            except InvVolError as exc:
                result["checks"].append(_check("market_data", CHECK_ERROR, exc.code, exc.message))
            else:
                result["actions"].append("market_synced")
                assessed = assess_market_data(
                    base, system, symbols, target, required_sessions=sessions,
                    checks=refreshed["checks"], snapshot_meta=refreshed["snapshot"],
                )
                result["checks"].append(assessed["check"])
                result["freshness"].update(assessed["freshness"])
        else:
            assessed = assess_market_data(
                base, system, symbols, target, required_sessions=sessions,
            )
            result["checks"].append(assessed["check"])
            result["freshness"].update(assessed["freshness"])
    elif not real_source:
        result["checks"].append(
            _check("market_data", CHECK_OK, "DATA_SKIPPED", "fixture source; uses fixture panel"),
        )

    if not skip_data and real_source and accounts:
        quotes_result = run_quotes_check(
            base, accounts, target, repair=repair, update=quote_updater,
        )
        result["checks"].append(quotes_result["check"])
        result["freshness"].update(quotes_result["freshness"])
        if quotes_result.get("refreshed"):
            result["actions"].append("quotes_synced")

    errors = [item for item in result["checks"] if item["level"] == CHECK_ERROR]
    warnings = [item for item in result["checks"] if item["level"] == CHECK_WARN]
    if errors:
        result["status"] = "blocked"
        result["blocked_code"] = errors[0]["code"]
        result["blocked_message"] = errors[0]["message"]
    elif warnings:
        result["status"] = "warnings"
    else:
        result["status"] = "ok"
    return result
