"""Direction-level RMB guidance. A cash-flow preview never changes a snapshot."""

import math
from decimal import Decimal, ROUND_HALF_UP

from .errors import fail


def _cents(number):
    return int((Decimal(str(number)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _allocate(needs, budget, *, capped=True):
    """Scale same-direction gaps proportionally, distributing residual cents deterministically."""
    total = sum(needs.values())
    if not total or budget <= 0:
        return dict.fromkeys(needs, 0)
    if capped:
        budget = min(total, budget)
    amounts = {s: v * budget // total for s, v in needs.items()}
    order = sorted(needs, key=lambda s: (-(needs[s] * budget % total), s))
    for s in order[:budget - sum(amounts.values())]:
        amounts[s] += 1
    return amounts


def amounts(view, targets, *, change=0., mode="both", lot=100, preferences=None):
    if not math.isfinite(change):
        fail("HOLDINGS_INVALID", "invalid cash change")
    delta = _cents(change)
    if delta and mode != "both":
        fail("CONFIG_INVALID", "cash change already determines the direction")
    if delta:
        mode = "buy" if delta > 0 else "sell"
    current = {s: _cents(a) for s, a in view["values"].items()}
    current["CASH"] += delta
    equity = sum(current.values())
    if equity < 0:
        fail("HOLDINGS_INVALID", "withdrawal exceeds portfolio value")
    if (set(current) != set(targets) or any(not 0 <= w <= 1 for w in targets.values())
            or abs(sum(targets.values()) - 1) > .0001):
        fail("SIGNAL_INVALID", "asset and cash weights must sum to one")
    # Preserve the cash goal; absorb six-decimal signal rounding in the invested sleeve.
    reserve = _cents((equity / 100) * targets["CASH"])
    weights = {s: round(w * 1_000_000) for s, w in targets.items() if s != "CASH"}
    target = _allocate(weights, equity - reserve, capped=False)
    blocked = {item["asset"] for item in view["pending"].values()}
    gaps = {s: target[s] - a for s, a in current.items() if s != "CASH"}
    buys = {s: v for s, v in gaps.items() if v > 0 and s not in blocked}
    sells = {s: -v for s, v in gaps.items() if v < 0 and s not in blocked}
    available = _cents(view["available"]) + delta
    need = max(0, reserve - current["CASH"], -available)
    sale = _allocate(sells, 0 if mode == "buy" else need if mode == "sell" else sum(sells.values()))
    budget = max(0, available - reserve)
    buy = _allocate(buys, 0 if mode == "sell" else max(0, available + sum(sale.values()) - reserve))
    ready = _allocate(buy, budget)
    warnings = list(view["warnings"])
    rows = []
    for asset, gap in gaps.items():
        adjustment = buy.get(asset, 0) - sale.get(asset, 0)
        products = [p for p in view["products"] if p["asset"] == asset]
        product = products[0] if len(products) == 1 else None
        preferred = (preferences or {}).get(asset, {}).get("buy" if adjustment > 0 else "sell")
        if preferred and adjustment:
            product = next((p for p in products if p["product"] == preferred), None)
            if product is None or (adjustment < 0 and _cents(product["value"]) < -adjustment):
                product = None
                warnings.append(f"{asset} 首选产品 {preferred} 未持有或不足，请自行分配金额")
        reference = None
        if product and product["kind"] == "exchange":
            reference = int(abs(adjustment) / 100 / product["price"] / lot) * lot
        elif product and product["kind"] == "otc" and adjustment < 0:
            reference = min(product["shares"], round(abs(adjustment) / 100 / product["price"], 2))
        rows.append(dict(asset=asset, current=current[asset]/100, target_weight=targets[asset],
                         target=target[asset]/100, gap=gap/100, adjustment=adjustment/100,
                         buy_now=ready.get(asset, 0)/100, pending=asset in blocked,
                         product=product["product"] if product else None,
                         channel=product["kind"] if product else None, reference_shares=reference))
    if sum(buy.values()) > sum(ready.values()):
        warnings.append("买入金额含预计卖出款；等实际资金可用再补，勿重复买入")
    if any(r["reference_shares"] == 0 and r["adjustment"] for r in rows):
        warnings.append("部分调整不足一手或最小份额，请按实际成交后余额重新查询")
    if need > sum(sale.values()):
        warnings.append("当前方向或在途限制下，无法补足取款和目标现金")
    return dict(mode=mode, cash_change=delta/100, equity_after_flow=equity/100,
                target_cash=reserve/100, available_before_flow=view["available"],
                cash_after_settlement=(current["CASH"] + sum(sale.values()) - sum(buy.values()))/100,
                cash_shortfall=max(0, need - sum(sale.values()))/100, rows=rows, warnings=warnings)


def render_amounts(guidance):
    lines = [
        "## 金额指引（元）", "",
        f"预览资金变化 {guidance['cash_change']:+,.2f}，调整后总资产 {guidance['equity_after_flow']:,.2f}，"
        f"目标现金 {guidance['target_cash']:,.2f}。",
        "正数补仓，负数减仓。可先买是建议增加金额的一部分，不要重复相加。金额未扣费用。",
        "", "| 资产 | 当前 | 目标 | 理论差额 | 建议调整 | 可先买 | 产品 | 参考份额 |",
        "|---|---:|---:|---:|---:|---:|---|---:|",
    ]
    for row in guidance["rows"]:
        ref = row["reference_shares"]
        available = "—" if row["buy_now"] is None else f"{row['buy_now']:,.2f}"
        lines.append(f"| {row['asset']} | {row['current']:,.2f} | {row['target']:,.2f} | "
                     f"{row['gap']:+,.2f} | {row['adjustment']:+,.2f} | {available} | "
                     f"{row['product'] or '自选'} | {ref if ref is not None else '—'} |")
    lines.append(f"\n全部结算后预计现金 {guidance['cash_after_settlement']:,.2f}，"
                 f"现金缺口 {guidance['cash_shortfall']:,.2f}。")
    lines.extend(["", *[f"> {w}" for w in guidance["warnings"]]])
    return "\n".join(lines)
