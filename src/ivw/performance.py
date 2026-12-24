"""Reconstruct live account equity and returns from snapshots + flows + quotes.

The unit-NAV method separates external money movements from strategy results:

- daily equity ``E_t`` is rebuilt from the effective holdings snapshot
  (positions/products/pending valued with raw closes and fund NAVs) plus the
  snapshot cash adjusted for ledger flows after the snapshot date;
- the unit NAV ``p_t`` compounds ``(E_t - flow_t) / E_{t-1}``, so a flow on day
  t is added at that day's closing NAV (it starts earning from t+1);
- ``TWRR`` is ``p_last / p_start - 1`` (annualised by calendar days);
- ``MWRR`` is the annualised XIRR of opening capital, every tracked flow and
  the ending equity;
- cumulative profit amount is ``ending equity - (opening equity + net flows)``.

Every generation also reconciles the reconstructed ending equity against
``value_portfolio`` on the same snapshot and records diagnostics/warnings.
"""

from __future__ import annotations

import bisect
import html
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .calendar import as_timestamp, sessions_between, sessions_since
from .cashflow import describe_entries, ledger_path, load_ledger
from .config import load_account
from .errors import SYNTHETIC_DATA_WARNING, InvVolError, fail
from .fsutil import atomic_write_text
from .holdings import Holdings, held_assets, holdings_path, load_holdings
from .service import load_market_source
from .valuation import NAV_MAX_LAG, load_quotes, value_portfolio

HISTORY_NAME = re.compile(r"^\d{8}-\d{6}-\d{6}-[a-f0-9]{8}\.json$")
TRADING_DAYS = 252
MIN_XIRR_DAYS = 30


# ---------------------------------------------------------------------------
# snapshot timeline and market tables
# ---------------------------------------------------------------------------


def _history_files(account_dir: Path) -> list[Path]:
    history = account_dir / "history"
    if not history.is_dir():
        return []
    return sorted(path for path in history.glob("*.json") if HISTORY_NAME.match(path.name))


def snapshot_timeline(root: str | Path, account_id: str) -> tuple[list[Holdings], dict[str, Any]]:
    """Every readable holdings snapshot ordered by as_of; duplicates keep the last saved."""
    base = holdings_path(root, account_id)
    if not base.exists() and not _history_files(base.parent):
        fail("HOLDINGS_MISSING", f"holdings snapshot not found: {base}")
    records: list[tuple[str, str, str, Holdings]] = []
    for file in _history_files(base.parent):
        try:
            snapshot = load_holdings(file)
        except InvVolError:
            continue
        records.append(
            (str(snapshot.as_of.date()), snapshot.updated_at or "", file.name, snapshot)
        )
    current: Holdings | None = None
    if base.exists():
        current = load_holdings(base)
        records.append((str(current.as_of.date()), current.updated_at or "", "current", current))
    if not records:
        fail("HOLDINGS_MISSING", f"no readable holdings snapshots for account {account_id}")
    records.sort(key=lambda item: (item[0], item[1], item[2]))
    by_day: dict[str, Holdings] = {}
    duplicates: set[str] = set()
    for day, _updated, _name, snapshot in records:
        if day in by_day:
            duplicates.add(day)
        by_day[day] = snapshot
    timeline = [by_day[day] for day in sorted(by_day)]
    info: dict[str, Any] = {"duplicate_dates": sorted(duplicates)}
    if current is not None and str(current.as_of.date()) < str(timeline[-1].as_of.date()):
        info["restore_detected"] = True
    return timeline, info


def _price_tables(
    panel: pd.DataFrame, symbols: list[str], days: pd.DatetimeIndex
) -> tuple[pd.DataFrame, pd.DataFrame]:
    values: dict[str, pd.Series] = {}
    dates: dict[str, pd.Series] = {}
    for symbol in symbols:
        if symbol not in panel.columns:
            fail("DATA_MISSING", f"missing price series for {symbol}")
        series = pd.to_numeric(panel[symbol], errors="coerce").dropna()
        series = series[series > 0].sort_index()
        if series.empty:
            fail("DATA_MISSING", f"missing positive price for {symbol}")
        series.index = pd.DatetimeIndex(series.index).normalize()
        series = series[~series.index.duplicated(keep="last")]
        union = series.index.union(days)
        values[symbol] = series.reindex(union).ffill().reindex(days)
        date_series = pd.Series(series.index, index=series.index)
        dates[symbol] = date_series.reindex(union).ffill().reindex(days)
    return pd.DataFrame(values, index=days), pd.DataFrame(dates, index=days)


def _quote_tables(
    quotes: dict[str, dict[str, float]], products: list[str], days: pd.DatetimeIndex
) -> tuple[pd.DataFrame, pd.DataFrame]:
    price_cols: dict[str, pd.Series] = {}
    date_cols: dict[str, pd.Series] = {}
    for product in products:
        raw = quotes.get(product) or {}
        if not raw:
            continue
        pairs = sorted((pd.Timestamp(day).normalize(), float(price)) for day, price in raw.items())
        index = pd.DatetimeIndex([pair[0] for pair in pairs])
        series = pd.Series([pair[1] for pair in pairs], index=index)
        date_series = pd.Series(index, index=index)
        union = index.union(days)
        price_cols[product] = series.reindex(union).ffill().reindex(days)
        date_cols[product] = date_series.reindex(union).ffill().reindex(days)
    return pd.DataFrame(price_cols, index=days), pd.DataFrame(date_cols, index=days)


def _optional_date_string(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return None
    parsed = pd.to_datetime(text, errors="coerce")
    return str(parsed.date()) if pd.notna(parsed) else None


def _action_events(actions: pd.DataFrame | None) -> dict[str, list[dict[str, Any]]]:
    events: dict[str, list[dict[str, Any]]] = {}
    if actions is None or actions.empty:
        return events
    frame = actions.copy()
    if "type" not in frame.columns and "event_type" in frame.columns:
        frame["type"] = frame["event_type"]
    frame["ex_date"] = pd.to_datetime(frame["ex_date"]).dt.normalize()
    for row in frame.sort_values("ex_date").to_dict("records"):
        symbol = str(row.get("symbol"))
        kind = str(row.get("type", row.get("event_type", "")))
        item: dict[str, Any] = {"ex": str(row["ex_date"].date()), "kind": kind}
        if kind == "split":
            item["ratio"] = float(row["ratio"])
        elif kind == "cash_dividend":
            item["cash"] = float(row["cash_per_share"])
            pay = row.get("pay_date")
            item["pay"] = _optional_date_string(pay) or item["ex"]
        events.setdefault(symbol, []).append(item)
    return events


class _MarketView:
    def __init__(
        self,
        prices: pd.DataFrame,
        price_days: pd.DataFrame,
        quote_prices: pd.DataFrame,
        quote_days: pd.DataFrame,
        events: dict[str, list[dict[str, Any]]],
        source: str | None = None,
    ) -> None:
        self.prices = prices
        self.price_days = price_days
        self.quote_prices = quote_prices
        self.quote_days = quote_days
        self.events = events
        self.source = source


def _equity_for(
    day: pd.Timestamp,
    snapshot: Holdings,
    cash: float,
    view: _MarketView,
) -> float:
    """Equity of one snapshot state on one day with ``cash`` already flow-adjusted."""
    day_str = str(day.date())
    price_row = view.prices.loc[day]
    price_day_row = view.price_days.loc[day]
    has_quotes = not view.quote_prices.empty
    quote_price_row = view.quote_prices.loc[day] if has_quotes else None
    quote_day_row = view.quote_days.loc[day] if has_quotes else None

    def price_of(symbol: str) -> tuple[float, str]:
        if symbol not in view.prices.columns:
            fail("DATA_MISSING", f"missing price for {symbol} by {day_str}")
        price = price_row.get(symbol)
        if price is None or pd.isna(price) or float(price) <= 0:
            fail("DATA_MISSING", f"missing price for {symbol} by {day_str}")
        price_day = price_day_row.get(symbol)
        if price_day is None or pd.isna(price_day):
            fail("DATA_MISSING", f"missing price for {symbol} by {day_str}")
        return float(price), str(pd.Timestamp(price_day).date())

    def quote_of(product: str) -> tuple[float, str]:
        if (
            quote_price_row is None
            or product not in view.quote_prices.columns
        ):
            fail(
                "DATA_MISSING",
                f"missing {product} NAV/price by {day_str}; run ivw quotes sync or set",
            )
        price = quote_price_row.get(product)
        quote_day = quote_day_row.get(product) if quote_day_row is not None else None
        if price is None or pd.isna(price) or quote_day is None or pd.isna(quote_day):
            fail(
                "DATA_MISSING",
                f"missing {product} NAV/price by {day_str}; run ivw quotes sync or set",
            )
        return float(price), str(pd.Timestamp(quote_day).date())

    total = 0.0
    receivable = 0.0
    snapshot_day = str(snapshot.as_of.date())
    cash_date = snapshot.cash_confirmed or snapshot_day

    for symbol, shares in snapshot.positions.items():
        price, price_date = price_of(symbol)
        since = snapshot.dates.get(symbol, snapshot_day)
        effective = int(shares)
        for event in view.events.get(symbol, ()):
            ex = event["ex"]
            if not since < ex <= price_date:
                continue
            if event["kind"] == "split":
                effective = round(effective * event["ratio"])
            elif event["kind"] == "cash_dividend" and cash_date < event.get("pay", ex):
                receivable += effective * event["cash"]
        total += effective * price

    for product, item in snapshot.products.items():
        kind = item["kind"]
        asset = item["asset"]
        if kind == "value":
            if item.get("basis") == "nav":
                price, quote_date = quote_of(product)
                if quote_date < item["reference_date"]:
                    fail("DATA_MISSING", f"quote predates the valuation anchor for {product}")
            else:
                if (
                    view.source
                    and item.get("source")
                    and (view.source == "fixture") != (item["source"] == "fixture")
                ):
                    fail("DATA_INVALID", f"cannot mix synthetic and real reference prices for {product}")
                price, price_date = price_of(asset)
                if price_date < item["reference_date"]:
                    fail("DATA_MISSING", f"quote predates the valuation anchor for {product}")
                for event in view.events.get(asset, ()):
                    if (
                        event["kind"] == "split"
                        and item["reference_date"] < event["ex"] <= price_date
                    ):
                        price *= event["ratio"]
            value = item["amount"] * price / item["reference"]
        else:
            price, _quote_date = quote_of(product)
            value = item["amount"] * price
        total += value

    for item in snapshot.pending.values():
        if item["kind"] == "buy":
            total += item["amount"]
        else:
            receivable += item["amount"]

    return total + cash + receivable


# ---------------------------------------------------------------------------
# XIRR and metrics
# ---------------------------------------------------------------------------


def _round(value: float | None, digits: int = 6) -> float | None:
    if value is None:
        return None
    number = round(float(value), digits)
    return 0.0 if number == 0 else number


def xirr(cashflows: list[tuple[Any, float]]) -> dict[str, Any]:
    """Annualised internal rate of return for dated cashflows (numpy bisection).

    Convention: investment (outflow) is negative, terminal value / withdrawal
    is positive.  Scans ``ln(1+r)`` for sign changes to bracket roots, then
    bisects each bracket; multiple roots are reported explicitly.
    """
    items: list[tuple[pd.Timestamp, float]] = []
    for day, amount in cashflows:
        value = float(amount)
        if not math.isfinite(value):
            return {"status": "unavailable", "annualized": None, "reason": "non-finite cashflow"}
        items.append((as_timestamp(day), value))
    if len(items) < 2:
        return {"status": "unavailable", "annualized": None, "reason": "not enough cashflows"}
    origin = min(item[0] for item in items)
    span_days = (max(item[0] for item in items) - origin).days
    if span_days <= 0:
        return {"status": "unavailable", "annualized": None, "reason": "cashflows span zero days"}
    terms = [((stamp - origin).days / 365.25, amount) for stamp, amount in items]

    def npv(rate: float) -> float:
        base = 1.0 + rate
        if base <= 0:
            return float("nan")
        total = 0.0
        for years, amount in terms:
            if years == 0:
                total += amount
                continue
            try:
                total += amount / (base ** years)
            except (OverflowError, ZeroDivisionError):
                return float("nan")
        return total

    grid = np.linspace(-9.2, math.log(11.0), 500)
    values: list[float] = []
    for point in grid:
        try:
            values.append(npv(math.exp(float(point)) - 1.0))
        except (OverflowError, ZeroDivisionError, ValueError):
            values.append(float("nan"))
    roots: list[float] = []
    for i in range(len(grid) - 1):
        left, right = values[i], values[i + 1]
        if not (math.isfinite(left) and math.isfinite(right)):
            continue
        if left == 0:
            roots.append(math.exp(float(grid[i])) - 1.0)
            continue
        if (left < 0) == (right < 0):
            continue
        lo = math.exp(float(grid[i])) - 1.0
        hi = math.exp(float(grid[i + 1])) - 1.0
        f_lo = left
        for _ in range(80):
            mid = (lo + hi) / 2.0
            f_mid = npv(mid)
            if not math.isfinite(f_mid):
                break
            if abs(f_mid) < 1e-10 or (hi - lo) < 1e-12:
                lo = hi = mid
                break
            if (f_lo < 0) != (f_mid < 0):
                hi = mid
            else:
                lo, f_lo = mid, f_mid
        roots.append((lo + hi) / 2.0)
    if not roots:
        return {"status": "unavailable", "annualized": None, "reason": "no real root"}
    unique: list[float] = []
    for root in sorted(roots):
        if not unique or abs(root - unique[-1]) > 1e-6:
            unique.append(root)
    chosen = min(unique, key=abs)
    return {
        "status": "ok" if len(unique) == 1 else "multiple_roots",
        "annualized": float(chosen),
        "roots": [_round(root, 8) for root in unique],
        "residual": float(npv(chosen)),
    }


def _longest_underwater(nav_series: pd.Series) -> int:
    peak = nav_series.cummax()
    longest = 0
    current = 0
    for flag in (nav_series < peak - 1e-12):
        current = current + 1 if flag else 0
        longest = max(longest, current)
    return longest


def _year_bounds(year: int) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """First and last XSHG sessions of a calendar year (None when out of calendar range)."""
    try:
        sessions = sessions_between(as_timestamp(date(year, 1, 1)), as_timestamp(date(year, 12, 31)))
    except InvVolError:
        return None, None
    if len(sessions) == 0:
        return None, None
    return sessions[0], sessions[-1]


# ---------------------------------------------------------------------------
# core computation
# ---------------------------------------------------------------------------


def compute_performance(
    root: str | Path,
    account_id: str,
    *,
    as_of: str | pd.Timestamp | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    root = Path(root)
    account, system, _assets = load_account(root, account_id)
    ledger = load_ledger(ledger_path(root, account_id), account=account_id)
    timeline, timeline_info = snapshot_timeline(root, account_id)
    timeline_days = [str(snapshot.as_of.date()) for snapshot in timeline]

    end = as_timestamp(as_of or date.today().isoformat())
    end_str = str(end.date())
    opening = ledger["opening"]
    if opening.get("date"):
        start_str = str(opening["date"])
        opening_source = "ledger"
    else:
        start_str = timeline_days[0]
        opening_source = "auto"
    start = as_timestamp(start_str)
    if end < start:
        fail("PERFORMANCE_INVALID", f"as-of {end_str} is before tracking start {start_str}")
    if start_str < timeline_days[0]:
        fail(
            "PERFORMANCE_INVALID",
            f"tracking start {start_str} is before the earliest holdings snapshot "
            f"({timeline_days[0]}); provide that day's snapshot or move the opening date later",
        )
    effective_index = bisect.bisect_right(timeline_days, end_str) - 1
    if effective_index < 0:
        fail("PERFORMANCE_INVALID", f"no holdings snapshot on or before {end_str}")

    sessions = sessions_between(start, end)
    daily: list[pd.Timestamp] = [start]
    daily.extend(stamp for stamp in sessions if stamp > start)
    if daily[-1] < end:
        daily.append(end)
    days = pd.DatetimeIndex(daily)
    day_strs = [str(stamp.date()) for stamp in days]

    symbols: set[str] = set(account.universe)
    products: set[str] = set()
    for snapshot in timeline:
        symbols |= held_assets(snapshot)
        products |= set(snapshot.products)
    ordered_symbols = sorted(symbols)
    if not source and account.data_source == "snapshot" and (root / system.db).exists():
        selected = "db"
    else:
        selected = source or account.data_source
    market = load_market_source(root, system, ordered_symbols, selected, end)
    panel = market.panel.copy()
    panel.index = pd.DatetimeIndex(panel.index).normalize()
    panel = panel.sort_index().loc[:end]
    if panel.empty:
        fail("DATA_MISSING", f"no market data on or before {end_str}")
    prices, price_days = _price_tables(panel, ordered_symbols, days)
    quotes = load_quotes(holdings_path(root, account_id).parent)
    quote_prices, quote_days = _quote_tables(quotes, sorted(products), days)
    view = _MarketView(
        prices, price_days, quote_prices, quote_days, _action_events(market.actions),
        source=selected,
    )

    entries = ledger["entries"]
    flow_totals: dict[str, float] = {}
    for item in entries:
        flow_totals[item["date"]] = flow_totals.get(item["date"], 0.0) + float(item["amount"])
    flow_keys = sorted(flow_totals)
    flow_cum = (
        np.cumsum(np.array([flow_totals[key] for key in flow_keys], dtype=float))
        if flow_keys else np.array([], dtype=float)
    )

    def flow_between(after: str, upto: str) -> float:
        if upto <= after or not flow_keys:
            return 0.0
        i = bisect.bisect_right(flow_keys, upto)
        j = bisect.bisect_right(flow_keys, after)
        left = float(flow_cum[i - 1]) if i > 0 else 0.0
        right = float(flow_cum[j - 1]) if j > 0 else 0.0
        return round(left - right, 2)

    nav_values: list[float] = []
    equity_values: list[float] = []
    nav = 1.0
    previous_equity: float | None = None
    for index, (day, day_str) in enumerate(zip(days, day_strs)):
        snapshot_index = bisect.bisect_right(timeline_days, day_str) - 1
        if snapshot_index < 0:
            fail("PERFORMANCE_INVALID", f"no holdings snapshot on or before {day_str}")
        snapshot = timeline[snapshot_index]
        snapshot_day = timeline_days[snapshot_index]
        cash = round(snapshot.cash + flow_between(snapshot_day, day_str), 2)
        equity = _equity_for(day, snapshot, cash, view)
        if not math.isfinite(equity) or equity <= 0:
            fail("PERFORMANCE_INVALID", f"portfolio equity is not positive on {day_str}: {equity:.2f}")
        if index == 0:
            nav = 1.0
        else:
            assert previous_equity is not None
            day_flow = flow_between(day_strs[index - 1], day_str)
            pre_flow_equity = equity - day_flow
            if pre_flow_equity <= 0:
                fail("PERFORMANCE_INVALID", f"equity before flow is not positive on {day_str}")
            nav = nav * pre_flow_equity / previous_equity
        nav_values.append(nav)
        equity_values.append(equity)
        previous_equity = equity

    opening_equity = float(equity_values[0])
    ending_equity = float(equity_values[-1])
    tracked_entries = [item for item in entries if start_str < item["date"] <= end_str]
    tracked_net = round(sum(float(item["amount"]) for item in tracked_entries), 2)
    ending_rounded = round(ending_equity, 2)
    opening_rounded = round(opening_equity, 2)
    net_invested = round(opening_equity + tracked_net, 2)
    cumulative_pnl = round(ending_rounded - net_invested, 2)

    nav_series = pd.Series(nav_values, index=days, dtype=float)
    equity_series = pd.Series(equity_values, index=days, dtype=float)
    twrr_cumulative = float(nav_series.iloc[-1] - 1.0)
    span_days = int((days[-1] - days[0]).days)
    if span_days > 0 and float(nav_series.iloc[-1]) > 0:
        twrr_annualized = float(nav_series.iloc[-1]) ** (365.25 / span_days) - 1.0
    else:
        twrr_annualized = 0.0
    returns = nav_series.pct_change().dropna()
    if len(returns) > 1:
        std = float(returns.std(ddof=1))
    else:
        std = 0.0
    annual_volatility = std * math.sqrt(TRADING_DAYS)
    sharpe = float(returns.mean() / std * math.sqrt(TRADING_DAYS)) if std > 0 else 0.0
    drawdown = nav_series / nav_series.cummax() - 1.0
    max_drawdown = float(drawdown.min()) if len(drawdown) else 0.0
    calmar = float(twrr_annualized / abs(max_drawdown)) if max_drawdown < 0 else None
    longest_underwater = _longest_underwater(nav_series)

    cashflows: list[tuple[Any, float]] = [(days[0], -opening_equity)]
    for item in tracked_entries:
        cashflows.append((as_timestamp(item["date"]), -float(item["amount"])))
    cashflows.append((days[-1], ending_equity))
    xirr_result = xirr(cashflows)
    mwrr: dict[str, Any] = {
        "status": xirr_result.get("status"),
        "annualized": (
            _round(xirr_result["annualized"], 6)
            if xirr_result.get("annualized") is not None else None
        ),
        "short_period": span_days < MIN_XIRR_DAYS,
        "span_days": span_days,
    }
    if xirr_result.get("reason"):
        mwrr["reason"] = xirr_result["reason"]
    if xirr_result.get("status") == "multiple_roots":
        mwrr["warning"] = "XIRR 存在多个解，取最接近 0 的根"
    if mwrr["short_period"] and mwrr["annualized"] is not None:
        prefix = f"{mwrr['warning']}；" if mwrr.get("warning") else ""
        mwrr["warning"] = prefix + "统计区间不足 30 天，年化 MWRR 仅作参考"

    flows_by_year: dict[int, float] = {}
    for item in tracked_entries:
        year = int(item["date"][:4])
        flows_by_year[year] = flows_by_year.get(year, 0.0) + float(item["amount"])
    years = sorted({int(stamp.year) for stamp in days})
    yearly: list[dict[str, Any]] = []
    previous_nav = 1.0
    for year in years:
        indices = [i for i, stamp in enumerate(days) if int(stamp.year) == year]
        last_index = indices[-1]
        last_nav = nav_values[last_index]
        first_session, last_session = _year_bounds(year)
        if first_session is None or last_session is None:
            start_partial = year == int(days[0].year) and (days[0].month, days[0].day) != (1, 1)
            end_partial = year == int(days[-1].year) and (days[-1].month, days[-1].day) != (12, 31)
        else:
            start_partial = year == int(days[0].year) and days[0] > first_session
            end_partial = year == int(days[-1].year) and days[-1] < last_session
        yearly.append({
            "year": year,
            "return": _round(last_nav / previous_nav - 1.0, 6),
            "ending_equity": round(float(equity_series.iloc[last_index]), 2),
            "net_flow": round(flows_by_year.get(year, 0.0), 2),
            "partial": bool(start_partial or end_partial),
            "from_start": year == int(days[0].year),
        })
        previous_nav = last_nav

    flow_rows: list[dict[str, Any]] = []
    for row in describe_entries(entries):
        nav_at = None
        nav_date = None
        equity_after = None
        if row["status"] == "active" and start_str < row["date"] <= end_str:
            position = bisect.bisect_left(day_strs, row["date"])
            if position < len(day_strs):
                nav_at = round(nav_values[position], 6)
                nav_date = day_strs[position]
                equity_after = round(equity_values[position], 2)
        flow_rows.append({
            "id": row["id"],
            "date": row["date"],
            "amount": row["amount"],
            "note": row["note"],
            "source": row["source"],
            "request_id": row["request_id"],
            "recorded_at": row["recorded_at"],
            "void_of": row.get("void_of", ""),
            "status": row["status"],
            "nav_at": nav_at,
            "nav_date": nav_date,
            "equity_after": equity_after,
        })

    warnings: list[str] = []
    notes: list[str] = []
    if selected == "fixture":
        warnings.append(SYNTHETIC_DATA_WARNING)
    if timeline_info.get("restore_detected"):
        notes.append("当前持仓快照日期早于历史中较新的快照，可能执行过 restore")
    latest_snapshot = timeline[effective_index]
    latest_day = timeline_days[effective_index]
    if latest_day != end_str:
        notes.append(f"持仓快照最新为 {latest_day}；其后按该快照份额与行情估算")
    if effective_index < len(timeline) - 1:
        notes.append(f"已有晚于 {end_str} 的持仓快照，本次未使用")
    pre_start_count = sum(1 for item in entries if item["date"] <= start_str)
    if pre_start_count:
        notes.append(f"建账日及之前有 {pre_start_count} 笔流水，已计入期初权益")
    after_end_count = sum(1 for item in entries if item["date"] > end_str)
    if after_end_count:
        notes.append(f"有 {after_end_count} 笔流水晚于统计截止日，本次未计入")
    abnormal_moves = []
    for index in range(1, len(nav_values)):
        previous = nav_values[index - 1]
        if previous <= 0:
            continue
        change = nav_values[index] / previous - 1.0
        if (
            abs(change) > 0.08
            and abs(flow_between(day_strs[index - 1], day_strs[index])) < 0.005
        ):
            abnormal_moves.append(f"{day_strs[index]} {change:+.1%}")
    if abnormal_moves:
        notes.append(
            "单位净值单日变动超过 8% 且当日无流水：" + "、".join(abnormal_moves[:3]) +
            "；若当天有过入金/出金，请用 ivw cashflow add 补记"
        )

    stale: list[str] = []
    for symbol in sorted(latest_snapshot.positions):
        if symbol in price_days.columns:
            price_day = price_days.iloc[-1].get(symbol)
            if price_day is not None and not pd.isna(price_day):
                price_day_str = str(pd.Timestamp(price_day).date())
                if price_day_str < end_str:
                    stale.append(f"{symbol}@{price_day_str}")
    if stale:
        warnings.append("行情未覆盖到截止日：" + ", ".join(stale))
    for product in sorted(latest_snapshot.products):
        if product not in quote_days.columns:
            warnings.append(f"产品 {product} 缺少报价")
            continue
        quote_day = quote_days.iloc[-1].get(product)
        if quote_day is None or pd.isna(quote_day):
            warnings.append(f"产品 {product} 缺少截至 {end_str} 的净值或价格")
            continue
        quote_day_str = str(pd.Timestamp(quote_day).date())
        if quote_day_str < end_str:
            try:
                lag = sessions_since(quote_day_str, end)
            except InvVolError:
                lag = 0
            if lag > NAV_MAX_LAG:
                warnings.append(
                    f"产品 {product} 净值/价格截至 {quote_day_str}，滞后 {lag} 个交易日"
                )

    diagnostics: dict[str, Any] = {
        "source": selected,
        "market_date": str(panel.index.max().date()),
        "latest_snapshot": latest_day,
        "snapshot_count": len(timeline),
        "timeline_dates": timeline_days,
        "duplicate_dates": timeline_info.get("duplicate_dates", []),
        "opening_source": opening_source,
        "flows_in_window": len([
            row for row in flow_rows
            if row["status"] == "active" and start_str < row["date"] <= end_str
        ]),
        "flows_since_snapshot": flow_between(latest_day, end_str),
    }
    if opening.get("equity") is not None:
        stored = float(opening["equity"])
        diagnostics["opening_stored_equity"] = stored
        if abs(stored - opening_rounded) > 1.0:
            notes.append(
                f"账本期初权益 {stored:,.2f} 与按快照重建的 {opening_rounded:,.2f} 不同，"
                "已按重建值计算"
            )
    try:
        portfolio_view = value_portfolio(
            latest_snapshot, account.universe, panel, end, market.actions, quotes, source=selected
        )
        flows_after = flow_between(latest_day, end_str)
        expected = float(portfolio_view["equity"]) + flows_after
        difference = round(ending_rounded - expected, 2)
        diagnostics["reconcile"] = {
            "reconstructed_equity": ending_rounded,
            "value_portfolio_equity": round(float(portfolio_view["equity"]), 2),
            "flows_after_snapshot": flows_after,
            "difference": difference,
        }
        if abs(difference) > 0.05:
            warnings.append(f"重建权益与持仓估值对账差异 {difference:+,.2f} 元，请检查快照与流水")
    except InvVolError as exc:
        diagnostics["reconcile"] = {"error": f"{exc.code}: {exc.message}"}
        notes.append(f"未能完成对账：{exc.code}: {exc.message}")

    return {
        "account_id": account.id,
        "label": account.label,
        "as_of": end_str,
        "start": start_str,
        "opening": {
            "date": start_str,
            "source": opening_source,
            "equity": opening_rounded,
            "stored_equity": opening.get("equity"),
        },
        "opening_equity": opening_rounded,
        "ending_equity": ending_rounded,
        "tracked_net_flow": tracked_net,
        "net_invested": net_invested,
        "cumulative_pnl": cumulative_pnl,
        "twrr": {
            "cumulative_return": _round(twrr_cumulative, 6),
            "annualized": _round(twrr_annualized, 6),
            "days": span_days,
            "years": round(span_days / 365.25, 4),
        },
        "mwrr": mwrr,
        "max_drawdown": _round(max_drawdown, 6),
        "current_drawdown": _round(float(drawdown.iloc[-1]), 6),
        "annual_volatility": _round(annual_volatility, 6),
        "sharpe": _round(sharpe, 6),
        "calmar": _round(calmar, 6) if calmar is not None else None,
        "longest_underwater": int(longest_underwater),
        "yearly": yearly,
        "flows": flow_rows,
        "nav": [
            [day_strs[i], _round(nav_values[i], 6), round(equity_values[i], 2)]
            for i in range(len(day_strs))
        ],
        "warnings": warnings,
        "notes": notes,
        "diagnostics": diagnostics,
        "source": selected,
    }


def render_performance_text(payload: dict[str, Any]) -> str:
    warnings = payload.get("warnings") or []
    notes = payload.get("notes") or []
    lines = [
        f"{payload['account_id']} · 实盘收益 · 截至 {payload['as_of']}",
        f"- 统计区间：{payload['start']} ~ {payload['as_of']}"
        f"（{payload['twrr']['days']} 天，建账来源 {payload['opening']['source']}）",
        f"- 期末权益：{payload['ending_equity']:,.2f} 元；累计净投入：{payload['net_invested']:,.2f} 元；"
        f"累计收益：{payload['cumulative_pnl']:+,.2f} 元",
        f"- 时间加权 TWRR：累计 {payload['twrr']['cumulative_return']:+.2%}，"
        f"年化 {payload['twrr']['annualized']:+.2%}",
    ]
    mwrr = payload["mwrr"]
    if mwrr.get("annualized") is not None:
        line = f"- 资金加权 MWRR（XIRR）：年化 {mwrr['annualized']:+.2%}"
        if mwrr.get("warning"):
            line += f"（{mwrr['warning']}）"
        lines.append(line)
    else:
        lines.append(f"- 资金加权 MWRR（XIRR）：无法计算（{mwrr.get('reason') or mwrr.get('status')}）")
    calmar = payload.get("calmar")
    calmar_text = f"{calmar:.2f}" if calmar is not None else "—"
    lines.append(
        f"- 最大回撤 {payload['max_drawdown']:.2%}；年化波动 {payload['annual_volatility']:.2%}；"
        f"夏普 {payload['sharpe']:.2f}；卡玛 {calmar_text}"
    )
    if payload.get("html_report"):
        lines.append(f"- 报告：{payload['html_report']}")
    for note in notes:
        lines.append(f"> {note}")
    for warning in warnings:
        lines.append(f"! {warning}")
    return "\n".join(lines)


def render_html(payload: dict[str, Any]) -> str:
    template_file = Path(__file__).with_name("templates") / "performance.html"
    echarts_file = Path(__file__).with_name("static") / "echarts.min.js"
    if not template_file.exists():
        fail("PERFORMANCE_INVALID", f"missing report template: {template_file}")
    if not echarts_file.exists():
        fail("PERFORMANCE_INVALID", f"missing bundled ECharts asset: {echarts_file}")
    template = template_file.read_text(encoding="utf-8")
    chart_js = echarts_file.read_text(encoding="utf-8").replace("</script", "<\\/script")
    data = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        .replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    title = html.escape(f"{payload.get('label') or payload.get('account_id')} · 实盘收益")
    subtitle = html.escape(f"截至 {payload.get('as_of')} · 自 {payload.get('start')} 起")
    replacements = {
        "TITLE": title,
        "SUBTITLE": subtitle,
        "ECHARTS": chart_js,
        "DATA": data,
    }
    return re.sub(
        r"__(TITLE|SUBTITLE|ECHARTS|DATA)__",
        lambda match: replacements[match.group(1)],
        template,
    )


def write_performance_report(
    root: str | Path,
    account_id: str,
    *,
    as_of: str | pd.Timestamp | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    payload = compute_performance(root, account_id, as_of=as_of, source=source)
    html = render_html(payload)
    path = Path(root) / "accounts" / account_id / "reports" / "performance.html"
    atomic_write_text(path, html)
    payload["html_report"] = str(path)
    return payload


def refresh_after_write(root: str | Path, account_id: str) -> dict[str, Any] | None:
    """Best-effort report refresh hook after state-changing commands.

    Runs only when the account already uses the feature (cash-flow ledger or
    an existing performance.html), so untouched accounts pay no cost and can
    never be broken by missing data.
    """
    base = Path(root) / "accounts" / account_id
    if not ledger_path(root, account_id).exists() and not (
        base / "reports" / "performance.html"
    ).exists():
        return None
    try:
        payload = write_performance_report(root, account_id)
    except Exception as exc:  # noqa: BLE001 - hook must never block the primary write
        detail = f"{exc.code}: {exc.message}" if isinstance(exc, InvVolError) else str(exc)
        return {"refreshed": False, "error": detail}
    return {"refreshed": True, "html_report": payload["html_report"]}
