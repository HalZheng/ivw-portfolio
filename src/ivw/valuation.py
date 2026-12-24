"""Value actual products in the strategy's asset buckets. No network on reads."""

import json
import math
import re
import urllib.request
from pathlib import Path

import pandas as pd

from .calendar import as_timestamp, sessions_since
from .errors import fail
from .fsutil import atomic_write_text
from .holdings import Holdings, SYMBOL, held_assets, positive, snapshot_date
from .locks import file_lock
from .market import fetch_tencent

NAV_MAX_LAG = 2


def _optional_date_string(value) -> str | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return None
    parsed = pd.to_datetime(text, errors="coerce")
    return str(parsed.date()) if pd.notna(parsed) else None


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
    assets = {s: 0. for s in [*base, *outside]}
    prices = {s: last_price(panel, s, stamp, skip_missing=True) for s in assets}
    market_date = min(prices[s][0] for s in base)
    warnings = []
    if outside:
        warnings.append(f"资产池外持仓将按目标 0 处理：{', '.join(outside)}")
    stale = []
    if market_date < day:
        warnings.append(f"行情截至 {market_date}，查询日 {day}")
        for asset, (date, _) in prices.items():
            lag = sessions_since(date, stamp)
            if lag:
                stale.append(f"{asset} ETF 行情截至 {date}，滞后 {lag} 个交易日")
    details = []
    positions = dict(holdings.positions)
    receivable = 0.
    cash_date = holdings.cash_confirmed or str(holdings.as_of.date())
    for asset, shares in holdings.positions.items():
        date, price = prices[asset]
        since = holdings.dates.get(asset, str(holdings.as_of.date()))
        if actions is not None and not actions.empty:
            events = actions[actions.symbol.astype(str) == asset].sort_values("ex_date")
            for event in events.to_dict("records"):
                ex = snapshot_date(event["ex_date"])
                if not since < ex <= date:
                    continue
                kind = event.get("type", event.get("event_type"))
                if kind == "split":
                    shares = round(shares * positive(event["ratio"], "split ratio"))
                    warnings.append(f"{asset} 已按 {ex} 折算估计份额，请核对")
                elif kind == "cash_dividend":
                    pay = _optional_date_string(event.get("pay_date")) or ex
                    if cash_date < pay:
                        receivable += shares * positive(event["cash_per_share"], "dividend")
                        warnings.append(f"{asset} {ex} 分红待核对，未计入可用现金")
        positions[asset] = shares
        assets[asset] += shares * price
        details.append(dict(product=asset, asset=asset, kind="exchange", shares=shares,
                            price=price, price_date=date, as_of=since, value=round(shares * price, 2)))
    for product, item in holdings.products.items():
        asset, kind = item["asset"], item["kind"]
        if kind == "value":
            if item.get("basis") == "nav":
                date, price = quote_at(quotes, product, day)
            else:
                if source and item.get("source") and (source == "fixture") != (item["source"] == "fixture"):
                    fail("DATA_INVALID", f"cannot mix synthetic and real reference prices for {product}")
                date, price = prices[asset]
                if actions is not None and not actions.empty:
                    for event in actions[actions.symbol.astype(str) == asset].to_dict("records"):
                        if (event.get("type", event.get("event_type")) == "split"
                                and item["reference_date"] < snapshot_date(event["ex_date"]) <= date):
                            price *= positive(event["ratio"], "split ratio")
            if date < item["reference_date"]:
                fail("DATA_MISSING", f"quote predates the valuation anchor for {product}")
            value = item["amount"] * price / item["reference"]
            shares = None
            warnings.append(f"{product} 按 {item.get('basis', 'ETF')} 价格变化估算，非实际余额")
        else:
            date, price = quote_at(quotes, product, day)
            shares = item["amount"]
            value = shares * price
        if kind != "value" or item.get("basis") == "nav":
            limit = 0 if kind == "exchange" else NAV_MAX_LAG
            lag = sessions_since(date, stamp) if date < day else 0
            if lag > limit:
                stale.append(f"{product} 净值或价格截至 {date}，滞后 {lag} 个交易日（上限 {limit}）")
            elif date < market_date:
                warnings.append(f"{product} 净值或价格截至 {date}，请核对")
        assets[asset] += value
        details.append(dict(product=product, asset=asset, kind=kind, shares=shares,
                            price=price, price_date=date, as_of=item["as_of"], value=round(value, 2)))
    for key, item in holdings.pending.items():
        if item["kind"] == "buy":
            assets[item["asset"]] += item["amount"]
        else:
            receivable += item["amount"]
        warnings.append(f"{key} 在途，暂停调整 {item['asset']}，确认后更新实际持仓")
    if stale:
        if require_fresh:
            fail("DATA_STALE", "；".join(stale))
        warnings.extend(f"DATA_STALE: {message}" for message in stale)
    assets["CASH"] = holdings.cash + receivable
    equity = sum(assets.values())
    if not math.isfinite(equity) or (equity <= 0 and not allow_empty):
        fail("HOLDINGS_INVALID", "portfolio equity must be positive")
    return dict(values=assets, equity=equity, weights={s: a / equity if equity else 0. for s, a in assets.items()},
                available=holdings.cash, cash_date=cash_date, receivable=round(receivable, 2),
                positions=positions, products=details, pending=holdings.pending, warnings=warnings,
                market_date=market_date, prices={s: p for s, (_, p) in prices.items()},
                outside=outside)
