"""Latest holdings snapshot used by planning and reminders.

This is deliberately not an accounting ledger.  It stores only the current
cash balance and share quantities needed to calculate the next rebalance.
Intermediate fills, average cost and realized P&L may be omitted by design.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp
from .errors import fail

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
) -> Holdings:
    try:
        balance = float(cash)
    except (TypeError, ValueError):
        fail("HOLDINGS_INVALID", "cash must be a number")
    if not math.isfinite(balance) or balance < 0:
        fail("HOLDINGS_INVALID", "cash must be finite and non-negative")
    return Holdings(
        as_of=as_timestamp(as_of),
        cash=round(balance, 2),
        positions=_validated_positions(positions or {}),
        updated_at=updated_at,
        notes=str(notes or ""),
    )


def holdings_to_dict(holdings: Holdings) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": holdings.as_of.strftime("%Y-%m-%d"),
        "cash": round(float(holdings.cash), 2),
        "positions": dict(sorted(holdings.positions.items())),
        "updated_at": holdings.updated_at,
        "notes": holdings.notes,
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
    )


def save_holdings(path: str | Path, holdings: Holdings) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f".{file.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(holdings_to_dict(holdings), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, file)
    return file


def holdings_hash(holdings: Holdings) -> str:
    canonical = {
        "as_of": holdings.as_of.strftime("%Y-%m-%d"),
        "cash": round(float(holdings.cash), 2),
        "positions": dict(sorted(holdings.positions.items())),
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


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
