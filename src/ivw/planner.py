"""Personal execution layer: turn one signal plus one holdings snapshot into orders.

The strategy layer decides *what* to hold; this module decides *how* one
account gets there, and reports where it could not reach the target.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp
from .config import AccountConfig
from .errors import InvVolError, fail
from .fsutil import atomic_write_text
from .gap import render_amounts
from .holdings import Holdings
from .rebalance import rebalance
from .signal import Signal
from .valuation import value_portfolio

LIMIT_PCT = 0.01
SCHEMA_VERSION = "4.0"


def _order_id(signal_date: pd.Timestamp, sequence: int) -> str:
    return f"O-{signal_date.strftime('%Y%m%d')}-{sequence:03d}"


def build_plan(
    account: AccountConfig,
    holdings: Holdings,
    signal: Signal,
    *,
    holdings_hash: str,
    view: dict | None = None,
) -> dict[str, Any]:
    universe = list(account.universe)
    if view is None:
        prices = pd.Series({symbol: float(signal.prices[symbol]) for symbol in universe})
        view = value_portfolio(holdings, universe, pd.DataFrame([prices], index=[signal.signal_date]),
                               signal.signal_date)
    outside = list(view.get("outside") or sorted(set(view["values"]) - set(universe) - {"CASH"}))
    targets = {**signal.targets, **{symbol: 0.0 for symbol in outside}}
    targets.setdefault("CASH", 0.0)
    prices = pd.Series({
        **{symbol: float(signal.prices[symbol]) for symbol in universe},
        **{symbol: float(view["prices"][symbol]) for symbol in outside},
    })
    engine = rebalance(
        view,
        targets,
        lot=account.execution.lot,
        min_trade=account.execution.min_trade,
        max_order_pct=account.execution.max_order_pct,
        min_cash_ratio=account.strategy.min_cash_ratio,
        execution_buffer=account.strategy.execution_buffer,
        fee_bps=account.fees.bps,
        fee_minimum=account.fees.minimum,
        preferences=account.preferences,
        change=0.0,
        direction="both",
        review_caps=True,
        cap_warning="MAX_ORDER_REVIEW",
        include_buy_now=False,
        strict_floor=True,
    )
    orders: list[dict[str, Any]] = []
    order_ids: dict[int, str] = {}
    for order in engine["orders"]:
        reference = float(order["reference_price"])
        side = str(order["side"])
        sequence = int(order["sequence"])
        order_id = _order_id(signal.signal_date, sequence)
        orders.append({
            "order_id": order_id,
            "sequence": sequence,
            "side": side,
            "symbol": str(order["symbol"]),
            "asset": str(order["asset"]),
            "shares": int(order["shares"]),
            "lot": account.execution.lot,
            "price_ref": round(reference, 3),
            "limit_price": round(reference * (1 - LIMIT_PCT if side == "SELL" else 1 + LIMIT_PCT), 3),
            "amount": round(float(order["amount"]), 2),
            "fee": float(order["fee"]),
            "status": "NEEDS_REVIEW" if order["needs_review"] else "PLANNED",
            "reason": "target_rebalance",
        })
        order_ids[sequence] = order_id

    guidance: dict[str, Any] = {
        "mode": engine["mode"],
        "cash_change": engine["cash_change"],
        "equity_after_flow": engine["equity_after_flow"],
        "target_cash": engine["target_cash"],
        "available_before_flow": engine["available_before_flow"],
        "cash_after_settlement": engine["cash_after_settlement"],
        "cash_shortfall": engine["cash_shortfall"],
        "rows": [],
        "warnings": list(engine["warnings"]),
    }
    for row in engine["rows"]:
        item = dict(row)
        sequence = item.get("order_sequence")
        if sequence is not None:
            item["order_id"] = order_ids.get(int(sequence))
        guidance["rows"].append(item)

    post: dict[str, float] = {}
    for asset in view["values"]:
        if asset == "CASH":
            continue
        adjustment = sum(
            float(row["adjustment"]) for row in guidance["rows"] if row["asset"] == asset
        )
        post[asset] = float(view["values"][asset]) + adjustment
    post["CASH"] = float(engine["cash_after_settlement"])
    post_equity = sum(post.values())
    achieved = {symbol: value / post_equity for symbol, value in post.items()}
    residual = {
        symbol: achieved.get(symbol, 0.0) - float(targets.get(symbol, 0.0))
        for symbol in sorted(set(achieved) | set(targets))
    }
    max_abs_drift = max(abs(value) for value in residual.values())

    warnings = list(engine["warnings"])
    for warning in signal.warnings:
        if warning not in warnings:
            warnings.append(warning)
    mixed = bool(holdings.products or holdings.pending or view["receivable"])
    plan = {
        "schema_version": SCHEMA_VERSION,
        "mode": "mixed" if mixed else "lots",
        "guidance": guidance,
        "valuation": view,
        "account_id": account.id,
        "source": signal.source,
        "preset": signal.preset,
        "universe": universe,
        "outside": outside,
        "strategy_hash": signal.strategy_hash,
        "signal_hash": signal.signal_hash,
        "signal_date": signal.signal_date.strftime("%Y-%m-%d"),
        "effective_date": signal.effective_date.strftime("%Y-%m-%d"),
        "config_hash": account.config_hash,
        "execution_hash": account.execution_hash,
        "data_hash": signal.data_hash,
        "holdings_hash": holdings_hash,
        "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
        "holdings": view["positions"],
        "targets": {symbol: round(value, 6) for symbol, value in targets.items()},
        "prices": {symbol: round(float(prices[symbol]), 3) for symbol in [*universe, *outside]},
        "achieved_weights": {symbol: round(value, 6) for symbol, value in achieved.items()},
        "residual_drift": {symbol: round(value, 6) for symbol, value in residual.items()},
        "max_abs_drift": round(max_abs_drift, 6),
        "equity": round(float(view["equity"]), 2),
        "cash_before": round(float(holdings.cash), 2),
        "cash_after": round(float(engine["cash_after_settlement"]), 2),
        "min_cash_ratio": account.strategy.min_cash_ratio,
        "orders": orders,
        "shortfalls": [dict(item) for item in engine["shortfalls"]],
        "warnings": warnings,
    }
    raw = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    plan["plan_hash"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return plan


def _plan_header_lines(plan: dict[str, Any], account: AccountConfig) -> list[str]:
    return [
        f"# {plan['signal_date']} 调仓 · {account.label}（{account.id}）",
        "",
        f"- 信号日：**{plan['signal_date']} 收盘**",
        f"- 执行日：**{plan['effective_date']}**",
        f"- 当前权益：{plan['equity']:,.2f} 元｜现金 {plan['cash_before']:,.2f}",
        f"- 持仓快照日：{plan['holdings_as_of']}",
        f"- 计划后现金：{plan['cash_after']:,.2f}（底线 {plan['min_cash_ratio']:.2%}）",
        f"- 信号：`{plan['signal_hash']}`（策略 `{plan['preset']}` / `{plan['strategy_hash']}`）",
        f"- plan_hash：`{plan['plan_hash']}`",
    ]


def _order_table_lines(orders: list[dict[str, Any]], title: str) -> list[str]:
    lines = ["", title, ""]
    if not orders:
        lines.append("无。")
        return lines
    has_asset = any(str(order.get("symbol")) != str(order.get("asset", order.get("symbol")))
                    for order in orders)
    if has_asset:
        lines.extend([
            "| # | 方向 | 代码 | 归入资产 | 份数 | 参考价 | 限价 | 预计金额 | 费用 | 状态 |",
            "|---:|---|---|---|---:|---:|---:|---:|---:|---|",
        ])
        for order in orders:
            lines.append(
                f"| {order['sequence']} | {order['side']} | {order['symbol']} | "
                f"{order.get('asset', order['symbol'])} | {order['shares']} | "
                f"{order['price_ref']:.3f} | {order['limit_price']:.3f} | "
                f"{order['amount']:,.2f} | {order['fee']:.2f} | {order['status']} |"
            )
    else:
        lines.extend([
            "| # | 方向 | 代码 | 份数 | 参考价 | 限价 | 预计金额 | 费用 | 状态 |",
            "|---:|---|---|---:|---:|---:|---:|---:|---|",
        ])
        for order in orders:
            lines.append(
                f"| {order['sequence']} | {order['side']} | {order['symbol']} | "
                f"{order['shares']} | {order['price_ref']:.3f} | {order['limit_price']:.3f} | "
                f"{order['amount']:,.2f} | {order['fee']:.2f} | {order['status']} |"
            )
    return lines


def write_plan(plan_dir: str | Path, plan: dict[str, Any], account: AccountConfig) -> Path:
    directory = Path(plan_dir)
    directory.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        directory / "plan.json",
        json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    lines = _plan_header_lines(plan, account)
    if plan["mode"] == "lots":
        rows = [
            {
                "sequence": order["sequence"],
                "side": order["side"],
                "symbol": order["symbol"],
                "shares": order["shares"],
                "price_ref": order["price_ref"],
                "amount": order["amount"],
                "fee": order["fee"],
                "status": order["status"],
            }
            for order in plan["orders"]
        ]
        atomic_write_text(directory / "planned.csv", pd.DataFrame(rows).to_csv(index=False))
    else:
        atomic_write_text(
            directory / "planned.csv",
            pd.DataFrame(plan["guidance"]["rows"]).to_csv(index=False),
        )

    if plan["mode"] == "lots":
        lines.extend(["", "## 当前持仓快照", "", "| 代码 | 份额 |", "|---|---:|"])
        for symbol, shares in plan["holdings"].items():
            lines.append(f"| {symbol} | {shares} |")
        if not plan["holdings"]:
            lines.append("| - | 0 |")
        lines.extend(_order_table_lines(plan["orders"], "## 操作清单（先卖后买）"))
    else:
        if plan["mode"] == "mixed":
            if plan["orders"]:
                lines.extend(_order_table_lines(plan["orders"], "## 场内整手订单（先卖后买）"))
            guidance_rows = [
                row for row in plan["guidance"]["rows"] if row.get("order_sequence") is None
            ]
            if guidance_rows:
                display = {**plan["guidance"], "rows": guidance_rows, "warnings": []}
                lines.extend([
                    "", "## 金额指引（场外或金额估算）", "",
                    render_amounts(display), "",
                    "用 `ivw holdings confirm` 确认实际余额和份额；跳过用 `--status skipped`。",
                ])
        else:
            lines.extend([
                "", "按方向合并估算，现金为全部结算后的预估值。", "",
                render_amounts(plan["guidance"]), "",
                "用 `ivw holdings confirm` 确认实际余额和份额；跳过用 `--status skipped`。",
            ])
        lines.extend(
            f"> {warning}" for warning in plan["warnings"]
            if warning not in plan["guidance"]["warnings"]
        )
        lines.extend([
            "",
            "## 目标权重与执行后权重",
            "",
            "| 代码 | 目标权重 | 执行后权重 | 残差 | 参考价 |",
            "|---|---:|---:|---:|---:|",
        ])
        for symbol, target in plan["targets"].items():
            achieved = plan["achieved_weights"].get(symbol, 0.0)
            drift = plan["residual_drift"].get(symbol, 0.0)
            price = plan["prices"].get(symbol)
            lines.append(
                f"| {symbol} | {target:.2%} | {achieved:.2%} | {drift:+.2%} | "
                f"{'-' if price is None else f'{price:.3f}'} |"
            )
        lines.extend([
            "",
            f"最大绝对偏离：{plan['max_abs_drift']:.2%}",
            "",
            "残差来自整手取整、费用和执行缓冲；订单级未达标原因见下表。",
        ])
        if plan["shortfalls"]:
            lines.extend([
                "",
                "## 未达标原因",
                "",
                "| 方向 | 代码 | 目标份数 | 计划份数 | 原因 |",
                "|---|---|---:|---:|---|",
            ])
            for item in plan["shortfalls"]:
                lines.append(
                    f"| {item['side']} | {item['symbol']} | {item['desired_shares']} | "
                    f"{item['planned_shares']} | {item['reason']} |"
                )
            lines.extend([
                "",
                "未列出的残差来自整手取整：目标份额已向下取整到整手。",
            ])
        if plan["warnings"]:
            lines.extend(["", "## 警告", ""])
            lines.extend(f"- {warning}" for warning in plan["warnings"])
        steps = ["按计划自行交易；本工具不接券商、不自动下单。"]
        if plan["orders"]:
            steps.append(
                f"场内整手订单用 `ivw fill --account {account.id} --date <成交日> "
                "--fill <order_id>=<股数>@<成交价> --fee <佣金>` 分批报成交"
                "（先 `ivw holdings show` 取 `--if-hash` 一并传入防重）。"
            )
        steps.append(
            "场外/金额指引与在途用 `ivw holdings update` 报实际余额，"
            f"再用 `ivw holdings confirm --account {account.id} --date <实际执行日> "
            "--status executed --cash <实际现金> ...` 确认；未操作选 `--status skipped`。"
        )
        lines.extend(["", "## 执行后", ""])
        lines.extend(f"{index}. {step}" for index, step in enumerate(steps, 1))
        atomic_write_text(directory / "plan.md", "\n".join(lines) + "\n")
        return directory

    lines.extend([
        "",
        "## 目标权重与执行后权重",
        "",
        "| 代码 | 目标权重 | 执行后权重 | 残差 | 参考价 |",
        "|---|---:|---:|---:|---:|",
    ])
    for symbol, target in plan["targets"].items():
        achieved = plan["achieved_weights"].get(symbol, 0.0)
        drift = plan["residual_drift"].get(symbol, 0.0)
        price = plan["prices"].get(symbol)
        lines.append(
            f"| {symbol} | {target:.2%} | {achieved:.2%} | {drift:+.2%} | "
            f"{'-' if price is None else f'{price:.3f}'} |"
        )
    lines.extend([
        "",
        f"最大绝对偏离：{plan['max_abs_drift']:.2%}",
        "",
        "残差来自整手取整、费用和执行缓冲；订单级未达标原因见下表。",
    ])
    if plan["shortfalls"]:
        lines.extend([
            "",
            "## 未达标原因",
            "",
            "| 方向 | 代码 | 目标份数 | 计划份数 | 原因 |",
            "|---|---|---:|---:|---|",
        ])
        for item in plan["shortfalls"]:
            lines.append(
                f"| {item['side']} | {item['symbol']} | {item['desired_shares']} | "
                f"{item['planned_shares']} | {item['reason']} |"
            )
        lines.extend([
            "",
            "未列出的残差来自整手取整：目标份额已向下取整到整手。",
        ])
    if plan["warnings"]:
        lines.extend(["", "## 警告", ""])
        lines.extend(f"- {warning}" for warning in plan["warnings"])
    lines.extend([
        "",
        "## 执行后",
        "",
        "1. 按计划自行交易；本工具不接券商、不自动下单。",
        f"2. 场内成交后用 `ivw fill --account {account.id} --date <成交日> "
        "--fill <order_id>=<股数>@<成交价> --fee <佣金>` 报实际成交，可分批多次"
        "（先 `ivw holdings show` 取 `--if-hash` 一并传入防重）。",
        "3. 需手工修正余额用 `ivw holdings update`；核对确认用 `ivw holdings confirm`"
        "（显式带 `--date`、`--cash` 与实际份额），未操作选 `--status skipped`。",
    ])
    atomic_write_text(directory / "plan.md", "\n".join(lines) + "\n")
    return directory


def load_plan(plan_dir: str | Path) -> dict[str, Any]:
    path = Path(plan_dir) / "plan.json"
    if not path.exists():
        fail("PLAN_MISSING", f"plan not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail("PLAN_INVALID", f"plan is not valid JSON: {path}: {exc}")
    if not isinstance(raw, dict):
        fail("PLAN_INVALID", f"plan must be a JSON object: {path}")
    return raw


def latest_plan_dir(account_dir: str | Path) -> Path:
    plans = Path(account_dir) / "plans"
    if not plans.exists():
        fail("PLAN_MISSING", "no plans directory")
    candidates = sorted([path for path in plans.iterdir() if path.is_dir()])
    if not candidates:
        fail("PLAN_MISSING", "no plan directories")
    return candidates[-1]


def plan_for(account_dir: str | Path, as_of: str | pd.Timestamp) -> tuple[Path, dict[str, Any]]:
    """Return the plan covering ``as_of``, or the latest one if none covers it.

    Retrying an older execution date must not silently pick up a newer month's
    plan; the plan directory is selected by its signal/effective dates first.
    """
    plans = Path(account_dir) / "plans"
    if not plans.exists():
        fail("PLAN_MISSING", "no plans directory")
    candidates = sorted([path for path in plans.iterdir() if path.is_dir()])
    if not candidates:
        fail("PLAN_MISSING", "no plan directories")
    stamp = as_timestamp(as_of)
    matching: list[tuple[pd.Timestamp, Path, dict[str, Any]]] = []
    for directory in candidates:
        try:
            plan = load_plan(directory)
            signal = as_timestamp(plan["signal_date"])
            effective = as_timestamp(plan["effective_date"])
        except (InvVolError, KeyError, TypeError, ValueError):
            continue
        if signal <= stamp <= effective:
            matching.append((signal, directory, plan))
    if matching:
        _, directory, plan = max(matching, key=lambda item: item[0])
        return directory, plan
    latest = candidates[-1]
    return latest, load_plan(latest)
