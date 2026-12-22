"""Latest holdings snapshot used by planning and reminders.

This is deliberately not an accounting ledger.  It stores only the current
cash balance and share quantities needed to calculate the next rebalance.
History contains prior snapshots, never a ledger of individual trades.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp
from .errors import fail
from .locks import file_lock

SCHEMA_VERSION = "1.0"
HOLDINGS_FILE = "holdings.json"
SYMBOL = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
POSITION = re.compile(r"^(\d{6})=(\d+)$")


@dataclass(frozen=True)
class Holdings:
    as_of: pd.Timestamp
    cash: float
    positions: dict[str, int]
    updated_at: str = ""
    notes: str = ""
    dates: dict[str, str] = field(default_factory=dict)
    products: dict[str, dict] = field(default_factory=dict)
    pending: dict[str, dict] = field(default_factory=dict)
    confirmation: dict = field(default_factory=dict)
    cash_confirmed: str = ""

    def confirmed(self, plan: dict) -> bool:
        return (self.confirmation.get("plan_hash") == plan["plan_hash"]
                or self.dates.get("FULL", str(self.as_of.date())) >= plan["effective_date"])


def snapshot_date(value) -> str:
    try:
        stamp = as_timestamp(value)
        if pd.isna(stamp):
            raise ValueError
        return str(stamp.date())
    except (ValueError, TypeError, OverflowError):
        fail("HOLDINGS_INVALID", f"invalid snapshot date: {value}")


def positive(value, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        fail("HOLDINGS_INVALID", f"invalid {label}")
    if isinstance(value, bool) or not math.isfinite(number) or number <= 0:
        fail("HOLDINGS_INVALID", f"{label} must be finite and positive")
    return number


def _entries(entries, day, pending=False):
    if not isinstance(entries, dict):
        fail("HOLDINGS_INVALID", "products and pending must be objects")
    result = {}
    for key, raw in entries.items():
        if not SYMBOL.fullmatch(key) or not isinstance(raw, dict):
            fail("HOLDINGS_INVALID", f"invalid product or pending id: {key}")
        item = dict(raw)
        kinds = ("buy", "sell") if pending else ("exchange", "otc", "value")
        if item.get("kind") not in kinds or not SYMBOL.fullmatch(str(item.get("asset", ""))):
            fail("HOLDINGS_INVALID", f"invalid mapping for {key}")
        item["asset"] = str(item["asset"])
        item["as_of"] = snapshot_date(item.get("as_of"))
        if item["as_of"] > day:
            fail("HOLDINGS_INVALID", "item date after snapshot")
        item["amount"] = positive(item.get("amount"), key)
        if item["kind"] == "exchange" and not item["amount"].is_integer():
            fail("HOLDINGS_INVALID", "exchange shares must be integers")
        if item["kind"] == "value":
            item["reference"] = positive(item.get("reference"), "reference price")
            item["reference_date"] = snapshot_date(item.get("reference_date"))
            if item["reference_date"] > item["as_of"]:
                fail("HOLDINGS_INVALID", "future reference price")
        result[key] = item
    return result


def holdings_path(root: str | Path, account_id: str) -> Path:
    return Path(root) / "accounts" / account_id / HOLDINGS_FILE


def _validated_positions(positions: dict[str, Any]) -> dict[str, int]:
    output: dict[str, int] = {}
    for raw_symbol, raw_shares in positions.items():
        symbol = str(raw_symbol)
        if not SYMBOL.match(symbol):
            fail("HOLDINGS_INVALID", f"invalid ETF code: {symbol}")
        if isinstance(raw_shares, bool):
            fail("HOLDINGS_INVALID", f"shares for {symbol} must be an integer")
        if isinstance(raw_shares, float) and not raw_shares.is_integer():
            fail("HOLDINGS_INVALID", f"shares for {symbol} must be an integer")
        try:
            shares = int(raw_shares)
        except (TypeError, ValueError):
            fail("HOLDINGS_INVALID", f"shares for {symbol} must be an integer")
        if shares < 0:
            fail("HOLDINGS_INVALID", f"shares for {symbol} cannot be negative")
        if shares:
            output[symbol] = shares
    return dict(sorted(output.items()))


def make_holdings(
    as_of: str | pd.Timestamp,
    cash: float,
    positions: dict[str, Any] | None = None,
    *,
    updated_at: str = "",
    notes: str = "",
    dates=None,
    products=None,
    pending=None,
    confirmation=None,
    cash_confirmed=None,
) -> Holdings:
    try:
        balance = float(cash)
    except (TypeError, ValueError, OverflowError):
        fail("HOLDINGS_INVALID", "cash must be a number")
    if isinstance(cash, bool) or not math.isfinite(balance) or balance < 0:
        fail("HOLDINGS_INVALID", "cash must be finite and non-negative")
    day = snapshot_date(as_of)
    shares = _validated_positions(positions or {})
    stamps = dict.fromkeys(["CASH", "FULL", *shares], day)
    if dates is not None:
        if not isinstance(dates, dict) or set(dates) != set(stamps):
            fail("HOLDINGS_INVALID", "invalid position dates")
        stamps = {k: snapshot_date(v) for k, v in dates.items()}
        if max(stamps.values()) > day:
            fail("HOLDINGS_INVALID", "future position date")
    entries = _entries({} if products is None else products, day)
    cash_confirmed = snapshot_date(cash_confirmed or stamps["CASH"])
    if cash_confirmed > stamps["CASH"]:
        fail("HOLDINGS_INVALID", "invalid cash confirmation date")
    if set(entries) & set(shares):
        fail("HOLDINGS_INVALID", "a product cannot also be a direct position")
    if confirmation is not None and (not isinstance(confirmation, dict) or (
        confirmation and (confirmation.get("status") not in ("executed", "partial", "skipped")
                          or not confirmation.get("plan_hash")
                          or snapshot_date(confirmation.get("date")) > day)
    )):
        fail("HOLDINGS_INVALID", "invalid confirmation")
    return Holdings(
        as_of=as_timestamp(day),
        cash=round(balance, 2),
        positions=shares,
        dates=stamps,
        products=entries,
        pending=_entries({} if pending is None else pending, day, pending=True),
        confirmation=confirmation or {},
        cash_confirmed=cash_confirmed,
        updated_at=updated_at,
        notes=str(notes or ""),
    )


def holdings_to_dict(holdings: Holdings) -> dict[str, Any]:
    return {
        "schema_version": "2.0" if holdings.products or holdings.pending else SCHEMA_VERSION,
        "as_of": holdings.as_of.strftime("%Y-%m-%d"),
        "cash": round(float(holdings.cash), 2),
        "positions": dict(sorted(holdings.positions.items())),
        "updated_at": holdings.updated_at,
        "notes": holdings.notes,
        "dates": holdings.dates or dict.fromkeys(["FULL", "CASH", *holdings.positions],
                                                  str(holdings.as_of.date())),
        "products": holdings.products,
        "pending": holdings.pending,
        "confirmation": holdings.confirmation,
        "cash_confirmed": holdings.cash_confirmed or str(holdings.as_of.date()),
    }


def load_holdings(path: str | Path) -> Holdings:
    file = Path(path)
    if not file.exists():
        fail("HOLDINGS_MISSING", f"holdings snapshot not found: {file}")
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail("HOLDINGS_INVALID", f"holdings snapshot is not valid JSON: {exc}")
    if not isinstance(raw, dict):
        fail("HOLDINGS_INVALID", "holdings snapshot must be a JSON object")
    positions = raw.get("positions")
    if not isinstance(positions, dict):
        fail("HOLDINGS_INVALID", "holdings.positions must be an object")
    if "as_of" not in raw:
        fail("HOLDINGS_INVALID", "holdings.as_of is required")
    return make_holdings(
        raw["as_of"],
        raw.get("cash"),
        positions,
        updated_at=str(raw.get("updated_at") or ""),
        notes=str(raw.get("notes") or ""),
        dates=raw.get("dates"),
        products=raw.get("products"),
        pending=raw.get("pending"),
        confirmation=raw.get("confirmation"),
        cash_confirmed=raw.get("cash_confirmed"),
    )


def save_holdings(path: str | Path, holdings: Holdings, *, expected: str | None = None) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f".{file.name}.{uuid.uuid4().hex}.tmp")
    lock = file.with_name(".holdings.lock")
    try:
        with file_lock(
            lock,
            busy_code="HOLDINGS_BUSY",
            busy_message="another holdings update is in progress",
        ):
            if expected is not None and holdings_hash(load_holdings(file)) != expected:
                fail("HOLDINGS_STALE", "snapshot changed, reload before updating")
            temporary.write_text(
                json.dumps(holdings_to_dict(holdings), ensure_ascii=False, indent=2, sort_keys=True,
                           allow_nan=False) + "\n", encoding="utf-8")
            if file.exists():
                history = file.parent / "history"
                history.mkdir(exist_ok=True)
                name = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex[:8]
                (history / f"{name}.json").write_bytes(file.read_bytes())
            os.replace(temporary, file)
    finally:
        temporary.unlink(missing_ok=True)
    return file


def historical_holdings(path: Path, name: str) -> Holdings:
    if not re.fullmatch(r"\d{8}-\d{6}-\d{6}-[a-f0-9]{8}\.json", name):
        fail("HOLDINGS_INVALID", "use a filename from holdings history")
    return load_holdings(path.parent / "history" / name)


def restore_holdings(path: Path, name: str) -> Holdings:
    old = historical_holdings(path, name)
    restored = replace(old, updated_at=datetime.now().astimezone().isoformat(timespec="seconds"))
    save_holdings(path, restored)
    return restored


def holdings_hash(holdings: Holdings) -> str:
    canonical = holdings_to_dict(holdings)
    for key in ("updated_at", "notes", "schema_version"):
        canonical.pop(key)
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def held_assets(holdings: Holdings) -> set[str]:
    """Strategy-asset directions touched by direct, mapped or pending holdings."""
    return (
        set(holdings.positions)
        | {item["asset"] for item in holdings.products.values()}
        | {item["asset"] for item in holdings.pending.values()}
    )


def parse_positions(values: Iterable[str]) -> dict[str, int]:
    positions: dict[str, int] = {}
    for value in values:
        match = POSITION.match(str(value).strip())
        if not match:
            fail("HOLDINGS_INVALID", f"position must use CODE=SHARES: {value}")
        symbol, shares = match.groups()
        if symbol in positions:
            fail("HOLDINGS_INVALID", f"duplicate position: {symbol}")
        positions[symbol] = int(shares)
    return positions


def replace_holdings(
    path: str | Path,
    *,
    as_of: str | pd.Timestamp,
    cash: float,
    positions: dict[str, Any] | None = None,
    notes: str = "",
) -> Holdings:
    holdings = make_holdings(
        as_of,
        cash,
        positions,
        updated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        notes=notes,
    )
    save_holdings(path, holdings)
    return holdings


def weights_at(holdings: Holdings, prices: pd.Series, universe: Iterable[str]) -> dict[str, float]:
    symbols = list(universe)
    equity = float(holdings.cash)
    values: dict[str, float] = {}
    for symbol in symbols:
        if symbol not in prices.index or not float(prices[symbol]) > 0:
            fail("DATA_INVALID", f"missing positive price for {symbol}")
        value = holdings.positions.get(symbol, 0) * float(prices[symbol])
        values[symbol] = value
        equity += value
    if equity <= 0:
        fail("HOLDINGS_INVALID", "portfolio equity must be positive")
    result = {symbol: values[symbol] / equity for symbol in symbols}
    result["CASH"] = float(holdings.cash) / equity
    return result
