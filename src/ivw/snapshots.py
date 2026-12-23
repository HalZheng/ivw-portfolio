"""Full and partial snapshot input. Only the latest balances are authoritative."""

from datetime import date, datetime
from pathlib import Path

from .config import load_account
from .calendar import as_timestamp
from .errors import fail
from .holdings import (
    SYMBOL, held_assets, holdings_hash, holdings_path, load_holdings, make_holdings,
    parse_positions, positive, save_holdings, snapshot_date,
)
from .planner import latest_plan_dir, load_plan
from .service import load_market_source
from .valuation import last_price, load_quotes, quote_at


def _plan_has_adjustments(plan: dict) -> bool:
    if plan.get("mode") == "lots":
        return any(int(order.get("shares") or 0) > 0 for order in plan.get("orders") or [])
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
    day = snapshot_date(args.date or date.today())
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
        plan = load_plan(latest_plan_dir(path.parent))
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
