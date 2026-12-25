"""Append-only external cash-flow ledger for one account.

Only money that crosses the portfolio boundary (bank <-> brokerage / fund
account) belongs here.  Trades, subscriptions, redemptions in transit, fees
and dividends are internal movements: they change holdings but never appear
as external flows.  Entries are append-only; a mistake is corrected by
appending a reversal (``void``) entry on the same date, never by editing or
deleting history.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp, shanghai_today
from .config import load_account
from .errors import InvVolError, fail
from .fsutil import atomic_write_text
from .holdings import (
    Holdings,
    holdings_path,
    holdings_to_dict,
    load_holdings,
    make_holdings,
    save_holdings,
    snapshot_date,
)
from .locks import file_lock

SCHEMA_VERSION = 1
LEDGER_FILE = "cashflows.json"
SOURCES = {"manual", "agent", "bot"}
REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
HISTORY_NAME = re.compile(r"^\d{8}-\d{6}-\d{6}-[a-f0-9]{8}\.json$")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ledger_path(root: str | Path, account_id: str) -> Path:
    return Path(root) / "accounts" / account_id / "state" / LEDGER_FILE


def _amount(value: Any, label: str = "amount") -> float:
    if isinstance(value, bool):
        fail("CASHFLOW_INVALID", f"{label} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        fail("CASHFLOW_INVALID", f"{label} must be a number")
    if not math.isfinite(number):
        fail("CASHFLOW_INVALID", f"{label} must be finite")
    number = round(number, 2)
    if abs(number) < 0.005:
        fail("CASHFLOW_INVALID", f"{label} must be non-zero")
    return number


def _positive(value: Any, label: str) -> float:
    number = _amount(value, label)
    if number <= 0:
        fail("CASHFLOW_INVALID", f"{label} must be positive")
    return number


def _clean_entry(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        fail("CASHFLOW_INVALID", f"cashflow entry #{index} must be an object")
    entry = dict(raw)
    entry_id = str(entry.get("id") or "")
    if not entry_id:
        fail("CASHFLOW_INVALID", f"cashflow entry #{index} is missing id")
    try:
        day = snapshot_date(entry.get("date"))
    except InvVolError:
        fail("CASHFLOW_INVALID", f"cashflow entry {entry_id} has an invalid date")
    amount = _amount(entry.get("amount"), f"cashflow entry {entry_id} amount")
    source = str(entry.get("source") or "manual")
    if source not in SOURCES:
        fail("CASHFLOW_INVALID", f"cashflow entry {entry_id} has unknown source: {source}")
    cleaned: dict[str, Any] = {
        "id": entry_id,
        "date": day,
        "amount": amount,
        "note": str(entry.get("note") or ""),
        "source": source,
        "request_id": str(entry.get("request_id") or ""),
        "recorded_at": str(entry.get("recorded_at") or ""),
    }
    if entry.get("void_of"):
        cleaned["void_of"] = str(entry["void_of"])
    if "cash_applied" in entry:
        cleaned["cash_applied"] = bool(entry["cash_applied"])
    if "cash_applied_amount" in entry:
        cleaned["cash_applied_amount"] = _amount(
            entry["cash_applied_amount"], f"cashflow entry {entry_id} cash_applied_amount"
        )
    return cleaned


def load_ledger(path: str | Path, *, account: str | None = None) -> dict[str, Any]:
    file = Path(path)
    if not file.exists():
        return {
            "version": SCHEMA_VERSION,
            "account": account or "",
            "updated_at": "",
            "opening": {},
            "entries": [],
        }
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail("CASHFLOW_INVALID", f"cannot read cashflow ledger {file}: {exc}")
    if not isinstance(raw, dict):
        fail("CASHFLOW_INVALID", "cashflow ledger must be a JSON object")
    try:
        version = int(raw.get("version", SCHEMA_VERSION))
    except (TypeError, ValueError):
        fail("CASHFLOW_INVALID", "invalid cashflow ledger version")
    if version != SCHEMA_VERSION:
        fail("CASHFLOW_INVALID", f"unsupported cashflow ledger version: {version}")
    stored = str(raw.get("account") or "")
    if account and stored and stored != account:
        fail("CASHFLOW_INVALID", f"cashflow ledger belongs to account {stored}, not {account}")
    entries_raw = raw.get("entries") or []
    if not isinstance(entries_raw, list):
        fail("CASHFLOW_INVALID", "cashflow entries must be a list")
    entries = [_clean_entry(item, index) for index, item in enumerate(entries_raw)]
    raw_opening = raw.get("opening") or {}
    if raw_opening:
        if not isinstance(raw_opening, dict):
            fail("CASHFLOW_INVALID", "cashflow opening must be an object")
        try:
            opening_day = snapshot_date(raw_opening.get("date"))
        except InvVolError:
            fail("CASHFLOW_INVALID", "cashflow opening has an invalid date")
        opening = {
            "date": opening_day,
            "equity": _positive(raw_opening.get("equity"), "opening equity"),
            "note": str(raw_opening.get("note") or ""),
            "recorded_at": str(raw_opening.get("recorded_at") or ""),
        }
    else:
        opening = {}
    return {
        "version": SCHEMA_VERSION,
        "account": account or stored,
        "updated_at": str(raw.get("updated_at") or ""),
        "opening": opening,
        "entries": entries,
    }


def ledger_hash(ledger: dict[str, Any]) -> str:
    payload = {
        "opening": ledger.get("opening") or {},
        "entries": ledger.get("entries") or [],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _write_ledger(path: Path, ledger: dict[str, Any], *, account: str) -> dict[str, Any]:
    updated = {
        "version": SCHEMA_VERSION,
        "account": account,
        "updated_at": _now(),
        "opening": ledger.get("opening") or {},
        "entries": list(ledger.get("entries") or []),
    }
    atomic_write_text(path, json.dumps(updated, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return updated


def _next_id(day: str, existing: set[str]) -> str:
    while True:
        candidate = f"cf-{day.replace('-', '')}-{uuid.uuid4().hex[:8]}"
        if candidate not in existing:
            return candidate


def _previous_snapshot_day(account_dir: Path, current_day: str) -> str | None:
    history = account_dir / "history"
    if not history.is_dir():
        return None
    days: list[str] = []
    for file in history.glob("*.json"):
        if not HISTORY_NAME.match(file.name):
            continue
        try:
            snapshot = load_holdings(file)
        except InvVolError:
            continue
        day = str(snapshot.as_of.date())
        if day < current_day:
            days.append(day)
    return max(days) if days else None


def _ensure_outside_snapshot(
    root: Path, account_id: str, day: str, *, already_in_cash: bool = False
) -> None:
    path = holdings_path(root, account_id)
    if not path.exists():
        return
    current = load_holdings(path)
    current_day = str(current.as_of.date())
    if day <= current_day and not already_in_cash:
        fail(
            "CASHFLOW_INVALID",
            f"flow date {day} is on or before the latest holdings snapshot ({current_day}); "
            "pass --already-in-cash if that snapshot cash already includes this flow, "
            "otherwise report the real balances with holdings update first",
        )
    if day > current_day and already_in_cash:
        fail(
            "CASHFLOW_INVALID",
            f"flow date {day} is after the latest holdings snapshot ({current_day}); "
            "it cannot already be included in snapshot cash",
        )


def _prepare_cash_update(root: Path, account_id: str, day: str, amount: float) -> Holdings:
    path = holdings_path(root, account_id)
    if not path.exists():
        fail("HOLDINGS_MISSING", f"holdings snapshot not found: {path}")
    old = load_holdings(path)
    old_day = str(old.as_of.date())
    previous = _previous_snapshot_day(path.parent, old_day)
    if previous and day <= previous:
        fail(
            "CASHFLOW_INVALID",
            f"flow date {day} is not after the previous holdings snapshot ({previous}); "
            "update the snapshot to the real balances first or use the actual transfer date",
        )
    if day <= old_day:
        fail(
            "CASHFLOW_INVALID",
            f"flow date {day} is on or before the latest holdings snapshot ({old_day}); "
            "that snapshot cash may already include this flow — pass --already-in-cash instead "
            "of --also-cash, or report the real balances with holdings update first",
        )
    cash = round(old.cash + amount, 2)
    if not math.isfinite(cash) or cash < 0:
        fail("HOLDINGS_INVALID", f"cash after flow would be negative: {cash:.2f}")
    snapshot_day = max(old_day, day)
    dates = dict(old.dates)
    dates["CASH"] = snapshot_day
    return make_holdings(
        snapshot_day,
        cash,
        old.positions,
        updated_at=datetime.now().astimezone().isoformat(timespec="microseconds"),
        notes=old.notes,
        dates=dates,
        products=old.products,
        pending=old.pending,
        confirmation=old.confirmation,
        cash_confirmed=old.cash_confirmed,
    )


def _prepare_void_cash_update(root: Path, account_id: str, original: dict[str, Any]) -> Holdings:
    path = holdings_path(root, account_id)
    if not path.exists():
        fail("HOLDINGS_MISSING", f"holdings snapshot not found: {path}")
    old = load_holdings(path)
    old_day = str(old.as_of.date())
    applied_amount = float(original.get("cash_applied_amount", original["amount"]))
    if original["date"] > old_day:
        fail(
            "CASHFLOW_INVALID",
            f"original flow {original['id']} is dated {original['date']}, after the latest holdings "
            f"snapshot ({old_day}); snapshot cash does not include it, omit --also-cash",
        )
    cash = round(old.cash - applied_amount, 2)
    if not math.isfinite(cash) or cash < 0:
        fail("HOLDINGS_INVALID", f"cash after reversal would be negative: {cash:.2f}")
    dates = dict(old.dates)
    dates["CASH"] = old_day
    return make_holdings(
        old_day,
        cash,
        old.positions,
        updated_at=datetime.now().astimezone().isoformat(timespec="microseconds"),
        notes=old.notes,
        dates=dates,
        products=old.products,
        pending=old.pending,
        confirmation=old.confirmation,
        cash_confirmed=old.cash_confirmed,
    )


def add_flow(
    root: str | Path,
    account_id: str,
    *,
    date_value: str | pd.Timestamp | None = None,
    amount: float,
    note: str = "",
    source: str = "manual",
    request_id: str = "",
    expected_hash: str | None = None,
    also_cash: bool = False,
    already_in_cash: bool = False,
) -> dict[str, Any]:
    """Append one external flow; positive = money in, negative = money out.

    ``request_id`` makes retries idempotent: a repeated call returns the
    original entry with ``duplicate: true`` and changes nothing.  With
    ``also_cash`` the current holdings snapshot cash is updated in the same
    operation so the ledger and snapshot stay consistent.  ``already_in_cash``
    records a flow that the latest snapshot cash already reflects (for example
    the user reported balances before remembering the transfer).
    """
    root = Path(root)
    load_account(root, account_id)
    day = snapshot_date(date_value or shanghai_today().isoformat())
    if as_timestamp(day) > pd.Timestamp(shanghai_today()):
        fail("CASHFLOW_INVALID", f"flow date cannot be in the future: {day}")
    value = _amount(amount)
    source = str(source or "manual")
    if source not in SOURCES:
        fail("CASHFLOW_INVALID", f"unknown flow source: {source}")
    if also_cash and already_in_cash:
        fail("CASHFLOW_INVALID", "--also-cash and --already-in-cash are mutually exclusive")
    request_id = str(request_id or "").strip()
    if request_id and not REQUEST_ID.fullmatch(request_id):
        fail("CASHFLOW_INVALID", "request id must match [A-Za-z0-9._:-]{1,64}")
    path = ledger_path(root, account_id)
    lock = path.with_name(".cashflows.lock")
    with file_lock(
        lock,
        busy_code="CASHFLOW_BUSY",
        busy_message="another cashflow update is in progress",
    ):
        ledger = load_ledger(path, account=account_id)
        entries = ledger["entries"]
        if request_id:
            existing = next((item for item in entries if item.get("request_id") == request_id), None)
            if existing:
                if existing["date"] != day or abs(float(existing["amount"]) - value) > 0.005:
                    fail(
                        "CASHFLOW_INVALID",
                        f"request id {request_id} was already used with date {existing['date']}, "
                        f"amount {existing['amount']:.2f}; use a new request_id for a different flow",
                    )
                return {
                    "account": account_id,
                    "entry": existing,
                    "duplicate": True,
                    "ledger_hash": ledger_hash(ledger),
                    "holdings": None,
                }
        if expected_hash is not None and ledger_hash(ledger) != expected_hash:
            fail("CASHFLOW_STALE", "cashflow ledger changed, reload before updating")
        prepared: Holdings | None = None
        if also_cash:
            prepared = _prepare_cash_update(root, account_id, day, value)
        else:
            _ensure_outside_snapshot(root, account_id, day, already_in_cash=already_in_cash)
        entry = {
            "id": _next_id(day, {item["id"] for item in entries}),
            "date": day,
            "amount": value,
            "note": str(note or ""),
            "source": source,
            "request_id": request_id,
            "recorded_at": _now(),
        }
        if also_cash or already_in_cash:
            # Remember that this flow's amount is reflected in snapshot cash, so
            # void_flow can reverse it automatically without relying on a flag.
            entry["cash_applied"] = True
            entry["cash_applied_amount"] = value
        previous_text = path.read_text(encoding="utf-8") if path.exists() else None
        updated = _write_ledger(path, {**ledger, "entries": [*entries, entry]}, account=account_id)
        if prepared is not None:
            try:
                save_holdings(holdings_path(root, account_id), prepared)
            except BaseException:
                if previous_text is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write_text(path, previous_text)
                raise
        return {
            "account": account_id,
            "entry": entry,
            "duplicate": False,
            "ledger_hash": ledger_hash(updated),
            "holdings": holdings_to_dict(prepared) if prepared is not None else None,
        }


def void_flow(
    root: str | Path,
    account_id: str,
    entry_id: str,
    *,
    note: str = "",
    expected_hash: str | None = None,
    also_cash: bool = False,
) -> dict[str, Any]:
    """Cancel a ledger entry by appending an equal opposite entry on the same date.

    If the original entry recorded ``cash_applied`` (it was synced into holdings
    snapshot cash via ``--also-cash`` or ``--already-in-cash``), the snapshot cash
    is reversed automatically in the same lock.  ``also_cash`` is kept for legacy
    entries written before ``cash_applied`` existed.
    """
    root = Path(root)
    load_account(root, account_id)
    target = str(entry_id or "").strip()
    if not target:
        fail("CASHFLOW_INVALID", "flow id is required")
    path = ledger_path(root, account_id)
    lock = path.with_name(".cashflows.lock")
    with file_lock(
        lock,
        busy_code="CASHFLOW_BUSY",
        busy_message="another cashflow update is in progress",
    ):
        ledger = load_ledger(path, account=account_id)
        entries = ledger["entries"]
        original = next((item for item in entries if item["id"] == target), None)
        if original is None:
            fail("CASHFLOW_INVALID", f"unknown cashflow id: {target}")
        if original.get("void_of"):
            fail("CASHFLOW_INVALID", "cannot void a reversal entry")
        if any(item.get("void_of") == target for item in entries):
            fail("CASHFLOW_INVALID", f"cashflow already voided: {target}")
        if expected_hash is not None and ledger_hash(ledger) != expected_hash:
            fail("CASHFLOW_STALE", "cashflow ledger changed, reload before updating")
        cash_reversed = bool(original.get("cash_applied")) or also_cash
        prepared = _prepare_void_cash_update(root, account_id, original) if cash_reversed else None
        reversal = {
            "id": _next_id(original["date"], {item["id"] for item in entries}),
            "date": original["date"],
            "amount": -float(original["amount"]),
            "note": str(note or f"冲正 {original.get('note') or target}"),
            "source": "manual",
            "request_id": f"void:{target}",
            "recorded_at": _now(),
            "void_of": target,
        }
        previous_text = path.read_text(encoding="utf-8") if path.exists() else None
        updated = _write_ledger(path, {**ledger, "entries": [*entries, reversal]}, account=account_id)
        if prepared is not None:
            try:
                save_holdings(holdings_path(root, account_id), prepared)
            except BaseException:
                if previous_text is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write_text(path, previous_text)
                raise
        return {
            "account": account_id,
            "original": original,
            "void": reversal,
            "cash_reversed": cash_reversed,
            "ledger_hash": ledger_hash(updated),
            "holdings": holdings_to_dict(prepared) if prepared is not None else None,
        }


def set_opening(
    root: str | Path,
    account_id: str,
    *,
    date_value: str | pd.Timestamp | None = None,
    equity: float,
    note: str = "",
    expected_hash: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Record the one-time tracking start date and its equity.

    Flows dated on or before the opening date are folded into that opening
    capital; only later flows enter TWRR / MWRR.
    """
    root = Path(root)
    load_account(root, account_id)
    day = snapshot_date(date_value or shanghai_today().isoformat())
    if as_timestamp(day) > pd.Timestamp(shanghai_today()):
        fail("CASHFLOW_INVALID", f"opening date cannot be in the future: {day}")
    value = _positive(equity, "opening equity")
    path = ledger_path(root, account_id)
    lock = path.with_name(".cashflows.lock")
    with file_lock(
        lock,
        busy_code="CASHFLOW_BUSY",
        busy_message="another cashflow update is in progress",
    ):
        ledger = load_ledger(path, account=account_id)
        if ledger["opening"] and not force:
            fail(
                "CASHFLOW_INVALID",
                f"opening already set ({ledger['opening'].get('date')}); pass --force to replace",
            )
        if expected_hash is not None and ledger_hash(ledger) != expected_hash:
            fail("CASHFLOW_STALE", "cashflow ledger changed, reload before updating")
        opening = {
            "date": day,
            "equity": value,
            "note": str(note or ""),
            "recorded_at": _now(),
        }
        updated = _write_ledger(path, {**ledger, "opening": opening}, account=account_id)
        return {"account": account_id, "opening": opening, "ledger_hash": ledger_hash(updated)}


def describe_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Annotate entries with active / voided / void status in chronological order."""
    voided = {item["void_of"] for item in entries if item.get("void_of")}
    rows = []
    for entry in entries:
        if entry.get("void_of"):
            status = "void"
        elif entry["id"] in voided:
            status = "voided"
        else:
            status = "active"
        rows.append({**entry, "status": status})
    return sorted(rows, key=lambda item: (item["date"], item.get("recorded_at") or "", item["id"]))


def net_flow(entries: list[dict[str, Any]]) -> float:
    return round(sum(float(item["amount"]) for item in entries), 2)


def list_flows(root: str | Path, account_id: str) -> dict[str, Any]:
    root = Path(root)
    load_account(root, account_id)
    ledger = load_ledger(ledger_path(root, account_id), account=account_id)
    rows = describe_entries(ledger["entries"])
    active = [row for row in rows if row["status"] == "active"]
    return {
        "account": account_id,
        "opening": ledger["opening"],
        "ledger_hash": ledger_hash(ledger),
        "entry_count": len(rows),
        "active_count": len(active),
        "net_flow": net_flow(active),
        "entries": rows,
    }
