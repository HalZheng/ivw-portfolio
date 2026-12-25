"""Corporate-action drafts and seed merging from Eastmoney fund F10 pages.

``build_dividend_draft`` produces a *review draft* only: it never overwrites
``data/actions/seed.csv`` or ``data/market.db`` and tags every row as pending
review so ``read_action_seed`` refuses a direct import.  ``merge_dividend_seed``
explicitly merges clean cash_dividend/split rows into ``seed.csv`` without ever
overwriting conflicting existing values, while keeping ``review`` rows out.
"""

from __future__ import annotations

import html as html_lib
import math
import re
import time
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pandas as pd

from .calendar import as_timestamp
from .errors import InvVolError, fail
from .fsutil import atomic_write_text
from .market import USER_AGENT, read_action_seed, read_actions

EASTMONEY_FHSP_URL = "https://fund.eastmoney.com/f10/fhsp_{symbol}.html"
DRAFT_SOURCE = "eastmoney_fhsp_draft_pending_review"
DRAFT_COLUMNS = [
    "symbol", "event_type", "ex_date", "record_date", "pay_date",
    "cash_per_share", "ratio", "source", "note",
]
DEFAULT_TIMEOUT = 30
HTTP_RETRIES = 3

DIVIDEND_ROW = re.compile(
    r"(?P<record>\d{4}-\d{2}-\d{2})\s+"
    r"(?P<ex>\d{4}-\d{2}-\d{2})\s+"
    r"每10份派现金\s*(?P<cash>\d+(?:\.\d+)?)\s*(?P<unit>人民币元|元|美元|港元|港币)?"
    r"(?:\s+(?P<pay>\d{4}-\d{2}-\d{2}))?"
)
SPLIT_ROW = re.compile(
    r"(?P<day>\d{4}-\d{2}-\d{2})\s+"
    r"(?P<kind>份额折算|份额拆分|拆分)\s+"
    r"(?P<ratio>1:\d+(?:\.\d+)?|暂未披露)"
)
SPLIT_RATIO = re.compile(r"^1:(\d+(?:\.\d+)?)$")
NON_CNY_UNITS = {"美元", "港元", "港币"}


def _http_text(url: str, timeout: int = DEFAULT_TIMEOUT, retries: int = HTTP_RETRIES) -> str:
    """Fetch a public HTML page with the same retry/error style as market data."""
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt + 1 < retries:
                time.sleep(2 ** attempt)
    fail("DATA_FETCH_FAILED", f"request failed: {url} ({last_error})")


def _plain_text(html: str) -> str:
    stripped = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    stripped = re.sub(r"<[^>]+>", " ", stripped)
    return re.sub(r"\s+", " ", html_lib.unescape(stripped)).strip()


def _row(symbol: str, *, event_type: str, ex_date: str, record_date: str = "",
         pay_date: str = "", cash_per_share: float | None = None,
         ratio: float | None = None, note: str = "") -> dict[str, Any]:
    return {
        "symbol": symbol,
        "event_type": event_type,
        "ex_date": ex_date,
        "record_date": record_date,
        "pay_date": pay_date,
        "cash_per_share": cash_per_share,
        "ratio": ratio,
        "source": DRAFT_SOURCE,
        "note": note,
    }


def parse_eastmoney_distributions(
    symbol: str,
    html: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse ETF dividend/split rows from the Eastmoney F10 HTML page."""
    text = _plain_text(html)
    if not text:
        fail("DATA_FETCH_FAILED", f"eastmoney returned an empty page for {symbol}")
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for match in DIVIDEND_ROW.finditer(text):
        ex = match.group("ex")
        if not (start <= as_timestamp(ex) <= end):
            continue
        cash = float(match.group("cash"))
        unit = match.group("unit") or ""
        record_date = match.group("record")
        pay_date = match.group("pay") or ""
        if unit in NON_CNY_UNITS:
            rows.append(_row(
                symbol, event_type="review", ex_date=ex, record_date=record_date,
                pay_date=pay_date,
                note=f"非人民币分红（每10份派现金{cash}{unit}），不可直接换算为 CNY；请核对公告",
            ))
            warnings.append(f"{symbol} {ex}: non-CNY dividend ({unit}) needs manual review")
            continue
        if unit not in {"", "元", "人民币元"}:
            rows.append(_row(
                symbol, event_type="review", ex_date=ex, record_date=record_date,
                pay_date=pay_date,
                note=f"分红金额单位未确认（每10份派现金{cash}{unit}）；请核对公告",
            ))
            warnings.append(f"{symbol} {ex}: unknown dividend unit needs manual review")
            continue
        rows.append(_row(
            symbol, event_type="cash_dividend", ex_date=ex, record_date=record_date,
            pay_date=pay_date, cash_per_share=round(cash / 10.0, 6),
            note=f"东财每10份派现金{cash}元，已换算为每份；请核对基金公告",
        ))
    for match in SPLIT_ROW.finditer(text):
        day = match.group("day")
        if not (start <= as_timestamp(day) <= end):
            continue
        kind = match.group("kind")
        raw_ratio = match.group("ratio")
        ratio_match = SPLIT_RATIO.fullmatch(raw_ratio)
        if ratio_match:
            ratio = float(ratio_match.group(1))
            if ratio <= 0:
                continue
            if kind == "份额折算":
                rows.append(_row(
                    symbol, event_type="review", ex_date=day, ratio=ratio,
                    note=f"东财份额折算比例 {raw_ratio}，需人工确认是否属于拆分事件",
                ))
                warnings.append(f"{symbol} {day}: share conversion needs manual split review")
            else:
                rows.append(_row(
                    symbol, event_type="split", ex_date=day, ratio=ratio,
                    note=f"东财{kind}比例 {raw_ratio}；请核对基金公告",
                ))
        else:
            rows.append(_row(
                symbol, event_type="review", ex_date=day,
                note=f"东财{kind}比例暂未披露；请核对基金公告",
            ))
            warnings.append(f"{symbol} {day}: split ratio undisclosed, needs manual review")
    return rows, warnings


def fetch_eastmoney_distributions(
    symbol: str,
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
    *,
    timeout: int = DEFAULT_TIMEOUT,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch and parse one symbol's Eastmoney F10 distribution announcements."""
    url = EASTMONEY_FHSP_URL.format(symbol=symbol)
    html = _http_text(url, timeout=timeout)
    return parse_eastmoney_distributions(symbol, html, as_timestamp(start), as_timestamp(end))


def _dedupe(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Collapse duplicate announcements by (symbol, event_type, ex_date)."""
    ordered: dict[tuple[str, str, str], dict[str, Any]] = {}
    duplicates = 0
    for row in rows:
        key = (row["symbol"], row["event_type"], row["ex_date"])
        previous = ordered.get(key)
        if previous is None:
            ordered[key] = row
            continue
        duplicates += 1
        if (previous["cash_per_share"], previous["ratio"]) != (row["cash_per_share"], row["ratio"]):
            ordered[key] = _row(
                row["symbol"], event_type="review", ex_date=row["ex_date"],
                record_date=row["record_date"], pay_date=row["pay_date"],
                note=(
                    f"重复公告数值冲突：{previous['cash_per_share']}/{previous['ratio']} "
                    f"对 {row['cash_per_share']}/{row['ratio']}；请人工核对"
                ),
            )
    return list(ordered.values()), duplicates


def _existing_action_values(root: Path, system: Any, symbols: list[str]) -> dict[tuple, tuple]:
    existing: dict[tuple, tuple] = {}
    seed_path = root / system.seed_actions
    if seed_path.exists():
        try:
            for symbol, kind, ex_date, _record, _pay, cash, ratio, _source in read_action_seed(seed_path):
                if not symbols or symbol in symbols:
                    existing[(symbol, kind, ex_date)] = (cash, ratio)
        except InvVolError:
            pass
    db_path = root / system.db
    if db_path.exists() and symbols:
        try:
            actions = read_actions(db_path, symbols)
            if not actions.empty:
                for row in actions.to_dict(orient="records"):
                    kind = str(row.get("type") or row.get("event_type") or "")
                    cash = row.get("cash_per_share")
                    ratio = row.get("ratio")
                    existing[(str(row["symbol"]), kind, str(row["ex_date"])[:10])] = (
                        None if pd.isna(cash) else float(cash),
                        None if pd.isna(ratio) else float(ratio),
                    )
        except InvVolError:
            pass
    return existing


def _same_value(left: tuple, right: tuple) -> bool:
    def close(a, b) -> bool:
        if a is None and b is None:
            return True
        if a is None or b is None:
            return False
        return abs(float(a) - float(b)) <= 1e-6
    return close(left[0], right[0]) and close(left[1], right[1])


def build_dividend_draft(
    root: Path,
    system: Any,
    symbols: list[str] | tuple[str, ...],
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
    *,
    out: str | Path | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Write a pending-review dividend draft CSV and return an overlap summary."""
    start_ts, end_ts = as_timestamp(start), as_timestamp(end)
    if start_ts > end_ts:
        fail("CONFIG_INVALID", f"invalid date range: start {start_ts.date()} is after end {end_ts.date()}")
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    succeeded = 0
    for symbol in symbols:
        try:
            fetched, notices = fetch_eastmoney_distributions(symbol, start_ts, end_ts, timeout=timeout)
        except InvVolError as exc:
            warnings.append(f"{symbol}: {exc.code}: {exc.message}")
            continue
        succeeded += 1
        rows.extend(fetched)
        warnings.extend(notices)
    if not succeeded or not rows:
        detail = "; ".join(warnings[:4]) if warnings else "no distribution announcements found"
        fail(
            "DATA_FETCH_FAILED",
            f"eastmoney dividend draft has no usable rows ({detail}); "
            "existing seed and database were untouched",
        )
    rows, duplicates = _dedupe(rows)
    existing = _existing_action_values(root, system, list(symbols))
    overlap = 0
    conflict = 0
    for row in rows:
        key = (row["symbol"], row["event_type"], row["ex_date"])
        current = existing.get(key)
        if current is None:
            continue
        overlap += 1
        if not _same_value(current, (row["cash_per_share"], row["ratio"])):
            conflict += 1
    frame = pd.DataFrame(rows, columns=DRAFT_COLUMNS)
    target = Path(out) if out else root / "data" / "actions" / "dividends_draft.csv"
    if not target.is_absolute():
        target = root / target
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, frame.to_csv(index=False))
    return {
        "draft": str(target),
        "start": start_ts.strftime("%Y-%m-%d"),
        "end": end_ts.strftime("%Y-%m-%d"),
        "symbols": list(symbols),
        "fetched_symbols": succeeded,
        "new": len(frame) - overlap,
        "rows": len(frame),
        "overlap": overlap,
        "conflict": conflict,
        "duplicates": duplicates,
        "review_required": True,
        "warnings": warnings,
        "note": (
            "待人工核对的草稿：不能直接执行 `ivw data actions import`；"
            "请逐条核对基金公告、修正数值并将 source 改为人工确认来源后合并到 "
            "data/actions/seed.csv，再执行 ivw data sync 与 ivw data snapshot"
        ),
    }


SEED_SOURCE = "manual"
SEED_COLUMNS = [
    "symbol", "event_type", "ex_date", "record_date", "pay_date",
    "cash_per_share", "ratio", "source",
]


def _optional_float(value: Any) -> float | None:
    if value is None or value == "" or pd.isna(value):
        return None
    return float(value)


def _is_clean_seed_row(row: dict[str, Any]) -> bool:
    kind = row.get("event_type")
    if kind == "cash_dividend":
        cash = _optional_float(row.get("cash_per_share"))
        return cash is not None and math.isfinite(cash) and cash > 0
    if kind == "split":
        ratio = _optional_float(row.get("ratio"))
        return ratio is not None and math.isfinite(ratio) and ratio > 0
    return False


def merge_dividend_seed(
    root: Path,
    system: Any,
    symbols: list[str] | tuple[str, ...],
    start: str | pd.Timestamp,
    end: str | pd.Timestamp,
    *,
    out: str | Path | None = None,
    dry_run: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Fetch F10 distributions and idempotently merge clean rows into ``seed.csv``.

    Existing seed rows are never deleted or silently overwritten: a fetched row
    with the same key but a different value is reported in ``conflict_details``
    and the existing value wins.  ``review`` rows (non-CNY, unconfirmed split or
    ratio, conflicting duplicate notices) are never written into ``seed.csv``;
    they are returned in ``review_skipped`` for manual handling.  Every write is
    validated by ``read_action_seed`` before it replaces ``seed.csv``.
    """
    root = Path(root)
    start_ts, end_ts = as_timestamp(start), as_timestamp(end)
    if start_ts > end_ts:
        fail("CONFIG_INVALID", f"invalid date range: start {start_ts.date()} is after end {end_ts.date()}")
    fetched_rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    failed_symbols: list[str] = []
    succeeded = 0
    for symbol in symbols:
        try:
            fetched, notices = fetch_eastmoney_distributions(symbol, start_ts, end_ts, timeout=timeout)
        except InvVolError as exc:
            warnings.append(f"{symbol}: {exc.code}: {exc.message}")
            failed_symbols.append(symbol)
            continue
        succeeded += 1
        fetched_rows.extend(fetched)
        warnings.extend(notices)
    if not succeeded or not fetched_rows:
        detail = "; ".join(warnings[:4]) if warnings else "no distribution announcements found"
        fail(
            "DATA_FETCH_FAILED",
            f"eastmoney seed merge has no usable rows ({detail}); existing seed untouched",
        )
    deduped, duplicates = _dedupe(fetched_rows)

    clean_rows: list[dict[str, Any]] = []
    review_skipped: list[dict[str, Any]] = []
    for row in deduped:
        if _is_clean_seed_row(row):
            clean_rows.append(row)
        else:
            review_skipped.append({
                "symbol": str(row["symbol"]),
                "ex_date": str(row["ex_date"])[:10],
                "event_type": str(row["event_type"]),
                "cash_per_share": _optional_float(row.get("cash_per_share")),
                "ratio": _optional_float(row.get("ratio")),
                "note": str(row.get("note") or ""),
            })

    seed_path = Path(out) if out else Path(system.seed_actions)
    if not seed_path.is_absolute():
        seed_path = root / seed_path

    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    values_by_key: dict[tuple[str, str, str], tuple[Any, Any]] = {}
    extra_columns: list[str] = []
    if seed_path.exists():
        # Validate first: an invalid or still-unreviewed seed must never be rewritten.
        read_action_seed(seed_path)
        existing_frame = pd.read_csv(seed_path, encoding="utf-8-sig", dtype={"symbol": str})
        if "event_type" not in existing_frame.columns and "type" in existing_frame.columns:
            existing_frame["event_type"] = existing_frame["type"]
        extra_columns = [c for c in existing_frame.columns if c not in SEED_COLUMNS]
        for record in existing_frame.to_dict(orient="records"):
            key = (
                str(record["symbol"]).strip(),
                str(record["event_type"]),
                pd.Timestamp(record["ex_date"]).strftime("%Y-%m-%d"),
            )
            by_key[key] = dict(record)
            values_by_key[key] = (
                _optional_float(record.get("cash_per_share")),
                _optional_float(record.get("ratio")),
            )

    columns = list(dict.fromkeys([*SEED_COLUMNS, *extra_columns]))
    added = 0
    unchanged = 0
    conflicts: list[dict[str, Any]] = []
    for row in sorted(clean_rows, key=lambda r: (str(r["symbol"]), str(r["ex_date"]), str(r["event_type"]))):
        kind = str(row["event_type"])
        ex_date = str(row["ex_date"])[:10]
        key = (str(row["symbol"]), kind, ex_date)
        cash = _optional_float(row.get("cash_per_share")) if kind == "cash_dividend" else None
        ratio = _optional_float(row.get("ratio")) if kind == "split" else None
        if key in values_by_key:
            if _same_value(values_by_key[key], (cash, ratio)):
                unchanged += 1
            else:
                conflicts.append({
                    "symbol": key[0], "event_type": kind, "ex_date": ex_date,
                    "existing_cash_per_share": values_by_key[key][0],
                    "existing_ratio": values_by_key[key][1],
                    "fetched_cash_per_share": cash, "fetched_ratio": ratio,
                })
            continue
        item = {col: None for col in columns}
        item.update({
            "symbol": key[0], "event_type": kind, "ex_date": ex_date,
            "record_date": row.get("record_date") or None,
            "pay_date": row.get("pay_date") or None,
            "cash_per_share": cash, "ratio": ratio, "source": SEED_SOURCE,
        })
        by_key[key] = item
        values_by_key[key] = (cash, ratio)
        added += 1

    ordered_keys = sorted(by_key, key=lambda k: (k[0], k[2], k[1]))
    merged_frame = pd.DataFrame([by_key[k] for k in ordered_keys], columns=columns)
    csv_text = merged_frame.to_csv(index=False)
    changed = added > 0 or (not seed_path.exists() and not merged_frame.empty)
    written = False
    if not dry_run and changed:
        with TemporaryDirectory() as tmp_dir:
            tmp_seed = Path(tmp_dir) / "seed.csv"
            atomic_write_text(tmp_seed, csv_text)
            parsed = read_action_seed(tmp_seed)
            if len(parsed) != len(ordered_keys):
                fail("DATA_INVALID", "merged seed row count mismatch after validation")
        seed_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(seed_path, csv_text)
        written = True

    if dry_run:
        note = "预览模式，未写 seed.csv；确认后去掉 --dry-run 执行即可写入。"
    elif written:
        note = "seed.csv 已更新；运行 data sync 与 data snapshot 使分红进入行情库与快照。"
    else:
        note = "seed.csv 无变化（已是最新）。"

    return {
        "seed": str(seed_path),
        "start": start_ts.strftime("%Y-%m-%d"),
        "end": end_ts.strftime("%Y-%m-%d"),
        "symbols": list(symbols),
        "fetched_symbols": succeeded,
        "failed_symbols": failed_symbols,
        "dry_run": dry_run,
        "written": written,
        "added": added,
        "unchanged": unchanged,
        "conflicts": len(conflicts),
        "conflict_details": conflicts,
        "review_skipped": review_skipped,
        "duplicates": duplicates,
        "rows": len(ordered_keys),
        "warnings": warnings,
        "note": note,
    }
