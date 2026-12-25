"""Full and partial snapshot input. Only the latest balances are authoritative."""

import math
from datetime import datetime
from pathlib import Path

from .config import load_account
from .calendar import as_timestamp, shanghai_today
from .errors import fail
from .execution import fee_for
from .holdings import (
    SYMBOL, held_assets, holdings_hash, holdings_path, holdings_to_dict, load_holdings,
    make_holdings, parse_positions, positive, save_holdings, snapshot_date,
)
from .planner import plan_for
from .service import load_market_source
from .valuation import last_price, load_quotes, quote_at


def _plan_has_adjustments(plan: dict) -> bool:
    if any(int(order.get("shares") or 0) > 0 for order in plan.get("orders") or []):
        return True
    rows = (plan.get("guidance") or {}).get("rows") or []
    return any(abs(float(row.get("adjustment") or 0)) >= 0.005 for row in rows)


def _pair(raw, universe):
    left, sep, amount = raw.partition("=")
    key, _, asset = left.partition(":")
    asset = asset or key
    if not sep or not SYMBOL.fullmatch(key) or asset not in universe:
        fail("HOLDINGS_INVALID", f"expected ID:ASSET=NUMBER with a strategy asset: {raw}")
    return key, asset, amount


def write_snapshot(root: Path, args):
    account, system, _ = load_account(root, args.account)
    path = holdings_path(root, account.id)
    day = snapshot_date(args.date or shanghai_today())
    partial = args.holdings_command != "set"
    old = load_holdings(path) if partial else None
    allowed_assets = set(account.universe)
    if old:
        allowed_assets |= held_assets(old)
    if old and day < str(old.as_of.date()):
        fail("HOLDINGS_INVALID", "partial updates must not predate the current snapshot")
    if args.if_hash and (not path.exists() or holdings_hash(old or load_holdings(path)) != args.if_hash):
        fail("HOLDINGS_STALE", "expected a different snapshot; reload first")
    positions = dict(old.positions) if old else {}
    dates = dict(old.dates) if old else {"FULL": day, "CASH": day}
    products = dict(old.products) if old else {}
    pending = dict(old.pending) if old else {}
    confirmation = old.confirmation if old else {}
    cash = old.cash if old else args.cash
    if args.cash is not None or args.cash_change is not None:
        cash = args.cash if args.cash is not None else round(cash + args.cash_change, 2)
        dates["CASH"] = day
    direct = parse_positions(args.position or [])
    touched = set(direct)
    assets = set(direct)
    for key, shares in direct.items():
        if shares:
            positions[key] = shares
            dates[key] = day
        else:
            positions.pop(key, None)
            dates.pop(key, None)

    for kind in ("otc", "exchange", "value"):
        for raw in getattr(args, kind) or []:
            key, asset, amount = _pair(raw, allowed_assets)
            if key in touched or (key in account.universe and key != asset):
                fail("HOLDINGS_INVALID", f"ambiguous or duplicate product: {key}")
            touched.add(key)
            assets.add(asset)
            if amount == "0":
                if key not in products or products[key]["asset"] != asset:
                    fail("HOLDINGS_INVALID", f"no such product: {key}")
                del products[key]
                continue
            item = dict(asset=asset, kind=kind, amount=positive(amount, key), as_of=day)
            if kind == "value":
                quotes = load_quotes(path.parent)
                if any(d <= day for d in quotes.get(key, {})):
                    stamp, price = quote_at(quotes, key, day)
                    item["basis"] = "nav"
                else:
                    source = args.source or account.data_source
                    market = load_market_source(root, system, sorted({asset, *account.universe}),
                                                source, as_timestamp(day))
                    stamp, price = last_price(market.panel, asset, day)
                    item["basis"] = "ETF"
                    item["source"] = source
                item.update(reference_date=stamp, reference=price)
            products[key] = item
    for key in args.settle or []:
        if key not in pending:
            fail("HOLDINGS_INVALID", f"unknown pending id: {key}")
        item = pending.pop(key)
        if item["kind"] == "buy" and item["asset"] not in assets:
            fail("HOLDINGS_INVALID", "settling a buy requires updated holdings for that asset")
        if item["kind"] == "sell" and args.cash is None:
            fail("HOLDINGS_INVALID", "settling a redemption requires the actual --cash balance")
    for kind in ("buy", "sell"):
        for raw in getattr(args, "pending_" + kind) or []:
            key, asset, amount = _pair(raw, allowed_assets)
            if key in pending:
                fail("HOLDINGS_INVALID", f"duplicate pending id: {key}")
            if kind == "buy" and args.cash is None:
                fail("HOLDINGS_INVALID", "pending buy needs --cash after deduction")
            if kind == "sell" and partial and asset not in assets:
                fail("HOLDINGS_INVALID", "pending redemption needs remaining holdings for the asset")
            pending[key] = dict(asset=asset, kind=kind, amount=positive(amount, key), as_of=day)

    if not partial:
        if args.empty and (touched or pending):
            fail("HOLDINGS_INVALID", "--empty cannot be combined with holdings or pending amounts")
        if not args.empty and not (touched or pending):
            fail("HOLDINGS_INVALID", "provide every holding and pending amount, or --empty alone")
    changed = bool(touched or args.cash is not None or args.cash_change is not None
                   or args.pending_buy or args.pending_sell or args.settle)
    if partial and not changed and not args.confirm:
        fail("HOLDINGS_INVALID", "provide an updated balance, holding or confirmation")
    if args.confirm:
        _, plan = plan_for(path.parent, day)
        if day < plan["effective_date"] or plan["strategy_hash"] != account.spec.strategy_hash:
            fail("PLAN_STALE", "confirm the current strategy on or after its execution date")
        if args.plan_hash and args.plan_hash != plan["plan_hash"]:
            fail("PLAN_STALE", "the plan was replaced; review the latest plan")
        if (args.confirm != "skipped" and dates["FULL"] < plan["effective_date"]
                and _plan_has_adjustments(plan)):
            if not (assets or args.pending_buy) or args.cash is None:
                fail("HOLDINGS_INVALID", "confirm actual --cash and affected positions or use a full snapshot")
        confirmation = dict(plan_hash=plan["plan_hash"], status=args.confirm, date=day)
    notes = args.notes if args.notes is not None else (old.notes if old else "")
    result = make_holdings(day, cash, positions, dates=dates, products=products, pending=pending,
                           cash_confirmed=old.cash_confirmed if old and args.cash is None else day,
                           confirmation=confirmation, notes=notes,
                           updated_at=datetime.now().astimezone().isoformat(timespec="microseconds"))
    save_holdings(path, result, expected=holdings_hash(old) if old else args.if_hash)
    return result


def _resolve_order(orders: list[dict], key: str) -> dict:
    key = key.strip()
    for order in orders:
        if str(order.get("order_id")) == key:
            return order
    if key.isdigit():
        for order in orders:
            if str(order.get("sequence")) == key:
                return order
    matches = [
        order for order in orders
        if key == str(order.get("symbol")) or key == str(order.get("asset"))
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        fail("HOLDINGS_INVALID", f"ambiguous order key: {key}; use order_id or sequence")
    fail("HOLDINGS_INVALID", f"unknown order key: {key}")


def _parse_fill_item(orders: list[dict], raw: str) -> dict:
    key, separator, rest = raw.partition("=")
    key = key.strip()
    if not key:
        fail("HOLDINGS_INVALID", f"missing order key in fill: {raw}")
    order = _resolve_order(orders, key)
    shares_token = "all"
    price_token = ""
    if separator:
        shares_token, at, price_token = rest.partition("@")
    token = shares_token.strip().lower()
    planned_shares = int(order["shares"])
    if token in {"", "all", "full"}:
        shares = planned_shares
    else:
        try:
            shares = int(token)
        except ValueError:
            fail("HOLDINGS_INVALID", f"invalid fill shares in {raw}")
    if shares <= 0 or shares > planned_shares:
        fail(
            "HOLDINGS_INVALID",
            f"fill shares must be between 1 and {planned_shares} for {order['order_id']}",
        )
    if price_token.strip():
        price = positive(price_token.strip(), f"fill price in {raw}")
        price_defaulted = False
    else:
        price = positive(order.get("price_ref"), f"reference price for {order['order_id']}")
        price_defaulted = True
    amount = round(shares * price, 2)
    return {
        "order": order,
        "order_id": str(order["order_id"]),
        "sequence": int(order.get("sequence") or 0),
        "side": str(order["side"]),
        "symbol": str(order["symbol"]),
        "asset": str(order.get("asset") or order["symbol"]),
        "shares": shares,
        "price": round(price, 4),
        "amount": amount,
        "price_defaulted": price_defaulted,
    }


def record_fills(
    root: str | Path,
    account_id: str,
    *,
    fills: list[str],
    date_value: str | None = None,
    fee: float | None = None,
    plan_hash: str | None = None,
    if_hash: str | None = None,
    notes: str | None = None,
) -> dict:
    """Apply actual plan-order fills to one snapshot, updating cash atomically.

    Only exchange whole-lot ``orders`` in the covering plan are applied; OTC/value
    guidance rows still require ``holdings update/confirm``.  Fills may be partial
    and may be recorded across multiple invocations for the same plan.
    """
    base = Path(root)
    account, _system, _assets = load_account(base, account_id)
    path = holdings_path(base, account.id)
    if not path.exists():
        fail("HOLDINGS_MISSING", f"holdings snapshot not found: {path}")
    old = load_holdings(path)
    day = snapshot_date(date_value or shanghai_today())
    if day < str(old.as_of.date()):
        fail("HOLDINGS_INVALID", "partial updates must not predate the current snapshot")
    if if_hash and holdings_hash(old) != if_hash:
        fail("HOLDINGS_STALE", "expected a different snapshot; reload first")
    _, plan = plan_for(path.parent, day)
    if day < str(plan.get("effective_date")) or plan.get("strategy_hash") != account.spec.strategy_hash:
        fail("PLAN_STALE", "record fills on or after the current strategy plan's execution date")
    if plan_hash and plan_hash != plan.get("plan_hash"):
        fail("PLAN_STALE", "the plan was replaced; review the latest plan")
    if not fills:
        fail("HOLDINGS_INVALID", "provide at least one --fill")
    orders = [
        order for order in plan.get("orders") or []
        if int(order.get("shares") or 0) > 0
    ]
    if not orders:
        fail(
            "HOLDINGS_INVALID",
            "plan has no executable exchange orders; use holdings confirm/update for amount guidance",
        )

    prior_confirmation = old.confirmation or {}
    same_plan = prior_confirmation.get("plan_hash") == plan.get("plan_hash")
    if same_plan and prior_confirmation.get("status") == "executed":
        fail(
            "HOLDINGS_INVALID",
            "plan already confirmed executed; use holdings set/update to correct balances",
        )
    prior_fills = [
        dict(item) for item in (prior_confirmation.get("fills") or [])
        if isinstance(item, dict) and item.get("order_id")
    ] if same_plan else []
    prior_fee = float(prior_confirmation.get("fee") or 0.0) if same_plan else 0.0

    parsed = [_parse_fill_item(orders, raw) for raw in fills]
    prior_shares: dict[str, int] = {}
    for item in prior_fills:
        oid = str(item["order_id"])
        prior_shares[oid] = prior_shares.get(oid, 0) + int(item.get("shares") or 0)
    new_shares: dict[str, int] = {}
    for item in parsed:
        oid = item["order_id"]
        new_shares[oid] = new_shares.get(oid, 0) + int(item["shares"])
    order_by_id = {str(order["order_id"]): order for order in orders}
    for oid, added in new_shares.items():
        requested = prior_shares.get(oid, 0) + added
        planned = int(order_by_id[oid]["shares"])
        if requested > planned:
            fail(
                "HOLDINGS_INVALID",
                f"fills exceed planned shares for {oid}: {requested} > {planned}",
            )

    positions = dict(old.positions)
    dates = dict(old.dates)
    dates["CASH"] = day
    dates.setdefault("FULL", str(old.as_of.date()))
    products = {key: dict(value) for key, value in old.products.items()}
    pending = dict(old.pending)
    net_cash = 0.0
    gross_buy = 0.0
    gross_sell = 0.0
    fill_records: list[dict] = []
    for item in parsed:
        side = item["side"]
        symbol = item["symbol"]
        asset = item["asset"]
        shares = int(item["shares"])
        amount = float(item["amount"])
        if symbol in products:
            product = products[symbol]
            if str(product.get("kind")) != "exchange" or str(product.get("asset")) != asset:
                fail("HOLDINGS_INVALID", f"order {item['order_id']} does not match held product {symbol}")
            held = int(round(float(product["amount"])))
            if side == "SELL":
                if shares > held:
                    fail("HOLDINGS_INVALID", f"sell fill exceeds held shares for {symbol}")
                remaining = held - shares
                if remaining == 0:
                    del products[symbol]
                else:
                    product["amount"] = remaining
                    product["as_of"] = day
                    products[symbol] = product
            else:
                product["amount"] = held + shares
                product["as_of"] = day
                products[symbol] = product
        else:
            if asset != symbol:
                fail("HOLDINGS_INVALID", f"mapped product not held: {symbol} (asset {asset})")
            held = int(positions.get(symbol, 0))
            if side == "SELL":
                if shares > held:
                    fail("HOLDINGS_INVALID", f"sell fill exceeds held shares for {symbol}")
                remaining = held - shares
                if remaining == 0:
                    positions.pop(symbol, None)
                    dates.pop(symbol, None)
                else:
                    positions[symbol] = remaining
                    dates[symbol] = day
            else:
                positions[symbol] = held + shares
                dates[symbol] = day
        if side == "BUY":
            gross_buy += amount
            net_cash -= amount
        else:
            gross_sell += amount
            net_cash += amount
        fill_records.append({
            "order_id": item["order_id"],
            "sequence": item["sequence"],
            "side": side,
            "symbol": symbol,
            "asset": asset,
            "shares": shares,
            "price": item["price"],
            "amount": amount,
            "price_defaulted": bool(item["price_defaulted"]),
            "date": day,
        })

    fee_source = "manual"
    if fee is None:
        total_fee = round(
            sum(
                fee_for(float(item["amount"]), account.fees.bps, account.fees.minimum)
                for item in parsed
            ),
            2,
        )
        fee_source = "estimated"
    else:
        total_fee = float(fee)
        if not math.isfinite(total_fee) or total_fee < 0:
            fail("HOLDINGS_INVALID", "fill fee must be finite and non-negative")
        total_fee = round(total_fee, 2)
    net_cash -= total_fee
    cash_after = round(old.cash + net_cash, 2)

    filled_by_order: dict[str, int] = dict(prior_shares)
    for item in parsed:
        oid = item["order_id"]
        filled_by_order[oid] = filled_by_order.get(oid, 0) + int(item["shares"])
    order_status = []
    all_filled = True
    for order in orders:
        oid = str(order["order_id"])
        planned = int(order["shares"])
        filled = min(planned, int(filled_by_order.get(oid, 0)))
        remaining = max(0, planned - filled)
        if remaining:
            all_filled = False
        order_status.append({
            "order_id": oid,
            "sequence": int(order.get("sequence") or 0),
            "side": str(order["side"]),
            "symbol": str(order["symbol"]),
            "asset": str(order.get("asset") or order["symbol"]),
            "planned_shares": planned,
            "filled_shares": filled,
            "remaining_shares": remaining,
        })
    guidance_rows = (plan.get("guidance") or {}).get("rows") or []
    guidance_pending = any(
        row.get("order_sequence") is None and abs(float(row.get("adjustment") or 0)) >= 0.005
        for row in guidance_rows
    )
    status = "executed" if all_filled and not guidance_pending else "partial"
    warnings: list[str] = []
    if not all_filled:
        pending_orders = sum(1 for row in order_status if row["remaining_shares"] > 0)
        warnings.append(f"部分成交：仍有 {pending_orders} 笔订单未完全成交，计划状态记为 partial")
    if guidance_pending:
        warnings.append("计划含场外或金额指引，未随本命令入账；请另行更新持仓或用 holdings confirm")
    if fee is None:
        warnings.append(f"未提供 --fee，已按账户费率估算本笔费用 {total_fee:.2f} 元")
    if any(item["price_defaulted"] for item in parsed):
        warnings.append("未提供成交价的成交按计划参考价入账")
    cumulative_fee = round(prior_fee + total_fee, 2)
    confirmation = {
        "plan_hash": plan.get("plan_hash"),
        "status": status,
        "date": day,
        "fills": [*prior_fills, *fill_records],
        "fee": cumulative_fee,
    }
    result = make_holdings(
        day,
        cash_after,
        positions,
        dates=dates,
        products=products,
        pending=pending,
        confirmation=confirmation,
        notes=notes if notes is not None else old.notes,
        cash_confirmed=day,
        updated_at=datetime.now().astimezone().isoformat(timespec="microseconds"),
    )
    save_holdings(path, result, expected=holdings_hash(old))
    payload = holdings_to_dict(result)
    payload.update({
        "account": account.id,
        "holdings_hash": holdings_hash(result),
        "status": status,
        "plan_hash": plan.get("plan_hash"),
        "signal_date": plan.get("signal_date"),
        "effective_date": plan.get("effective_date"),
        "fills": fill_records,
        "orders": order_status,
        "cash_before": round(old.cash, 2),
        "gross_buy": round(gross_buy, 2),
        "gross_sell": round(gross_sell, 2),
        "fee": round(total_fee, 2),
        "fee_source": fee_source,
        "net_cash": round(net_cash, 2),
        "cash_after": cash_after,
        "guidance_pending": guidance_pending,
        "warnings": warnings,
    })
    return payload


def write_fills(root: Path, args) -> dict:
    return record_fills(
        root,
        args.account,
        fills=list(args.fill or []),
        date_value=args.date,
        fee=args.fee,
        plan_hash=args.plan_hash,
        if_hash=args.if_hash,
        notes=args.notes,
    )
