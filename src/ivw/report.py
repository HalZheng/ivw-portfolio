"""Account reports based on the latest holdings snapshot."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .config import AccountConfig
from .errors import fail
from .holdings import Holdings, weights_at


def _price_at(panel: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series:
    available = panel.loc[:as_of]
    if available.empty:
        fail("DATA_MISSING", f"no price on or before {as_of.date()}")
    return available.iloc[-1]


def account_summary(
    account: AccountConfig,
    holdings: Holdings,
    panel: pd.DataFrame,
    as_of: pd.Timestamp,
) -> dict:
    outside = sorted(
        symbol for symbol, shares in holdings.positions.items()
        if shares and symbol not in account.universe
    )
    if outside:
        fail(
            "UNIVERSE_HOLDING",
            "latest holdings contain symbols outside the configured universe: "
            + ", ".join(outside),
        )
    prices = _price_at(panel, as_of)
    weights = weights_at(holdings, prices, account.universe)
    equity = float(holdings.cash)
    rows: list[dict] = []
    for symbol in account.universe:
        shares = holdings.positions.get(symbol, 0)
        price = float(prices[symbol])
        value = shares * price
        equity += value
        rows.append({
            "symbol": symbol,
            "shares": shares,
            "price": round(price, 3),
            "market_value": round(value, 2),
            "weight": round(weights[symbol], 6),
        })
    return {
        "account_id": account.id,
        "label": account.label,
        "as_of": as_of.strftime("%Y-%m-%d"),
        "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
        "cash": round(holdings.cash, 2),
        "cash_weight": round(weights["CASH"], 6),
        "equity": round(equity, 2),
        "positions": rows,
    }


def render_summary(summary: dict) -> str:
    lines = [
        f"# {summary['account_id']} · {summary['as_of']}",
        "",
    ]
    lines.extend(f"> {warning}" for warning in summary.get("warnings", []))
    if summary.get("warnings"):
        lines.append("")
    lines.extend([
        f"- 权益：{summary['equity']:,.2f}",
        f"- 现金：{summary['cash']:,.2f}（{summary['cash_weight']:.2%}）",
        f"- 持仓快照日：{summary['holdings_as_of']}",
        "",
        "| 代码 | 份额 | 价格 | 市值 | 权重 |",
        "|---|---:|---:|---:|---:|",
    ])
    for row in summary["positions"]:
        lines.append(
            f"| {row['symbol']} | {row['shares']} | {row['price']:.3f} | "
            f"{row['market_value']:,.2f} | {row['weight']:.2%} |"
        )
    return "\n".join(lines) + "\n"


def write_report(path: str | Path, summary: dict) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(render_summary(summary), encoding="utf-8")
    return file
