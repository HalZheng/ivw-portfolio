"""Value actual products in the strategy's asset buckets. No network on reads."""

import json
import math
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp, sessions_since
from .config import AccountConfig, load_assets
from .errors import fail
from .fsutil import atomic_write_text
from .holdings import (
    Holdings, SYMBOL, held_assets, holdings_path, load_holdings, positive, snapshot_date,
)
from .locks import file_lock
from .market import fetch_tencent

NAV_MAX_LAG = 2


def account_quote_products(root: Path, account: AccountConfig) -> dict[str, dict[str, str]]:
    """Products whose NAV/price must stay fresh for one account.

    Includes held mapped products (otc/exchange) and 6-digit OTC fund codes
    referenced by ``account.preferences`` buy/sell choices even before they are
    held, so a first-time OTC purchase never plans with a missing/stale NAV.
    """
    assets = load_assets(root)
    products: dict[str, dict[str, str]] = {}
    path = holdings_path(root, account.id)
    if path.exists():
        for code, item in load_holdings(path).products.items():
            kind = str(item.get("kind") or "")
            if kind in {"otc", "exchange"} and re.fullmatch(r"\d{6}", str(code)):
                products[str(code)] = {"kind": kind}
    for choices in (account.preferences or {}).values():
        for side in ("buy", "sell"):
            code = str(choices.get(side) or "")
            if re.fullmatch(r"\d{6}", code) and code not in products:
                products[code] = {"kind": "exchange" if code in assets else "otc"}
    return products


def _optional_date_string(value) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return None
    parsed = pd.to_datetime(text, errors="coerce")
    return str(parsed.date()) if pd.notna(parsed) else None


def action_events(actions: pd.DataFrame | None) -> dict[str, list[dict[str, Any]]]:
    """Pre-index corporate actions by symbol in ex-date order."""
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
            item["ratio"] = positive(row["ratio"], "split ratio")
        elif kind == "cash_dividend":
            item["cash"] = positive(row["cash_per_share"], "dividend")
            pay = row.get("pay_date")
            item["pay"] = _optional_date_string(pay) or item["ex"]
        events.setdefault(symbol, []).append(item)
    return events


def load_quotes(directory: Path) -> dict:
    path = directory / "quotes.json"
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf8"))
        return {k: {snapshot_date(d): positive(p, k) for d, p in series.items()}
                for k, series in raw.items()}
    except (ValueError, AttributeError):
        fail("DATA_INVALID", f"invalid quotes: {path}")


def update_quotes(directory: Path, day: str, prices: list[str], sync: dict) -> dict:
    fetched: dict[str, dict[str, float]] = {}
    manual: dict[str, float] = {}
    changed: dict[str, str] = {}
    for product, item in sync.items():
        if item["kind"] == "value" or not re.fullmatch(r"\d{6}", product):
            continue
        try:
            if item["kind"] == "otc":
                url = f"https://fund.eastmoney.com/pingzhongdata/{product}.js"
                with urllib.request.urlopen(url, timeout=15) as response:
                    text = response.read().decode("utf8")
                match = re.search(r"Data_netWorthTrend\s*=\s*(.*?);", text)
                rows = json.loads(match.group(1)) if match else []
                series = {str(pd.Timestamp(row["x"], unit="ms", tz="Asia/Shanghai").date()): row["y"]
                          for row in rows}
            else:
                start = pd.Timestamp(day) - pd.Timedelta(days=30)
                bars = fetch_tencent(product, start, day)
                series = {str(row.date.date()): row.close for row in bars.itertuples()}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            fail("DATA_FETCH_FAILED", f"{product}: {exc}")
        data = {d: positive(p, product) for d, p in series.items() if d <= day and p is not None}
        if not data:
            fail("DATA_MISSING", f"no quotes for {product} by {day}")
        fetched[product] = data
        changed[product] = max(data)
    for pair in prices:
        product, sep, value = pair.partition("=")
        if not sep or not SYMBOL.fullmatch(product):
            fail("DATA_INVALID", "use --price PRODUCT=PRICE")
        manual[product] = positive(value, product)
        changed[product] = day
    if not changed:
        fail("DATA_MISSING", "no mapped products to sync; use --price PRODUCT=PRICE")
    lock = directory / ".quotes.lock"
    with file_lock(
        lock,
        busy_code="QUOTES_BUSY",
        busy_message="another quotes update is in progress for this account",
    ):
        quotes = load_quotes(directory)
        for product, data in fetched.items():
            dest = quotes.setdefault(product, {})
            for date, price in data.items():
                # Fetched values replace existing ones so corrected NAVs and
                # fixes to mistyped manual quotes propagate on the next sync.
                dest[date] = price
        for product, price in manual.items():
            quotes.setdefault(product, {})[day] = price
        atomic_write_text(directory / "quotes.json", json.dumps(quotes, sort_keys=True))
    return changed


def last_price(panel, symbol, day, *, skip_missing=False):
    if symbol not in panel:
        fail("DATA_MISSING", f"missing price for {symbol} by {day}")
    available = panel.loc[:day, symbol]
    if skip_missing:
        available = available.dropna()
    if available.empty:
        fail("DATA_MISSING", f"missing price for {symbol} by {day}")
    return str(available.index[-1].date()), positive(available.iloc[-1], symbol)


def quote_at(quotes, product, day):
    series = quotes.get(product, {})
    date = max((d for d in series if d <= day), default=None)
    if not date:
        fail("DATA_MISSING", f"missing {product} NAV/price by {day}; run ivw quotes sync or set")
    return date, series[date]


def price_tables(
    panel: pd.DataFrame, symbols: list[str], days: pd.DatetimeIndex
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Forward-fill closes and their true market dates onto ``days``."""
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


def quote_tables(
    quotes: dict[str, dict[str, float]], products: list[str], days: pd.DatetimeIndex
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Forward-fill NAV/market quotes and their quote dates onto ``days``."""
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


class MarketView:
    """Daily price and NAV rows plus corporate-action events for one valuation window."""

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

    def price(self, day: pd.Timestamp, symbol: str) -> tuple[float, str]:
        day_str = str(day.date())
        if symbol not in self.prices.columns:
            fail("DATA_MISSING", f"missing price for {symbol} by {day_str}")
        price = self.prices.at[day, symbol]
        price_day = self.price_days.at[day, symbol]
        if price is None or pd.isna(price) or float(price) <= 0:
            fail("DATA_MISSING", f"missing price for {symbol} by {day_str}")
        if price_day is None or pd.isna(price_day):
            fail("DATA_MISSING", f"missing price for {symbol} by {day_str}")
        return float(price), str(pd.Timestamp(price_day).date())

    def quote(self, day: pd.Timestamp, product: str) -> tuple[float, str]:
        day_str = str(day.date())
        message = f"missing {product} NAV/price by {day_str}; run ivw quotes sync or set"
        if product not in self.quote_prices.columns:
            fail("DATA_MISSING", message)
        price = self.quote_prices.at[day, product]
        quote_day = self.quote_days.at[day, product]
        if price is None or pd.isna(price) or quote_day is None or pd.isna(quote_day):
            fail("DATA_MISSING", message)
        return float(price), str(pd.Timestamp(quote_day).date())


@dataclass
class Valuation:
    values: dict[str, float]
    positions: dict[str, int]
    details: list[dict[str, Any]]
    receivable: float
    total: float
    warnings: list[str]
    stale: list[str]


def value_state(
    day: pd.Timestamp,
    snapshot: Holdings,
    view: MarketView,
    *,
    assets: dict[str, float] | None = None,
    stamp: pd.Timestamp | None = None,
    market_date: str | None = None,
    collect: bool = False,
) -> Valuation:
    """Value one snapshot state on one day across direct, mapped and pending holdings.

    ``collect`` builds the detail rows and diagnostics needed by live valuation;
    the daily performance series calls it without diagnostics.
    """
    day_str = str(day.date())
    values = dict(assets or {})
    positions: dict[str, int] = {}
    details: list[dict[str, Any]] = []
    warnings: list[str] = []
    stale: list[str] = []
    receivable = 0.0
    total = 0.0
    snapshot_day = str(snapshot.as_of.date())
    cash_date = snapshot.cash_confirmed or snapshot_day

    for symbol, shares in snapshot.positions.items():
        price, price_date = view.price(day, symbol)
        since = snapshot.dates.get(symbol, snapshot_day)
        effective = int(shares)
        for event in view.events.get(symbol, ()):
            ex = event["ex"]
            if not since < ex <= price_date:
                continue
            if event["kind"] == "split":
                effective = round(effective * event["ratio"])
                if collect:
                    warnings.append(f"{symbol} 已按 {ex} 折算估计份额，请核对")
            elif event["kind"] == "cash_dividend" and cash_date < event.get("pay", ex):
                receivable += effective * event["cash"]
                if collect:
                    warnings.append(f"{symbol} {ex} 分红待核对，未计入可用现金")
        positions[symbol] = effective
        value = effective * price
        values[symbol] = values.get(symbol, 0.0) + value
        total += value
        if collect:
            details.append(dict(product=symbol, asset=symbol, kind="exchange", shares=effective,
                                price=price, price_date=price_date, as_of=since,
                                value=round(value, 2)))

    for product, item in snapshot.products.items():
        asset, kind = item["asset"], item["kind"]
        if kind == "value":
            if item.get("basis") == "nav":
                price, date = view.quote(day, product)
            else:
                if (view.source and item.get("source")
                        and (view.source == "fixture") != (item["source"] == "fixture")):
                    fail("DATA_INVALID",
                         f"cannot mix synthetic and real reference prices for {product}")
                price, date = view.price(day, asset)
                for event in view.events.get(asset, ()):
                    if (event["kind"] == "split"
                            and item["reference_date"] < event["ex"] <= date):
                        price *= event["ratio"]
            if date < item["reference_date"]:
                fail("DATA_MISSING", f"quote predates the valuation anchor for {product}")
            value = item["amount"] * price / item["reference"]
            product_shares = None
            if collect:
                warnings.append(
                    f"{product} 按 {item.get('basis', 'ETF')} 价格变化估算，非实际余额"
                )
        else:
            price, date = view.quote(day, product)
            product_shares = item["amount"]
            value = product_shares * price
        if collect:
            if kind != "value" or item.get("basis") == "nav":
                limit = 0 if kind == "exchange" else NAV_MAX_LAG
                lag = sessions_since(date, stamp or day) if date < day_str else 0
                if lag > limit:
                    stale.append(
                        f"{product} 净值或价格截至 {date}，滞后 {lag} 个交易日（上限 {limit}）"
                    )
                elif market_date is not None and date < market_date:
                    warnings.append(f"{product} 净值或价格截至 {date}，请核对")
            details.append(dict(product=product, asset=asset, kind=kind, shares=product_shares,
                                price=price, price_date=date, as_of=item["as_of"],
                                value=round(value, 2)))
        values[asset] = values.get(asset, 0.0) + value
        total += value

    for key, item in snapshot.pending.items():
        if item["kind"] == "buy":
            values[item["asset"]] = values.get(item["asset"], 0.0) + item["amount"]
            total += item["amount"]
        else:
            receivable += item["amount"]
        if collect:
            warnings.append(f"{key} 在途，暂停调整 {item['asset']}，确认后更新实际持仓")

    return Valuation(values, positions, details, receivable, total, warnings, stale)


def equity_for(day: pd.Timestamp, snapshot: Holdings, cash: float, view: MarketView) -> float:
    """Equity of one snapshot state on one day with ``cash`` already flow-adjusted."""
    state = value_state(day, snapshot, view)
    return state.total + cash + state.receivable


def value_portfolio(holdings: Holdings, universe, panel, as_of, actions=None, quotes=None,
                    *, source=None, allow_empty=False, require_fresh=False):
    """Incoming subscriptions are already paid; redemptions already removed from shares."""
    stamp = as_timestamp(as_of)
    day = str(stamp.date())
    if holdings.as_of > stamp:
        fail("HOLDINGS_AFTER_SIGNAL", "cannot value a later snapshot on an earlier date")
    quotes = quotes or {}
    base = list(universe)
    outside = sorted(held_assets(holdings) - set(base))
    asset_order = [*base, *outside]
    days = pd.DatetimeIndex([stamp])
    prices, price_days = price_tables(panel, asset_order, days)
    quote_prices, quote_days = quote_tables(quotes, list(holdings.products), days)
    view = MarketView(
        prices, price_days, quote_prices, quote_days, action_events(actions), source=source
    )
    day_prices = {symbol: view.price(stamp, symbol) for symbol in asset_order}
    market_date = min(day_prices[symbol][1] for symbol in base)
    warnings: list[str] = []
    if outside:
        warnings.append(f"资产池外持仓将按目标 0 处理：{', '.join(outside)}")
    stale: list[str] = []
    if market_date < day:
        warnings.append(f"行情截至 {market_date}，查询日 {day}")
        for asset, (_value, date) in day_prices.items():
            lag = sessions_since(date, stamp)
            if lag:
                stale.append(f"{asset} ETF 行情截至 {date}，滞后 {lag} 个交易日")
    state = value_state(
        stamp, holdings, view,
        assets={symbol: 0.0 for symbol in asset_order},
        stamp=stamp, market_date=market_date, collect=True,
    )
    warnings.extend(state.warnings)
    stale.extend(state.stale)
    if stale:
        if require_fresh:
            fail("DATA_STALE", "；".join(stale))
        warnings.extend(f"DATA_STALE: {message}" for message in stale)
    values = state.values
    values["CASH"] = holdings.cash + state.receivable
    equity = sum(values.values())
    if not math.isfinite(equity) or (equity <= 0 and not allow_empty):
        fail("HOLDINGS_INVALID", "portfolio equity must be positive")
    return dict(values=values, equity=equity,
                weights={s: a / equity if equity else 0. for s, a in values.items()},
                available=holdings.cash,
                cash_date=holdings.cash_confirmed or str(holdings.as_of.date()),
                receivable=round(state.receivable, 2), positions=state.positions,
                products=state.details, pending=holdings.pending, warnings=warnings,
                market_date=market_date,
                prices={s: p for s, (p, _date) in day_prices.items()},
                outside=outside)
