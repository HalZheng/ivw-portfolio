"""Direction-level RMB guidance shared by gap preview and report rendering."""

from __future__ import annotations

from .rebalance import rebalance


def amounts(
    view,
    targets,
    *,
    change=0.0,
    mode="both",
    lot=100,
    preferences=None,
    min_trade=0.0,
    max_order_pct=None,
    min_cash_ratio=None,
    execution_buffer=0.0,
    fee_bps=0.0,
    fee_minimum=0.0,
    review_caps=True,
    cap_warning="MAX_ORDER_REVIEW",
):
    """Preview the same pipeline used by plan without touching any snapshot."""
    if min_cash_ratio is None:
        min_cash_ratio = float(targets.get("CASH", 0.0))
    return rebalance(
        view,
        targets,
        lot=lot,
        min_trade=min_trade,
        max_order_pct=max_order_pct,
        min_cash_ratio=min_cash_ratio,
        execution_buffer=execution_buffer,
        fee_bps=fee_bps,
        fee_minimum=fee_minimum,
        preferences=preferences,
        change=change,
        direction=mode,
        review_caps=review_caps,
        cap_warning=cap_warning,
        include_buy_now=True,
    )


def render_amounts(guidance):
    lines = [
        "## 金额指引（元）", "",
        f"预览资金变化 {guidance['cash_change']:+,.2f}，调整后总资产 {guidance['equity_after_flow']:,.2f}，"
        f"目标现金 {guidance['target_cash']:,.2f}。",
        "正数补仓，负数减仓。可先买是建议增加金额的一部分，不要重复相加。金额已按账户费率预估费用。",
    ]
    if guidance.get("sell_threshold") is not None:
        unlocked = guidance.get("sell_unlocked") or {}
        lines.append(
            f"现金流感知模式：新增资金优先补欠配；仅权重高于目标 {guidance['sell_threshold']:.2%} 的资产卖出超出部分"
            + (f"（解锁：{', '.join(unlocked)}）" if unlocked else "（本次无资产解锁卖出）") + "。"
        )
    lines.extend([
        "", "| 资产 | 当前 | 目标 | 理论差额 | 建议调整 | 可先买 | 产品 | 参考份额 |",
        "|---|---:|---:|---:|---:|---:|---|---:|",
    ])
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
