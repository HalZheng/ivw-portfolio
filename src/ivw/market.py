"""Market data providers, SQLite store, and snapshots."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from . import __version__
from .calendar import require_market_closed
from .data import build_total_return, sha256_file
from .errors import InvVolError, fail
from .fsutil import atomic_write_text

TENCENT_URL = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"
TENCENT_QFQ_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
EASTMONEY_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
USER_AGENT = "Mozilla/5.0 (compatible; ivw/0.1)"


def _prefix(symbol: str, exchange: str | None = None) -> str:
    """Resolve the market prefix from assets.yaml, falling back to the code rule."""
    if exchange is not None:
        code = str(exchange).strip().lower()
        if code not in {"sh", "sz"}:
            fail("CONFIG_INVALID", f"unknown exchange for {symbol}: {exchange}")
        return code
    return "sh" if symbol[0] in "569" else "sz"


def _exchange_for(symbol: str, exchanges: dict[str, str] | None) -> str | None:
    """Return the registered exchange, refusing silent inference when assets are supplied."""
    if exchanges is None:
        return None
    exchange = exchanges.get(symbol)
    if not exchange:
        fail(
            "CONFIG_INVALID",
            f"asset {symbol} is not registered in config/assets.yaml; add its exchange before fetching",
        )
    return exchange


def _secid(symbol: str, exchange: str | None = None) -> str:
    return f"{'1' if _prefix(symbol, exchange) == 'sh' else '0'}.{symbol}"


def _timestamp(value: str | date | pd.Timestamp) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_localize(None)
    return stamp.normalize()


def _http_json(url: str, timeout: int = 60, retries: int = 3) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(2 ** attempt)
    fail("DATA_FETCH_FAILED", f"request failed: {url} ({last_error})")


def fetch_tencent(
    symbol: str,
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    exchange: str | None = None,
) -> pd.DataFrame:
    start_ts = _timestamp(start)
    end_ts = _timestamp(end)
    cursor = end_ts
    frames: list[pd.DataFrame] = []
    prefix = _prefix(symbol, exchange)
    for _ in range(20):
        param = f"{prefix}{symbol},day,,{cursor.strftime('%Y-%m-%d')},640"
        url = f"{TENCENT_URL}?param={urllib.parse.quote(param)}"
        payload = _http_json(url)
        data = payload.get("data") or {}
        block = data.get(f"{prefix}{symbol}") or {}
        rows = block.get("day") or block.get("qfqday") or []
        if not rows:
            break
        frame = pd.DataFrame(
            [row[:6] for row in rows],
            columns=["date", "open", "close", "high", "low", "volume"],
        )
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
        for column in ("open", "close", "high", "low", "volume"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame = frame[(frame["date"] >= start_ts) & (frame["date"] <= end_ts)]
        frames.append(frame)
        oldest = pd.to_datetime(rows[0][0]).normalize()
        if oldest <= start_ts or len(rows) < 640:
            break
        cursor = oldest - timedelta(days=1)
    if not frames:
        fail("DATA_FETCH_FAILED", f"tencent returned no bars for {symbol}")
    result = pd.concat(frames, ignore_index=True).drop_duplicates("date").sort_values("date")
    result["amount"] = float("nan")
    return result[["date", "open", "high", "low", "close", "volume", "amount"]]


def fetch_tencent_qfq(
    symbol: str,
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    exchange: str | None = None,
) -> pd.DataFrame:
    start_ts = _timestamp(start)
    end_ts = _timestamp(end)
    cursor = end_ts
    frames: list[pd.DataFrame] = []
    prefix = _prefix(symbol, exchange)
    for _ in range(20):
        param = f"{prefix}{symbol},day,,{cursor.strftime('%Y-%m-%d')},640,qfq"
        url = f"{TENCENT_QFQ_URL}?param={urllib.parse.quote(param)}"
        payload = _http_json(url)
        data = payload.get("data") or {}
        block = data.get(f"{prefix}{symbol}") or {}
        rows = block.get("qfqday") or block.get("day") or []
        if not rows:
            break
        frame = pd.DataFrame(
            [row[:6] for row in rows],
            columns=["date", "open", "close", "high", "low", "volume"],
        )
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
        for column in ("open", "close", "high", "low", "volume"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame = frame[(frame["date"] >= start_ts) & (frame["date"] <= end_ts)]
        frames.append(frame)
        oldest = pd.to_datetime(rows[0][0]).normalize()
        if oldest <= start_ts or len(rows) < 640:
            break
        cursor = oldest - timedelta(days=1)
    if not frames:
        fail("DATA_FETCH_FAILED", f"tencent qfq returned no bars for {symbol}")
    return pd.concat(frames, ignore_index=True).drop_duplicates("date").sort_values("date")[["date", "open", "high", "low", "close", "volume"]]


def detect_dividends(
    symbol: str,
    raw: pd.DataFrame,
    qfq: pd.DataFrame,
    *,
    threshold: float = 0.0005,
) -> pd.DataFrame:
    """Infer cash dividends and clear forward splits from raw/qfq prices.

    A split makes the qfq/raw ratio jump just like a dividend, but usually by
    hundreds of percent.  Large jumps are therefore never booked as cash
    dividends automatically: clear integer splits are labelled ``split`` and
    anything else is returned as ``review`` for manual classification.
    """
    merged = raw[["date", "close"]].merge(
        qfq[["date", "close"]], on="date", suffixes=("_raw", "_qfq")
    ).sort_values("date")
    if len(merged) < 2:
        return pd.DataFrame()
    merged["ratio"] = merged["close_qfq"] / merged["close_raw"]
    merged["jump"] = merged["ratio"].pct_change()
    merged["cash"] = merged["close_raw"] * merged["jump"]
    merged["raw_ratio"] = merged["close_raw"].shift(1) / merged["close_raw"]
    merged["qfq_return"] = merged["close_qfq"].pct_change()
    # Tencent often subtracts a fixed amount from each historical quote.
    # In these stretches a changing price moves qfq/raw even on ordinary days.
    spread = merged["close_qfq"] - merged["close_raw"]
    change = spread.diff().round(6)
    moving = (spread.shift().abs() > .001) & (merged["close_raw"].diff().abs() > 1e-6)
    additive = moving.sum() >= 5 and (change[moving] == 0).mean() > .8
    if additive:
        ordinary = merged["jump"].abs() <= .50
        merged.loc[ordinary, "cash"] = change[ordinary]
        merged.loc[ordinary, "jump"] = change[ordinary] / merged.loc[ordinary, "close_raw"]

    # Before an integer split, rounding qfq to .001 can look like many small
    # dividends. Ignore only jumps explained by rounding on BOTH quotes.
    nearest = merged["raw_ratio"].round()
    split = ((merged["jump"] > .50) & (nearest >= 2)
             & ((merged["raw_ratio"] / nearest - 1).abs() <= .05)
             & (merged["qfq_return"].abs() <= .15))
    factor = nearest.where(split, 1.).iloc[::-1].cumprod().iloc[::-1].shift(-1, fill_value=1.)
    residual = (merged["close_qfq"] * factor - merged["close_raw"]).abs()
    rounded = (factor > 1) & (residual <= .000501 * factor)
    merged.loc[rounded & rounded.shift(fill_value=False) & ~split, "cash"] = 0.
    # For a possible fractional conversion the prior adjustment factor is
    # unknown. Require manual review of that entire earlier interval.
    merged["review"] = (merged["jump"].abs() > .50) & ~split
    if not additive and len(merged) >= 6:
        uncertain = (merged["jump"].abs() > .05) & ~split
        merged["review"] |= uncertain
        before = uncertain.iloc[::-1].cummax().iloc[::-1]
        merged.loc[before & ~split, "cash"] = 0.
        # The segment after the last conversion can use additive adjustment
        # even when the older prices used a multiplier.
        later = moving & ~before
        if uncertain.any() and later.sum() >= 5 and (change[later] == 0).mean() > .8:
            ordinary = ~before & ~split
            merged.loc[ordinary, "cash"] = change[ordinary]
            merged.loc[ordinary, "jump"] = change[ordinary] / merged.loc[ordinary, "close_raw"]
    merged["split_factor"] = nearest.where(split, 0)
    events = merged[
        ((merged["jump"] > threshold) & (merged["cash"] > 0.001))
        | merged["review"] | split
    ]
    rows = []
    for row in events.itertuples():
        if row.review or row.split_factor:
            if row.split_factor:
                rows.append({
                    "symbol": symbol,
                    "event_type": "split",
                    "ex_date": row.date.strftime("%Y-%m-%d"),
                    "cash_per_share": None,
                    "ratio": float(row.split_factor),
                    "source": "tencent_qfq_raw_inferred_split",
                })
            else:
                rows.append({
                    "symbol": symbol,
                    "event_type": "review",
                    "ex_date": row.date.strftime("%Y-%m-%d"),
                    "cash_per_share": None,
                    "ratio": None,
                    "source": "tencent_qfq_raw_unclassified_jump",
                })
            continue
        rows.append({
            "symbol": symbol,
            "event_type": "cash_dividend",
            "ex_date": row.date.strftime("%Y-%m-%d"),
            "cash_per_share": round(float(row.cash), 4),
            "ratio": None,
            "source": "tencent_qfq_raw",
        })
    return pd.DataFrame(rows)


def detect_actions(
    db_path: str | Path,
    symbols: list[str] | tuple[str, ...],
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    *,
    threshold: float = 0.0005,
    exchanges: dict[str, str] | None = None,
) -> pd.DataFrame:
    long = read_bars_long(db_path, symbols, start, end)
    frames: list[pd.DataFrame] = []
    for symbol in symbols:
        raw = long[long["symbol"] == symbol][["date", "close"]]
        if raw.empty:
            continue
        exchange = _exchange_for(symbol, exchanges)
        try:
            qfq = fetch_tencent_qfq(symbol, start, end, exchange)
        except Exception as exc:
            raise InvVolError("DATA_FETCH_FAILED", f"{symbol}: qfq fetch failed ({exc})") from exc
        detected = detect_dividends(symbol, raw, qfq, threshold=threshold)
        if not detected.empty:
            frames.append(detected)
    if not frames:
        return pd.DataFrame(columns=["symbol", "event_type", "ex_date", "cash_per_share", "ratio", "source"])
    return pd.concat(frames, ignore_index=True).sort_values(["ex_date", "symbol"])


def fetch_eastmoney(
    symbol: str,
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    exchange: str | None = None,
) -> pd.DataFrame:
    start_ts = _timestamp(start)
    end_ts = _timestamp(end)
    params = {
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "ut": "7eea3edcaed734bea9cbfc24409ed989",
        "klt": "101",
        "fqt": "0",
        "beg": start_ts.strftime("%Y%m%d"),
        "end": end_ts.strftime("%Y%m%d"),
        "secid": _secid(symbol, exchange),
    }
    url = f"{EASTMONEY_URL}?{urllib.parse.urlencode(params)}"
    payload = _http_json(url)
    block = payload.get("data") or {}
    rows = block.get("klines") or []
    if not rows:
        fail("DATA_FETCH_FAILED", f"eastmoney returned no bars for {symbol}")
    parsed = []
    for row in rows:
        fields = str(row).split(",")
        parsed.append(fields[:7])
    frame = pd.DataFrame(
        parsed,
        columns=["date", "open", "close", "high", "low", "volume", "amount"],
    )
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    for column in ("open", "close", "high", "low", "volume", "amount"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame[(frame["date"] >= start_ts) & (frame["date"] <= end_ts)].sort_values("date")


@contextmanager
def _connect(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def create_schema(db_path: str | Path) -> None:
    with _connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS bars(
              symbol TEXT NOT NULL,
              date TEXT NOT NULL,
              open REAL, high REAL, low REAL, close REAL,
              volume REAL, amount REAL,
              source TEXT NOT NULL,
              fetched_at TEXT NOT NULL,
              PRIMARY KEY(symbol, date)
            );
            CREATE TABLE IF NOT EXISTS actions(
              symbol TEXT NOT NULL,
              event_type TEXT NOT NULL,
              ex_date TEXT NOT NULL,
              record_date TEXT,
              pay_date TEXT,
              cash_per_share REAL,
              ratio REAL,
              source TEXT,
              confirmed INTEGER NOT NULL DEFAULT 1,
              PRIMARY KEY(symbol, event_type, ex_date)
            );
            CREATE TABLE IF NOT EXISTS fetch_log(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              symbol TEXT, started_at TEXT, status TEXT, rows INTEGER, error TEXT
            );
            CREATE TABLE IF NOT EXISTS action_seed_keys(
              symbol TEXT NOT NULL,
              event_type TEXT NOT NULL,
              ex_date TEXT NOT NULL,
              PRIMARY KEY(symbol, event_type, ex_date)
            );
            """
        )


def _replace_seed_actions(connection: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> None:
    """Replace only the rows previously managed by the seed file.

    Rows added through ``data actions import`` must survive a later seed refresh;
    only keys recorded in ``action_seed_keys`` are removed when they disappear
    from the seed.
    """
    previous = {
        (str(symbol), str(kind), str(day))
        for symbol, kind, day in connection.execute(
            "SELECT symbol, event_type, ex_date FROM action_seed_keys"
        ).fetchall()
    }
    current = {(str(row[0]), str(row[1]), str(row[2])) for row in rows}
    stale = sorted(previous - current)
    if stale:
        connection.executemany(
            "DELETE FROM actions WHERE symbol=? AND event_type=? AND ex_date=?",
            stale,
        )
    connection.execute("DELETE FROM action_seed_keys")
    if rows:
        connection.executemany(
            """
            INSERT OR REPLACE INTO actions
            (symbol, event_type, ex_date, record_date, pay_date, cash_per_share, ratio, source, confirmed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            rows,
        )
        connection.executemany(
            "INSERT OR REPLACE INTO action_seed_keys (symbol, event_type, ex_date) VALUES (?, ?, ?)",
            sorted(current),
        )


def _bar_rows(symbol: str, frame: pd.DataFrame, source: str) -> list[tuple]:
    fetched_at = pd.Timestamp.now().isoformat(timespec="seconds")
    return [
        (
            symbol,
            row.date.strftime("%Y-%m-%d"),
            float(row.open),
            float(row.high),
            float(row.low),
            float(row.close),
            float(row.volume) if pd.notna(row.volume) else None,
            float(row.amount) if pd.notna(row.amount) else None,
            source,
            fetched_at,
        )
        for row in frame.itertuples()
    ]


def sync_bars(
    db_path: str | Path,
    symbols: list[str] | tuple[str, ...],
    start: str | date | pd.Timestamp,
    end: str | date | pd.Timestamp,
    *,
    verify: bool = True,
    strict: bool = False,
    exchanges: dict[str, str] | None = None,
    action_rows: list[tuple[Any, ...]] | None = None,
    replace_actions: bool = False,
) -> dict[str, Any]:
    require_market_closed(end)
    create_schema(db_path)
    report: dict[str, Any] = {"symbols": {}, "warnings": []}
    pending: list[tuple[str, pd.DataFrame]] = []
    for symbol in symbols:
        exchange = _exchange_for(symbol, exchanges)
        try:
            primary = fetch_tencent(symbol, start, end, exchange)
            entry: dict[str, Any] = {"rows": len(primary), "source": "tencent"}
            if verify:
                try:
                    secondary = fetch_eastmoney(symbol, start, end, exchange)
                    merged = primary.merge(
                        secondary[["date", "close"]],
                        on="date",
                        how="inner",
                        suffixes=("_t", "_e"),
                    )
                    if merged.empty:
                        entry["verify"] = "no_overlap"
                    else:
                        tolerance = (merged["close_t"] * 0.001).clip(lower=0.002)
                        bad = (merged["close_t"] - merged["close_e"]).abs() > tolerance
                        entry["verify"] = "ok" if not bad.any() else f"mismatch:{int(bad.sum())}"
                        if bad.any():
                            message = f"{symbol}: close mismatch on {int(bad.sum())} sessions"
                            if strict:
                                fail("DATA_SOURCE_MISMATCH", message)
                            report["warnings"].append(message)
                except InvVolError as exc:
                    if exc.code == "DATA_SOURCE_MISMATCH":
                        raise
                    entry["verify"] = f"unavailable:{exc}"
                    if strict:
                        fail("DATA_VERIFY_UNAVAILABLE", f"{symbol}: {exc}")
                    report["warnings"].append(f"{symbol}: verify unavailable ({exc})")
                except Exception as exc:  # noqa: BLE001
                    entry["verify"] = f"unavailable:{exc}"
                    if strict:
                        fail("DATA_VERIFY_UNAVAILABLE", f"{symbol}: {exc}")
                    report["warnings"].append(f"{symbol}: verify unavailable ({exc})")
            report["symbols"][symbol] = entry
            pending.append((symbol, primary))
        except Exception as exc:
            report["symbols"][symbol] = {"rows": 0, "error": str(exc)}
            raise
    # One transaction for all symbols and the corporate-action seed: a failed
    # fetch, strict mismatch or invalid action seed leaves neither partially
    # updated.
    with _connect(db_path) as connection:
        for symbol, frame in pending:
            rows = _bar_rows(symbol, frame, "tencent")
            connection.executemany(
                """
                INSERT OR REPLACE INTO bars
                (symbol, date, open, high, low, close, volume, amount, source, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            report["symbols"][symbol]["rows"] = len(rows)
        if replace_actions:
            _replace_seed_actions(connection, list(action_rows or []))
        elif action_rows:
            connection.executemany(
                """
                INSERT OR REPLACE INTO actions
                (symbol, event_type, ex_date, record_date, pay_date, cash_per_share, ratio, source, confirmed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                action_rows,
            )
    return report


def _optional_date(value: Any, label: str) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return None
    parsed = pd.to_datetime(text, errors="coerce")
    if pd.isna(parsed):
        fail("DATA_INVALID", f"actions file has an invalid {label}: {text}")
    return parsed.strftime("%Y-%m-%d")


def read_action_seed(seed_path: str | Path) -> list[tuple[Any, ...]]:
    """Validate a manually reviewed corporate-action seed CSV into action rows."""
    file = Path(seed_path)
    if not file.exists():
        return []
    try:
        frame = pd.read_csv(file, encoding="utf-8-sig")
    except Exception as exc:  # noqa: BLE001
        fail("DATA_INVALID", f"cannot read actions file {file}: {exc}")
    if "event_type" not in frame.columns and "type" in frame.columns:
        frame["event_type"] = frame["type"]
    required = {"symbol", "event_type", "ex_date"}
    missing = sorted(required - set(frame.columns))
    if missing:
        fail("DATA_INVALID", f"actions file missing columns: {', '.join(missing)}")
    if frame.empty:
        return []
    allowed = {"cash_dividend", "split"}
    invalid = sorted(set(frame["event_type"].astype(str)) - allowed)
    if invalid:
        fail(
            "ACTION_REVIEW_REQUIRED",
            f"unconfirmed action types must be reviewed before import: {', '.join(invalid)}",
        )
    dates = pd.to_datetime(frame["ex_date"], errors="coerce")
    if dates.isna().any():
        fail("DATA_INVALID", "actions file has invalid ex_date values")
    money = pd.to_numeric(frame["cash_per_share"], errors="coerce") if "cash_per_share" in frame else None
    ratio = pd.to_numeric(frame["ratio"], errors="coerce") if "ratio" in frame else None
    record_dates = frame["record_date"] if "record_date" in frame else None
    pay_dates = frame["pay_date"] if "pay_date" in frame else None
    rows: list[tuple[Any, ...]] = []
    for index, row in enumerate(frame.itertuples(index=False)):
        symbol = str(getattr(row, "symbol", "")).strip()
        if not symbol:
            fail("DATA_INVALID", "actions file has an empty symbol")
        kind = str(row.event_type)
        cash = float(money.iloc[index]) if money is not None and pd.notna(money.iloc[index]) else None
        split_ratio = float(ratio.iloc[index]) if ratio is not None and pd.notna(ratio.iloc[index]) else None
        if kind == "cash_dividend":
            if cash is None or not math.isfinite(cash) or cash <= 0:
                fail("DATA_INVALID", f"cash_dividend for {symbol} needs positive cash_per_share")
        elif split_ratio is None or not math.isfinite(split_ratio) or split_ratio <= 0:
            fail("DATA_INVALID", f"split for {symbol} needs positive ratio")
        ex_date = dates.iloc[index].strftime("%Y-%m-%d")
        raw_source = getattr(row, "source", "seed")
        source = str(raw_source) if pd.notna(raw_source) and str(raw_source) else "seed"
        if "draft" in source.lower() or "pending_review" in source.lower():
            fail(
                "ACTION_REVIEW_REQUIRED",
                f"unreviewed draft row for {symbol} {kind} {ex_date} in {file}; "
                "verify against fund announcements and retag before importing",
            )
        rows.append((
            symbol,
            kind,
            ex_date,
            _optional_date(record_dates.iloc[index] if record_dates is not None else None, "record_date"),
            _optional_date(pay_dates.iloc[index] if pay_dates is not None else None, "pay_date"),
            cash,
            split_ratio,
            source,
        ))
    return rows


def import_actions(db_path: str | Path, seed_path: str | Path, *, replace: bool = False) -> int:
    create_schema(db_path)
    if not Path(seed_path).exists():
        return 0
    rows = read_action_seed(seed_path)
    if not replace and not rows:
        return 0
    with _connect(db_path) as connection:
        if replace:
            _replace_seed_actions(connection, rows)
        elif rows:
            connection.executemany(
                """
                INSERT OR REPLACE INTO actions
                (symbol, event_type, ex_date, record_date, pay_date, cash_per_share, ratio, source, confirmed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                rows,
            )
    return len(rows)


def _require_db(db_path: str | Path) -> Path:
    """Read paths must never create an empty market.db as a side effect."""
    path = Path(db_path)
    if not path.exists():
        fail("DATA_MISSING", f"market database not found: {path}")
    return path


def read_bars_long(
    db_path: str | Path,
    symbols: list[str] | tuple[str, ...],
    start: str | date | pd.Timestamp | None = None,
    end: str | date | pd.Timestamp | None = None,
) -> pd.DataFrame:
    _require_db(db_path)
    clauses = [f"symbol IN ({','.join('?' for _ in symbols)})"]
    values: list[Any] = list(symbols)
    if start is not None:
        clauses.append("date >= ?")
        values.append(_timestamp(start).strftime("%Y-%m-%d"))
    if end is not None:
        clauses.append("date <= ?")
        values.append(_timestamp(end).strftime("%Y-%m-%d"))
    query = f"SELECT date, symbol, open, high, low, close, volume, amount FROM bars WHERE {' AND '.join(clauses)} ORDER BY date, symbol"
    try:
        with _connect(db_path) as connection:
            frame = pd.read_sql_query(query, connection, params=values)
    except sqlite3.OperationalError as exc:
        fail("DATA_MISSING", f"market database is not initialized: {exc}")
    if frame.empty:
        fail("DATA_MISSING", "no bars in database for requested symbols/range")
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    return frame


def read_bars(
    db_path: str | Path,
    symbols: list[str] | tuple[str, ...],
    start: str | date | pd.Timestamp | None = None,
    end: str | date | pd.Timestamp | None = None,
) -> pd.DataFrame:
    long = read_bars_long(db_path, symbols, start, end)
    panel = long.pivot(index="date", columns="symbol", values="close").sort_index()
    return panel.reindex(columns=list(symbols))


def read_actions(db_path: str | Path, symbols: list[str] | tuple[str, ...]) -> pd.DataFrame:
    _require_db(db_path)
    query = f"SELECT symbol, event_type AS type, ex_date, record_date, pay_date, cash_per_share, ratio, source FROM actions WHERE symbol IN ({','.join('?' for _ in symbols)})"
    try:
        with _connect(db_path) as connection:
            frame = pd.read_sql_query(query, connection, params=list(symbols))
    except sqlite3.OperationalError as exc:
        fail("DATA_MISSING", f"market database is not initialized: {exc}")
    if frame.empty:
        return pd.DataFrame(columns=["symbol", "type", "ex_date", "record_date", "pay_date", "cash_per_share", "ratio", "source"])
    frame["ex_date"] = pd.to_datetime(frame["ex_date"]).dt.normalize()
    return frame


BAR_COLUMNS = ("date", "symbol", "open", "high", "low", "close", "volume", "amount")


def _existing_snapshot(directory: Path, symbols: list[str]) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    """Load an earlier snapshot in the same directory so rolling keeps its start.

    Snapshots are append-only through their lifetime: refreshing with the same
    ``--sessions`` must extend the end without dropping the earliest rows,
    because strategy EWMA and bond-cap replay consume the available history.
    Deleting the snapshot directory resets the window.
    """
    bars_path = directory / "bars.csv"
    meta_path = directory / "meta.json"
    if not bars_path.exists() or not meta_path.exists():
        return None, None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    verify_snapshot(directory, meta)
    old_bars = pd.read_csv(bars_path, dtype={"symbol": str})
    missing = [column for column in BAR_COLUMNS if column not in old_bars.columns]
    if missing:
        fail("DATA_INVALID", f"existing snapshot bars.csv missing columns: {', '.join(missing)}")
    old_bars = old_bars[list(BAR_COLUMNS)].copy()
    old_bars["date"] = pd.to_datetime(old_bars["date"]).dt.normalize()
    old_bars = old_bars[old_bars["symbol"].isin(set(symbols))]
    actions_path = directory / "actions.csv"
    old_actions = pd.read_csv(actions_path, dtype={"symbol": str}) if actions_path.exists() else None
    return old_bars, old_actions


def write_snapshot(
    db_path: str | Path,
    snapshot_dir: str | Path,
    symbols: list[str] | tuple[str, ...],
    as_of: str | date | pd.Timestamp,
    *,
    sessions: int = 120,
    seed_actions: str | Path | None = None,
    allow_missing: bool = False,
    rebuild: bool = False,
) -> dict[str, Any]:
    """Write ``bars.csv``/``actions.csv``/``meta.json`` for one universe.

    Refreshing an existing directory is append-only by default: the previous
    window start is kept so earlier signal days keep the same ``data_hash``.
    ``rebuild=True`` ignores the existing snapshot and regenerates from the
    database alone, which is the only way to propagate a deleted bar or action.
    """
    require_market_closed(as_of)
    create_schema(db_path)
    if seed_actions:
        import_actions(db_path, seed_actions, replace=True)
    directory = Path(snapshot_dir)
    old_bars, old_actions = (None, None) if rebuild else _existing_snapshot(directory, list(symbols))
    if seed_actions:
        # The reviewed seed is the authoritative action list; do not merge back
        # rows that were removed from it just because an old snapshot had them.
        old_actions = None
    as_of_ts = _timestamp(as_of)
    long = read_bars_long(db_path, symbols, end=as_of_ts)
    if old_bars is not None:
        old_bars = old_bars[old_bars["date"] <= as_of_ts]
        rows = pd.concat([old_bars, long], ignore_index=True)
        rows = rows.drop_duplicates(subset=["date", "symbol"], keep="last")
    else:
        rows = long
    full = rows.pivot(index="date", columns="symbol", values="close").sort_index()
    dropped = full.index[full[list(symbols)].isna().any(axis=1)]
    if len(dropped) and not allow_missing:
        dates = ", ".join(day.strftime("%Y-%m-%d") for day in dropped[:10])
        suffix = "" if len(dropped) <= 10 else f" (+{len(dropped) - 10} more)"
        fail(
            "DATA_GAPS",
            f"universe has missing bars on {len(dropped)} sessions: {dates}{suffix}; "
            "rerun with --allow-missing to exclude them explicitly",
        )
    complete = full.dropna(subset=list(symbols))
    requested = complete.tail(sessions)
    if requested.empty:
        fail("DATA_MISSING", "no complete sessions remain for the requested universe")
    start = requested.index[0]
    if old_bars is not None and not old_bars.empty:
        old_counts = old_bars.groupby("date")["symbol"].nunique()
        old_complete = old_counts[old_counts == len(symbols)].index
        if len(old_complete):
            start = min(start, old_complete.min())
    panel = complete.loc[start:]
    dropped = dropped[dropped >= panel.index[0]]
    long = rows[rows["date"].isin(panel.index)]
    actions = read_actions(db_path, symbols)
    if old_actions is not None and not old_actions.empty:
        previous = old_actions.copy()
        previous["ex_date"] = pd.to_datetime(previous["ex_date"]).dt.normalize()
        frames = [frame for frame in (previous[list(actions.columns)], actions) if not frame.empty]
        if frames:
            actions = pd.concat(frames, ignore_index=True)
            # The database owns (symbol, type, ex_date): a corrected dividend must
            # replace the value kept in the older snapshot instead of being summed
            # with it by build_total_return.
            actions = actions.drop_duplicates(
                subset=["symbol", "type", "ex_date"], keep="last"
            ).reset_index(drop=True)
    total = build_total_return(panel[list(symbols)], actions)
    close_tr = total.stack().rename("close_tr").reset_index()
    close_tr.columns = ["date", "symbol", "close_tr"]
    bars = long.merge(close_tr, on=["date", "symbol"], how="left").sort_values(["date", "symbol"])
    if bars["close_tr"].isna().any():
        fail("DATA_INVALID", "snapshot total return has gaps")
    directory.mkdir(parents=True, exist_ok=True)
    bars_path = directory / "bars.csv"
    actions_path = directory / "actions.csv"
    bars_text = bars.to_csv(index=False)
    actions_text = actions.to_csv(index=False)
    atomic_write_text(bars_path, bars_text)
    atomic_write_text(actions_path, actions_text)
    bars_bytes = bars_path.read_bytes()
    actions_bytes = actions_path.read_bytes()
    snapshot_id = hashlib.sha256(bars_bytes + b"\n" + actions_bytes).hexdigest()[:16]
    meta = {
        "schema_version": "2.0",
        "snapshot_id": snapshot_id,
        "asof": as_of_ts.strftime("%Y-%m-%d"),
        "symbols": list(symbols),
        "sessions": len(panel),
        "requested_sessions": sessions,
        "merged_previous": bool(old_bars is not None and not old_bars.empty),
        "rows": len(bars),
        "dropped_sessions": [day.strftime("%Y-%m-%d") for day in dropped],
        "sha256": {
            "bars": hashlib.sha256(bars_bytes).hexdigest(),
            "actions": hashlib.sha256(actions_bytes).hexdigest(),
        },
        "produced_by": {"role": "primary", "runner": "local"},
        "code_version": __version__,
    }
    atomic_write_text(
        directory / "meta.json",
        json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return meta


def verify_snapshot(directory: str | Path, meta: dict[str, Any]) -> None:
    """Fail closed when a snapshot file no longer matches its manifest."""
    expected = meta.get("sha256") or {}
    for name in ("bars", "actions"):
        if name not in expected:
            continue
        path = Path(directory) / f"{name}.csv"
        if not path.exists():
            fail("DATA_MISSING", f"snapshot file missing: {path}")
        actual = sha256_file(path)
        if actual != str(expected[name]):
            fail(
                "DATA_FINGERPRINT_MISMATCH",
                f"snapshot {name}.csv sha256 mismatch: expected {expected[name]}, got {actual}",
            )


def load_snapshot(snapshot_dir: str | Path) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    directory = Path(snapshot_dir)
    bars_path = directory / "bars.csv"
    meta_path = directory / "meta.json"
    if not bars_path.exists() or not meta_path.exists():
        fail(
            "DATA_MISSING",
            f"snapshot not found: {directory}; create it with `ivw data sync` and "
            "`ivw data snapshot`, or add --source fixture for an offline run",
        )
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail("DATA_INVALID", f"snapshot meta is not valid JSON: {exc}")
    if not isinstance(meta, dict):
        fail("DATA_INVALID", f"snapshot meta must be an object: {meta_path}")
    verify_snapshot(directory, meta)
    try:
        bars = pd.read_csv(bars_path, dtype={"symbol": str})
        bars["date"] = pd.to_datetime(bars["date"]).dt.normalize()
        panel = bars.pivot(index="date", columns="symbol", values="close").sort_index()
        actions_path = directory / "actions.csv"
        actions = pd.read_csv(actions_path, dtype={"symbol": str}) if actions_path.exists() else pd.DataFrame()
        if not actions.empty and "ex_date" in actions.columns:
            actions["ex_date"] = pd.to_datetime(actions["ex_date"]).dt.normalize()
    except (OSError, ValueError, KeyError) as exc:
        fail("DATA_INVALID", f"snapshot files are unreadable: {exc}")
    return panel, actions, meta


def inspect_seed_actions(path: str | Path | None) -> dict[str, Any]:
    """Check the local, manually reviewed corporate-action seed file."""
    if path is None:
        return {
            "level": "WARN",
            "code": "ACTIONS_SEED_MISSING",
            "message": "no company-action seed configured; dividends and splits will be ignored",
        }
    seed = Path(path)
    if not seed.exists():
        return {
            "level": "WARN",
            "code": "ACTIONS_SEED_MISSING",
            "message": f"company-action seed not found: {seed}; review fund announcements before backtesting",
        }
    try:
        frame = pd.read_csv(seed)
    except Exception as exc:  # noqa: BLE001
        return {
            "level": "WARN",
            "code": "ACTIONS_SEED_INVALID",
            "message": f"cannot read company-action seed {seed}: {exc}",
        }
    if frame.empty:
        return {
            "level": "WARN",
            "code": "ACTIONS_SEED_EMPTY",
            "message": f"company-action seed is empty: {seed}; dividends and splits will be ignored",
        }
    return {
        "level": "OK",
        "code": "ACTIONS_SEED_OK",
        "message": f"{len(frame)} reviewed corporate actions in {seed}",
    }


# Conservative, explainable heuristic for ``ivw doctor``: only asset names
# explicitly identifying dividend equity ("红利") or bond interest ("债") are
# expected to have recurring cash distributions.  No exchange listing rules
# are inferred, and anything not covered is a WARN rather than an ERROR.
EXPECTED_DIVIDEND_KEYWORDS = ("红利", "债")


def expected_dividend_symbols(universe, assets: dict[str, Any]) -> list[str]:
    """Symbols in ``universe`` whose registered name signals recurring payouts."""
    return [
        str(symbol) for symbol in universe
        if any(
            keyword in str(getattr(assets.get(str(symbol)), "name", ""))
            for keyword in EXPECTED_DIVIDEND_KEYWORDS
        )
    ]


def _source_action_frames(
    root: Path,
    system: Any,
    source: str,
    universe: list[str],
) -> list[pd.DataFrame]:
    frames: list[pd.DataFrame] = []
    if source == "fixture":
        path = root / system.actions
        if path.exists():
            try:
                frame = pd.read_csv(path, encoding="utf-8-sig")
                if not frame.empty:
                    frames.append(frame)
            except Exception:  # noqa: BLE001 - doctor reports invalid files elsewhere
                pass
    elif source == "snapshot":
        directory = root / system.snapshot_dir
        if (directory / "bars.csv").exists() and (directory / "meta.json").exists():
            try:
                _panel, actions, _meta = load_snapshot(directory)
                if not actions.empty:
                    frames.append(actions)
            except Exception:  # noqa: BLE001 - doctor reports invalid snapshots elsewhere
                pass
    elif source == "db":
        db_path = root / system.db
        if db_path.exists():
            try:
                frame = read_actions(db_path, universe)
                if not frame.empty:
                    frames.append(frame)
            except Exception:  # noqa: BLE001 - doctor reports invalid databases elsewhere
                pass
    # For real sources the reviewed seed is authoritative for sync/snapshot.
    if source in {"snapshot", "db"}:
        seed_path = root / system.seed_actions
        if seed_path.exists():
            try:
                rows = read_action_seed(seed_path)
                if rows:
                    frames.append(pd.DataFrame(
                        rows,
                        columns=[
                            "symbol", "event_type", "ex_date", "record_date",
                            "pay_date", "cash_per_share", "ratio", "source",
                        ],
                    ))
            except Exception:  # noqa: BLE001 - inspect_seed_actions reports the reason
                pass
    return frames


def check_universe_dividends(
    root: Path,
    system: Any,
    source: str,
    universe: list[str],
    assets: dict[str, Any],
) -> dict[str, Any] | None:
    """Warn when an expected-distributing ETF has no cash dividend in the source."""
    expected = expected_dividend_symbols(universe, assets)
    if not expected:
        return None
    covered: set[str] = set()
    for frame in _source_action_frames(root, system, source, list(universe)):
        kind_col = "event_type" if "event_type" in frame.columns else "type"
        for row in frame.to_dict(orient="records"):
            kind = str(row.get(kind_col) or "")
            raw_cash = row.get("cash_per_share")
            try:
                cash = float(raw_cash) if raw_cash is not None and str(raw_cash).strip() != "" else 0.0
            except (TypeError, ValueError):
                cash = 0.0
            if kind == "cash_dividend" and cash > 0 and str(row.get("symbol") or ""):
                covered.add(str(row["symbol"]))
    missing = [symbol for symbol in expected if symbol not in covered]
    if not missing:
        return {"level": "OK", "code": "ACTIONS_DIVIDEND_OK", "missing": []}
    return {
        "level": "WARN",
        "code": "ACTIONS_DIVIDEND_MISSING",
        "missing": missing,
        "message": (
            f"池内预期分红标的缺少现金分红记录: {', '.join(missing)}；"
            f"可用 `ivw data actions dividends --account <id>` 生成东财草稿，"
            "人工核对后合并到 data/actions/seed.csv，再重新执行 data sync / data snapshot"
        ),
    }


def check_data(
    db_path: str | Path,
    symbols: list[str] | tuple[str, ...],
    as_of: str | date | pd.Timestamp,
    *,
    sessions: int = 70,
    seed_actions: str | Path | None = None,
) -> list[dict[str, Any]]:
    as_of_ts = _timestamp(as_of)
    try:
        panel = read_bars(db_path, symbols, end=as_of_ts)
    except Exception as exc:  # noqa: BLE001
        return [{"level": "ERROR", "code": "DATA_MISSING", "message": str(exc)}]
    checks: list[dict[str, Any]] = []
    if as_of_ts not in panel.index:
        checks.append({"level": "ERROR", "code": "DATA_MISSING_SIGNAL", "message": f"no bar on {as_of_ts.date()}"})
    recent = panel.tail(sessions)
    for symbol in symbols:
        missing = int(recent[symbol].isna().sum())
        if missing:
            checks.append({
                "level": "ERROR" if missing > 2 else "WARN",
                "code": "DATA_GAPS",
                "message": f"{symbol}: {missing} missing sessions in last {sessions}",
            })

    try:
        actions = read_actions(db_path, symbols)
    except Exception:  # noqa: BLE001
        actions = pd.DataFrame(columns=["symbol", "type", "ex_date"])
    from .data import uncovered_price_jumps

    jumps = uncovered_price_jumps(panel.loc[:as_of_ts], actions, symbols)
    for jump in jumps:
        checks.append({
            "level": "ERROR",
            "code": "PRICE_JUMP_UNCOVERED",
            "message": (
                f"{jump['symbol']}: {jump['date'].date()} raw return {jump['return']:.2%}, "
                "no matching corporate action; check fund announcements and update seed.csv"
            ),
        })
    extreme = {(jump["symbol"], jump["date"]) for jump in jumps}
    for symbol in symbols:
        returns = panel[symbol].pct_change(fill_method=None)
        recent_returns = returns.loc[:as_of_ts].tail(sessions)
        rolling = returns.rolling(20).std().loc[:as_of_ts]
        vol = float(rolling.iloc[-1]) if len(rolling) and pd.notna(rolling.iloc[-1]) else 0.0
        limit = max(0.003, 4.0 * vol)
        action_dates = set(
            actions[actions["symbol"].astype(str) == str(symbol)]["ex_date"]
        ) if not actions.empty else set()
        suspicious = recent_returns[recent_returns < -limit]
        for day, value in suspicious.items():
            if day not in action_dates and (str(symbol), day) not in extreme:
                checks.append({
                    "level": "WARN",
                    "code": "ACTION_MISSING",
                    "message": f"{symbol}: {day.date()} raw return {value:.2%}, no dividend/split event",
                })
    if seed_actions is not None:
        checks.append(inspect_seed_actions(seed_actions))
    if not checks:
        checks.append({"level": "OK", "code": "DATA_OK", "message": f"{len(panel)} sessions through {panel.index[-1].date()}"})
    return checks
