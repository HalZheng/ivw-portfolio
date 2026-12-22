"""Account reports based on the latest holdings snapshot."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .config import AccountConfig
from .holdings import Holdings
from .valuation import value_portfolio


def account_summary(
    account: AccountConfig,
    holdings: Holdings,
    panel: pd.DataFrame,
    as_of: pd.Timestamp,
    actions=None,
    quotes=None,
    source=None,
) -> dict:
    view = value_portfolio(holdings, account.universe, panel, as_of, actions, quotes, source=source)
    weights = view["weights"]
    outside = list(view.get("outside") or [])
    rows: list[dict] = []
    for symbol in [*account.universe, *outside]:
        shares = view["positions"].get(symbol, 0)
        price = view["prices"][symbol]
        value = view["values"][symbol]
        rows.append({
            "symbol": symbol,
            "shares": shares,
            "price": round(price, 3),
            "market_value": round(value, 2),
            "weight": round(weights[symbol], 6),
            "outside": symbol in outside,
        })
    return {
        "account_id": account.id,
        "label": account.label,
        "as_of": as_of.strftime("%Y-%m-%d"),
        "holdings_as_of": holdings.as_of.strftime("%Y-%m-%d"),
        "cash": round(holdings.cash, 2),
        "cash_weight": round(weights["CASH"], 6),
        "equity": round(view["equity"], 2),
        "outside": outside,
        "valuation": view,
        "warnings": view["warnings"],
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
        f"- 可用现金：{summary['cash']:,.2f}；待到账 {summary['valuation']['receivable']:,.2f}"
        f"（合计 {summary['cash_weight']:.2%}）",
        f"- 行情日：{summary['valuation']['market_date']}｜现金确认日：{summary['valuation']['cash_date']}",
        f"- 持仓快照日：{summary['holdings_as_of']}",
        "",
        "| 资产方向 | 直接持有ETF份额 | ETF价格 | 含映射及在途市值 | 权重 |",
        "|---|---:|---:|---:|---:|",
    ])
    for row in summary["positions"]:
        label = row["symbol"] + ("（资产池外）" if row.get("outside") else "")
        lines.append(
            f"| {label} | {row['shares']} | {row['price']:.3f} | "
            f"{row['market_value']:,.2f} | {row['weight']:.2%} |"
        )
    lines.extend(["", "## 估值明细", "", "| 产品 | 方向 | 类型 | 最后确认 | 价格日 | 市值 |",
                  "|---|---|---|---|---|---:|"])
    for item in summary["valuation"]["products"]:
        lines.append(f"| {item['product']} | {item['asset']} | {item['kind']} | "
                     f"{item['as_of']} | {item['price_date']} | {item['value']:,.2f} |")
    return "\n".join(lines) + "\n"


def write_report(path: str | Path, summary: dict) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(render_summary(summary), encoding="utf-8")
    return file
