"""Unified live rebalance pipeline shared by plan and gap preview.

Asset gaps are mapped to concrete products (preferences or the sole holding),
rounded per venue (whole lots on-exchange, amounts/shares for OTC proxies), and
checked against fees, minimum trade sizes and the cash floor in one pass.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .errors import fail
from .execution import fee_for, floor_lot, floor_shares


def _money(value: float) -> float:
    amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    number = float(amount)
    return 0.0 if number == 0 else number


def _cents(value: float) -> int:
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _allocate_cents(needs: dict[str, int], budget: int) -> dict[str, int]:
    total = sum(needs.values())
    if not total or budget <= 0:
        return dict.fromkeys(needs, 0)
    budget = min(total, budget)
    amounts = {symbol: value * budget // total for symbol, value in needs.items()}
    order = sorted(needs, key=lambda symbol: (-(needs[symbol] * budget % total), symbol))
    for symbol in order[:budget - sum(amounts.values())]:
        amounts[symbol] += 1
    return amounts


def _shortfall(symbol: str, side: str, desired: int, planned: int, reason: str) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "side": side,
        "desired_shares": int(desired),
        "planned_shares": int(planned),
        "reason": reason,
    }


@dataclass
class _Leg:
    product: str
    asset: str
    kind: str
    shares: float | None
    price: float | None
    value: float
    source: str
    orderable: bool


def _build_legs(
    view: dict[str, Any], asset_order: list[str], current: dict[str, float]
) -> dict[str, list[_Leg]]:
    legs: dict[str, list[_Leg]] = {asset: [] for asset in asset_order}
    for item in view.get("products") or []:
        asset = str(item["asset"])
        if asset not in legs:
            continue
        product = str(item["product"])
        kind = str(item["kind"])
        shares = item.get("shares")
        price = item.get("price")
        if kind == "exchange" and shares is not None and price is not None:
            count = int(round(float(shares)))
            px = float(price)
            legs[asset].append(_Leg(
                product, asset, "exchange", count, px, count * px,
                "direct" if product == asset else "product", True,
            ))
        elif kind == "otc" and shares is not None and price is not None:
            count = float(shares)
            px = float(price)
            legs[asset].append(_Leg(product, asset, "otc", count, px, count * px, "product", False))
        elif kind == "value":
            legs[asset].append(_Leg(
                product, asset, "value", None, None, float(item["value"]), "product", False
            ))
    for asset in asset_order:
        if not legs[asset] and float(current.get(asset, 0.0)) > 0:
            legs[asset].append(_Leg(
                asset, asset, "amount", None, None, float(current[asset]), "direct", False
            ))
    return legs


def _dedupe(items: list[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item not in result:
            result.append(item)
    return result


def rebalance(
    view: dict[str, Any],
    targets: dict[str, float],
    *,
    lot: int = 100,
    min_trade: float = 0.0,
    max_order_pct: float | None = None,
    min_cash_ratio: float = 0.0,
    execution_buffer: float = 0.0,
    fee_bps: float = 0.0,
    fee_minimum: float = 0.0,
    preferences: dict[str, dict[str, str]] | None = None,
    change: float = 0.0,
    direction: str = "both",
    review_caps: bool = True,
    cap_warning: str = "MAX_ORDER_REVIEW",
    include_buy_now: bool = False,
    strict_floor: bool = False,
    sell_threshold: float | None = None,
) -> dict[str, Any]:
    """Turn asset targets into exchange orders and amount guidance in one pass.

    ``sell_threshold`` applies to cash-inflow guidance (``change > 0`` or
    ``direction == "buy"``): new money fills underweight assets first, and an
    overweight asset is sold only for the part above ``target + sell_threshold``.
    ``None`` keeps the existing no-sell behaviour.
    """
    if not math.isfinite(change):
        fail("HOLDINGS_INVALID", "invalid cash change")
    if direction not in {"both", "buy", "sell"}:
        fail("CONFIG_INVALID", f"invalid rebalance direction: {direction}")
    if change and direction != "both":
        fail("CONFIG_INVALID", "cash change already determines the direction")
    if sell_threshold is not None:
        if not math.isfinite(sell_threshold) or not 0 <= sell_threshold < 1:
            fail("CONFIG_INVALID", "sell_threshold must be in [0, 1)")
        if change < 0 or direction == "sell":
            fail("CONFIG_INVALID", "sell_threshold only applies to cash inflows")
    if change > 0:
        direction = "buy"
    elif change < 0:
        direction = "sell"

    current = {str(key): float(value) for key, value in (view.get("values") or {}).items()}
    target_weights = {str(key): float(value) for key, value in targets.items()}
    # Cash is the execution-layer adjustment pool: a strategy target may list
    # only the investable assets, in which case normal-state cash target is 0.
    target_weights.setdefault("CASH", 0.0)
    if (set(current) != set(target_weights)
            or any(not 0 <= weight <= 1 for weight in target_weights.values())
            or abs(sum(target_weights.values()) - 1) > 0.0001):
        fail("SIGNAL_INVALID", "asset and cash weights must sum to one")

    equity = sum(current.values()) + change
    if equity < 0:
        fail("HOLDINGS_INVALID", "withdrawal exceeds portfolio value")
    available = float(view.get("available", current.get("CASH", 0.0)))
    receivable = float(view.get("receivable", 0.0))
    asset_order = [asset for asset in current if asset != "CASH"]
    blocked = {str(item["asset"]) for item in (view.get("pending") or {}).values()}
    legs_by_asset = _build_legs(view, asset_order, current)
    prices_map = {str(key): float(value) for key, value in (view.get("prices") or {}).items()}
    prefs = preferences or {}

    target_values = {asset: target_weights[asset] * equity for asset in asset_order}
    gaps = {asset: target_values[asset] - current[asset] for asset in asset_order}
    reserve_cents = _cents(max(0.0, target_weights["CASH"] * equity))
    current_cash_after = _cents(current.get("CASH", available + receivable) + change)
    available_after_cents = _cents(available + change)
    need_cents = max(0, reserve_cents - current_cash_after, -available_after_cents)
    need = need_cents / 100

    sell_plan: dict[str, float] = {}
    sell_unlocked: dict[str, float] = {}
    sell_target_weights = target_weights
    if direction in ("both", "sell"):
        excess = {
            asset: max(0.0, -gaps[asset])
            for asset in asset_order
            if asset not in blocked and gaps[asset] < -0.004
        }
        if direction == "sell":
            excess_cents = {
                asset: _cents(value) for asset, value in excess.items() if _cents(value) > 0
            }
            allocated = _allocate_cents(excess_cents, need_cents)
            sell_plan = {asset: value / 100 for asset, value in allocated.items() if value > 0}
        else:
            sell_plan = {asset: value for asset, value in excess.items() if value > 0.004}
    elif sell_threshold is not None and direction == "buy" and equity > 0:
        excess = {
            asset: max(0.0, (current[asset] / equity - target_weights[asset] - sell_threshold) * equity)
            for asset in asset_order
            if asset not in blocked
        }
        sell_plan = {asset: value for asset, value in excess.items() if value > 0.004}
        sell_unlocked = {asset: _money(value) for asset, value in sell_plan.items()}
        sell_target_weights = {
            asset: min(1.0, weight + sell_threshold) for asset, weight in target_weights.items()
        }

    buy_plan: dict[str, float] = {}
    if direction in ("both", "buy"):
        buy_plan = {
            asset: gaps[asset]
            for asset in asset_order
            if asset not in blocked and gaps[asset] > 0.004
        }

    balance = available + change
    floor_value = min_cash_ratio * equity
    buffer_value = execution_buffer * equity
    orders: list[dict[str, Any]] = []
    shortfalls: list[dict[str, Any]] = []
    warnings: list[str] = list(view.get("warnings") or [])
    actions: dict[str, list[dict[str, Any]]] = {asset: [] for asset in asset_order}
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    def record_action(asset: str, **values: Any) -> dict[str, Any]:
        action = {
            "product": None,
            "channel": None,
            "adjustment": 0.0,
            "fee": 0.0,
            "shares": None,
            "order_sequence": None,
            "needs_review": False,
        }
        action.update(values)
        actions[asset].append(action)
        return action

    def sell_exchange_single(asset: str, leg: _Leg) -> float:
        nonlocal balance
        held = int(leg.shares or 0)
        price = float(leg.price or 0.0)
        if held <= 0 or price <= 0:
            return 0.0
        target_shares = floor_lot(sell_target_weights[asset] * equity, price, lot)
        desired = held - target_shares
        if desired <= 0:
            return 0.0
        shares = held if target_shares == 0 and held % lot else floor_shares(desired, lot)
        if shares == 0:
            shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "LOT_ROUNDING"))
            record_action(asset, product=leg.product, channel="exchange", shares=0,
                          shortfall="LOT_ROUNDING")
            return 0.0
        amount = shares * price
        if amount < min_trade * equity:
            shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "MIN_TRADE"))
            record_action(asset, product=leg.product, channel="exchange", shares=0,
                          shortfall="MIN_TRADE")
            return 0.0
        needs_review = False
        if max_order_pct and amount > max_order_pct * equity:
            shares = floor_lot(max_order_pct * equity, price, lot)
            if shares == 0:
                shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "ORDER_CAP"))
                record_action(asset, product=leg.product, channel="exchange", shares=0,
                              shortfall="ORDER_CAP")
                return 0.0
            amount = shares * price
            if amount < min_trade * equity:
                shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "MIN_TRADE"))
                record_action(asset, product=leg.product, channel="exchange", shares=0,
                              shortfall="MIN_TRADE")
                return 0.0
            needs_review = review_caps
            warnings.append(f"{cap_warning} sell {leg.product}")
            shortfalls.append(_shortfall(leg.product, "SELL", desired, shares, "ORDER_CAP"))
        fee = fee_for(amount, fee_bps, fee_minimum)
        balance += amount - fee
        seq = next_sequence()
        orders.append({
            "sequence": seq, "side": "SELL", "symbol": leg.product, "asset": asset,
            "shares": shares, "reference_price": price, "price": price,
            "amount": amount, "fee": fee, "target_weight": target_weights[asset],
            "needs_review": needs_review,
        })
        record_action(asset, product=leg.product, channel="exchange", adjustment=-amount,
                      fee=fee, shares=shares, order_sequence=seq, needs_review=needs_review)
        return amount

    def sell_exchange_allocated(asset: str, leg: _Leg, allocation: float) -> float:
        nonlocal balance
        held = int(leg.shares or 0)
        price = float(leg.price or 0.0)
        if held <= 0 or price <= 0 or allocation <= 0.004:
            return 0.0
        full_exit = allocation >= leg.value - 0.005
        shares = held if full_exit else min(held, floor_shares(allocation / price, lot))
        desired = held if full_exit else int(round(allocation / price))
        if shares == 0:
            shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "LOT_ROUNDING"))
            record_action(asset, product=leg.product, channel="exchange", shares=0,
                          shortfall="LOT_ROUNDING")
            return 0.0
        amount = shares * price
        if amount < min_trade * equity:
            shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "MIN_TRADE"))
            record_action(asset, product=leg.product, channel="exchange", shares=0,
                          shortfall="MIN_TRADE")
            return 0.0
        needs_review = False
        if max_order_pct and amount > max_order_pct * equity:
            shares = floor_lot(max_order_pct * equity, price, lot)
            if shares == 0:
                shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "ORDER_CAP"))
                record_action(asset, product=leg.product, channel="exchange", shares=0,
                              shortfall="ORDER_CAP")
                return 0.0
            amount = shares * price
            if amount < min_trade * equity:
                shortfalls.append(_shortfall(leg.product, "SELL", desired, 0, "MIN_TRADE"))
                record_action(asset, product=leg.product, channel="exchange", shares=0,
                              shortfall="MIN_TRADE")
                return 0.0
            needs_review = review_caps
            warnings.append(f"{cap_warning} sell {leg.product}")
            shortfalls.append(_shortfall(leg.product, "SELL", desired, shares, "ORDER_CAP"))
        fee = fee_for(amount, fee_bps, fee_minimum)
        balance += amount - fee
        seq = next_sequence()
        orders.append({
            "sequence": seq, "side": "SELL", "symbol": leg.product, "asset": asset,
            "shares": shares, "reference_price": price, "price": price,
            "amount": amount, "fee": fee, "target_weight": target_weights[asset],
            "needs_review": needs_review,
        })
        record_action(asset, product=leg.product, channel="exchange", adjustment=-amount,
                      fee=fee, shares=shares, order_sequence=seq, needs_review=needs_review)
        return amount

    def sell_amount_action(
        asset: str, *, product: str | None, channel: str | None,
        target_amount: float, leg: _Leg | None = None,
    ) -> float:
        nonlocal balance
        if target_amount <= 0.004:
            return 0.0
        shares: float | None = None
        amount = target_amount
        if channel == "otc" and leg is not None and leg.price and leg.price > 0:
            held = float(leg.shares or 0.0)
            price = float(leg.price)
            if target_amount >= leg.value - 0.005:
                shares = held
            else:
                shares = min(held, round(target_amount / price, 2))
            amount = shares * price if shares else 0.0
        elif channel == "value" and leg is not None:
            amount = min(target_amount, leg.value)
        amount = _money(amount)
        if amount < 0.005:
            record_action(asset, product=product, channel=channel, shares=shares,
                          shortfall="LOT_ROUNDING")
            return 0.0
        if amount < min_trade * equity:
            record_action(asset, product=product, channel=channel,
                          shares=0 if shares is not None else None, shortfall="MIN_TRADE")
            return 0.0
        needs_review = False
        if max_order_pct and amount > max_order_pct * equity:
            amount = _money(max_order_pct * equity)
            if channel == "otc" and leg is not None and leg.price and leg.price > 0:
                held = float(leg.shares or 0.0)
                shares = min(held, round(amount / float(leg.price), 2))
                amount = _money(shares * float(leg.price))
            needs_review = review_caps
            warnings.append(f"{cap_warning} sell {product or asset}")
            if amount < min_trade * equity:
                record_action(asset, product=product, channel=channel,
                              shares=0 if shares is not None else None, shortfall="MIN_TRADE")
                return 0.0
        fee = fee_for(amount, fee_bps, fee_minimum)
        balance += amount - fee
        record_action(asset, product=product, channel=channel, adjustment=-amount, fee=fee,
                      shares=shares, needs_review=needs_review)
        return amount

    for asset in asset_order:
        target_sell = sell_plan.get(asset, 0.0)
        if asset in blocked or target_sell <= 0.004:
            continue
        legs = legs_by_asset.get(asset, [])
        if not legs:
            legs = [_Leg(asset, asset, "amount", None, None, current[asset], "default", False)]
        preferred = str(prefs.get(asset, {}).get("sell") or "")
        if len(legs) == 1:
            leg = legs[0]
            if preferred and preferred != leg.product:
                warnings.append(f"{asset} 首选产品 {preferred} 未持有或不足，改用 {leg.product}")
            if leg.orderable and leg.kind == "exchange":
                sell_exchange_single(asset, leg)
            else:
                sell_amount_action(asset, product=leg.product, channel=leg.kind,
                                   target_amount=min(target_sell, leg.value), leg=leg)
            continue
        if not preferred:
            sell_amount_action(asset, product=None, channel=None, target_amount=target_sell)
            continue
        pref_leg = next((leg for leg in legs if leg.product == preferred), None)
        ordered = sorted(legs, key=lambda item: (-item.value, item.product))
        if pref_leg is None:
            fallback = ordered[0]
            warnings.append(f"{asset} 首选产品 {preferred} 未持有或不足，改用 {fallback.product}")
            priority = [fallback, *[leg for leg in ordered if leg is not fallback]]
        else:
            if pref_leg.value + 0.005 < target_sell:
                warnings.append(
                    f"{asset} 首选产品 {preferred} 持仓不足，按持仓金额从大到小从其他产品补足"
                )
                priority = [pref_leg, *[leg for leg in ordered if leg is not pref_leg]]
            else:
                priority = [pref_leg]
        remaining = target_sell
        for leg in priority:
            if remaining <= 0.004:
                break
            allocation = min(remaining, leg.value)
            if allocation <= 0.004:
                continue
            if leg.orderable and leg.kind == "exchange":
                sold = sell_exchange_allocated(asset, leg, allocation)
            else:
                sold = sell_amount_action(
                    asset, product=leg.product, channel=leg.kind,
                    target_amount=allocation, leg=leg,
                )
            remaining -= sold

    def default_leg(asset: str) -> _Leg:
        price = prices_map.get(asset)
        if price and price > 0:
            return _Leg(asset, asset, "exchange", 0, price, 0.0, "default", True)
        return _Leg(asset, asset, "amount", None, None, 0.0, "default", False)

    buy_choices: list[dict[str, Any]] = []
    for asset in sorted(buy_plan, key=lambda item: (-target_weights[item], item)):
        gap_amount = buy_plan[asset]
        legs = legs_by_asset.get(asset, [])
        preferred = str(prefs.get(asset, {}).get("buy") or "")
        choice: dict[str, Any] = {
            "asset": asset, "gap": gap_amount, "leg": None, "aggregate": False,
            "single_exchange": False,
        }
        if not legs:
            leg = default_leg(asset)
            if preferred and preferred != leg.product:
                warnings.append(f"{asset} 首选产品 {preferred} 未持有或不足，改用 {leg.product}")
            choice["leg"] = leg
            choice["single_exchange"] = leg.orderable and leg.kind == "exchange"
        elif preferred:
            pref_leg = next((leg for leg in legs if leg.product == preferred), None)
            if pref_leg is None:
                fallback = sorted(legs, key=lambda item: (-item.value, item.product))[0]
                warnings.append(f"{asset} 首选产品 {preferred} 未持有或不足，改用 {fallback.product}")
                pref_leg = fallback
            choice["leg"] = pref_leg
            choice["single_exchange"] = (
                len(legs) == 1 and pref_leg.orderable and pref_leg.kind == "exchange"
            )
        elif len(legs) == 1:
            leg = legs[0]
            choice["leg"] = leg
            choice["single_exchange"] = leg.orderable and leg.kind == "exchange"
        else:
            choice["aggregate"] = True
        buy_choices.append(choice)

    def process_buy(choice: dict[str, Any], budget: float, record: bool) -> tuple[float, float]:
        nonlocal balance
        asset = choice["asset"]
        leg = choice["leg"]
        gap_amount = float(choice["gap"])
        if choice["aggregate"]:
            product: str | None = None
            channel: str | None = None
            kind = "amount"
        elif leg is not None:
            product = leg.product
            channel = leg.kind if leg.kind in {"exchange", "otc", "value"} else None
            kind = "exchange" if (leg.orderable and leg.kind == "exchange") else "amount"
        else:
            return budget, 0.0

        if kind == "exchange":
            price = float(leg.price or 0.0)
            held = int(leg.shares or 0)
            if choice["single_exchange"]:
                target_shares = floor_lot(target_weights[asset] * equity, price, lot)
                desired = target_shares - held
            else:
                target_value = leg.value + gap_amount
                target_shares = floor_lot(max(target_value, 0.0), price, lot)
                desired = target_shares - held
            if desired <= 0:
                return budget, 0.0
            if desired * price < min_trade * equity:
                if record:
                    shortfalls.append(_shortfall(product, "BUY", desired, 0, "MIN_TRADE"))
                    choice["action"] = record_action(
                        asset, product=product, channel="exchange", shares=0, shortfall="MIN_TRADE"
                    )
                return budget, 0.0
            affordable = floor_lot(max(budget, 0.0), price, lot)
            shares = min(desired, affordable)
            budget_limited = affordable < desired
            needs_review = False
            cap_limited = False
            cap = floor_lot(max_order_pct * equity, price, lot) if max_order_pct else None
            if cap is not None and shares * price > max_order_pct * equity:
                shares = min(shares, cap)
                cap_limited = True
                needs_review = review_caps
                if record:
                    warnings.append(f"{cap_warning} buy {product}")
            while shares > 0:
                amount = shares * price
                fee = fee_for(amount, fee_bps, fee_minimum)
                if amount + fee <= budget + 1e-9:
                    break
                shares -= lot
            below_min = shares > 0 and shares * price < min_trade * equity
            if below_min:
                shares = 0
            if shares == 0 and below_min:
                if record:
                    shortfalls.append(_shortfall(product, "BUY", desired, 0, "MIN_TRADE"))
                    choice["action"] = record_action(
                        asset, product=product, channel="exchange", shares=0, shortfall="MIN_TRADE"
                    )
                return budget, 0.0
            reason = ""
            if shares < desired:
                cap_binds = cap_limited and (not budget_limited or cap <= affordable)
                reason = "ORDER_CAP" if cap_binds else "CASH_FLOOR"
                if record:
                    shortfalls.append(_shortfall(product, "BUY", desired, shares, reason))
            if shares == 0:
                if record:
                    choice["action"] = record_action(
                        asset, product=product, channel="exchange", shares=0,
                        shortfall=reason or "CASH_FLOOR",
                    )
                return budget, 0.0
            amount = shares * price
            fee = fee_for(amount, fee_bps, fee_minimum)
            new_budget = budget - amount - fee
            if record:
                balance -= amount + fee
                seq = next_sequence()
                orders.append({
                    "sequence": seq, "side": "BUY", "symbol": product, "asset": asset,
                    "shares": shares, "reference_price": price, "price": price,
                    "amount": amount, "fee": fee, "target_weight": target_weights[asset],
                    "needs_review": needs_review,
                })
                choice["action"] = record_action(
                    asset, product=product, channel="exchange", adjustment=amount, fee=fee,
                    shares=shares, order_sequence=seq, needs_review=needs_review,
                )
            return new_budget, amount

        desired_amount = _money(gap_amount)
        if desired_amount <= 0:
            return budget, 0.0
        if desired_amount < min_trade * equity:
            if record:
                choice["action"] = record_action(
                    asset, product=product, channel=channel, shares=None, shortfall="MIN_TRADE"
                )
            return budget, 0.0
        amount = _money(min(desired_amount, max(budget, 0.0)))
        cap_limited = False
        if max_order_pct and amount > max_order_pct * equity:
            amount = _money(max_order_pct * equity)
            cap_limited = True
            if record:
                warnings.append(f"{cap_warning} buy {product or asset}")
        for _ in range(12):
            if amount <= 0:
                break
            fee = fee_for(amount, fee_bps, fee_minimum)
            if amount + fee <= budget + 1e-9:
                break
            amount = _money(budget - fee)
        below_min = 0 < amount < min_trade * equity
        if below_min:
            amount = 0.0
        if amount <= 0:
            if record:
                if cap_limited and max_order_pct:
                    reason = "ORDER_CAP"
                elif below_min:
                    reason = "MIN_TRADE"
                else:
                    reason = "CASH_FLOOR"
                choice["action"] = record_action(
                    asset, product=product, channel=channel, shares=None, shortfall=reason
                )
            return budget, 0.0
        fee = fee_for(amount, fee_bps, fee_minimum)
        new_budget = budget - amount - fee
        if record:
            balance -= amount + fee
            choice["action"] = record_action(
                asset, product=product, channel=channel, adjustment=amount, fee=fee,
                shares=None, needs_review=cap_limited and review_caps,
            )
        return new_budget, amount

    if buy_choices:
        buy_budget = balance - floor_value - buffer_value
        for choice in buy_choices:
            buy_budget, _amount = process_buy(choice, buy_budget, True)
            if "action" not in choice:
                leg = choice["leg"]
                if choice["aggregate"] or leg is None:
                    product: str | None = None
                    channel: str | None = None
                else:
                    product = leg.product
                    channel = leg.kind if leg.kind in {"exchange", "otc", "value"} else None
                choice["action"] = record_action(
                    choice["asset"], product=product, channel=channel,
                    shares=0 if channel == "exchange" else None,
                )
        if include_buy_now:
            dry_budget = max(0.0, (available + change) - floor_value - buffer_value)
            for choice in buy_choices:
                dry_budget, now_amount = process_buy(choice, dry_budget, False)
                action = choice.get("action")
                if action is not None:
                    action["buy_now"] = now_amount

    if strict_floor and balance < min_cash_ratio * equity - 1e-6:
        fail("CASH_FLOOR_BREACH", f"planned cash {balance:.2f} below floor")

    sold_gross = sum(
        -float(action["adjustment"])
        for asset in asset_order for action in actions[asset]
        if float(action.get("adjustment", 0.0)) < 0
    )
    cash_shortfall = max(0.0, _money(need - sold_gross))
    if need > sold_gross + 0.005:
        warnings.append("当前方向或在途限制下，无法补足取款和目标现金")
    if any(action.get("shortfall") in {"LOT_ROUNDING", "MIN_TRADE"}
           for asset in asset_order for action in actions[asset]):
        warnings.append("部分调整不足一手或最小份额，请按实际成交后余额重新查询")
    if include_buy_now:
        bought_gross = sum(
            float(action.get("adjustment", 0.0))
            for asset in asset_order for action in actions[asset]
            if float(action.get("adjustment", 0.0)) > 0
        )
        bought_now = sum(
            float(action.get("buy_now", 0.0) or 0.0)
            for asset in asset_order for action in actions[asset]
        )
        if bought_gross > bought_now + 0.005:
            warnings.append("买入金额含预计卖出款；等实际资金可用再补，勿重复买入")

    rows: list[dict[str, Any]] = []
    for asset in asset_order:
        asset_actions = actions[asset]
        if not asset_actions:
            legs = legs_by_asset.get(asset, [])
            sole = legs[0] if len(legs) == 1 else None
            asset_actions = [{
                "product": sole.product if sole else None,
                "channel": sole.kind if sole and sole.kind in {"exchange", "otc", "value"} else None,
                "adjustment": 0.0, "fee": 0.0, "shares": None,
                "order_sequence": None, "needs_review": False,
            }]
        for action in asset_actions:
            row: dict[str, Any] = {
                "asset": asset,
                "current": _money(current[asset]),
                "target_weight": target_weights[asset],
                "target": _money(target_values[asset]),
                "gap": _money(target_values[asset] - current[asset]),
                "adjustment": _money(float(action.get("adjustment", 0.0))),
                "buy_now": (
                    _money(float(action.get("buy_now", 0.0) or 0.0)) if include_buy_now else None
                ),
                "pending": asset in blocked,
                "product": action.get("product"),
                "channel": action.get("channel"),
                "reference_shares": action.get("shares"),
                "fee": _money(float(action.get("fee", 0.0))),
                "order_sequence": action.get("order_sequence"),
                "needs_review": bool(action.get("needs_review", False)),
            }
            if action.get("shortfall"):
                row["shortfall"] = action["shortfall"]
            rows.append(row)

    return {
        "mode": direction,
        "sell_threshold": sell_threshold,
        "sell_unlocked": sell_unlocked,
        "cash_change": _money(change),
        "equity_after_flow": _money(equity),
        "target_cash": _money(max(0.0, target_weights["CASH"] * equity)),
        "available_before_flow": available,
        "cash_after_settlement": _money(balance + receivable),
        "cash_shortfall": _money(cash_shortfall),
        "rows": rows,
        "orders": orders,
        "shortfalls": shortfalls,
        "warnings": _dedupe(warnings),
    }
