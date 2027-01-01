"""Theoretical strategy NAV replay for live performance comparison.

Replays locally saved monthly ``signal.json`` weight files from the account's
strategy with the account's scheduled execution price (``next_close`` by
default, ``next_open`` for legacy schedules), whole-lot allocation, the
account's fee schedule and cash floor.  The resulting unit NAV can be overlaid on the live
account's unit NAV to show tracking difference and the strategy's own execution
friction.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import pandas as pd

from .config import AccountConfig, SystemConfig
from .data import load_panel
from .errors import InvVolError
from .execution import build_orders, floor_lot
from .market import read_bars_long
from .service import load_market_source
from .signal import load_signal, signal_root, verify_signal
from .valuation import price_tables

TRADING_DAYS = 252
SIGNAL_DIR_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _num(value: float | None, digits: int = 6) -> float | None:
    if value is None or not math.isfinite(float(value)):
        return None
    number = round(float(value), digits)
    return 0.0 if number == 0 else number


def _unavailable(account: AccountConfig, reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "reason": reason,
        "preset": account.spec.preset,
        "signal_source": account.spec.data_source,
        "curve": [],
        **extra,
    }


def _collect_signals(root: Path, account: AccountConfig) -> tuple[list[Any], list[str], Path]:
    source = account.spec.data_source
    base = signal_root(root, account.spec, source)
    skipped: list[str] = []
    if not base.is_dir():
        return [], skipped, base
    signals = []
    for directory in sorted(path for path in base.iterdir() if path.is_dir()):
        if not SIGNAL_DIR_NAME.match(directory.name):
            continue
        try:
            candidate = load_signal(directory)
            verify_signal(candidate)
        except InvVolError as exc:
            skipped.append(f"{directory.name}: {exc.code}: {exc.message}")
            continue
        if (
            candidate.preset != account.spec.preset
            or candidate.strategy_hash != account.spec.strategy_hash
            or candidate.source != source
        ):
            skipped.append(f"{directory.name}: strategy/source mismatch")
            continue
        signals.append(candidate)
    by_effective: dict[pd.Timestamp, Any] = {}
    for signal in sorted(signals, key=lambda item: (item.effective_date, item.signal_date)):
        by_effective[signal.effective_date] = signal
    return [by_effective[day] for day in sorted(by_effective)], skipped, base


def _signal_targets(signal: Any, universe: list[str]) -> dict[str, float] | None:
    weights = {symbol: float(signal.targets.get(symbol, 0.0)) for symbol in universe}
    cash = float(signal.targets.get("CASH", 1.0 - sum(weights.values())))
    if any(value < 0 for value in weights.values()) or cash < 0:
        return None
    total = sum(weights.values()) + cash
    if total <= 0 or abs(total - 1.0) > 0.01:
        return None
    weights["CASH"] = cash
    return weights


def _load_open_panel(
    root: Path,
    system: SystemConfig,
    symbols: list[str],
    source: str,
    end: pd.Timestamp,
) -> tuple[pd.DataFrame | None, str, str | None]:
    """Return (open panel, source label, fallback note)."""
    if source == "fixture":
        close_path = root / system.panel
        open_path = close_path.with_name(f"{close_path.stem}_open{close_path.suffix}")
        if open_path.exists():
            panel = load_panel(open_path)
            panel.index = pd.DatetimeIndex(panel.index).normalize()
            return panel.sort_index().loc[:end], "panel_open", None
        panel = load_panel(close_path)
        panel.index = pd.DatetimeIndex(panel.index).normalize()
        return (
            panel.sort_index().loc[:end],
            "panel_close_fallback",
            "缺少开盘价文件，已用收盘价代替开盘价回放",
        )
    if source == "snapshot":
        bars_path = root / system.snapshot_dir / "bars.csv"
        if not bars_path.exists():
            return None, "snapshot_missing", "快照 bars.csv 不存在"
        bars = pd.read_csv(bars_path, dtype={"symbol": str})
        if "open" not in bars.columns:
            return None, "snapshot_missing_open", "快照 bars.csv 缺少 open 列"
        bars["date"] = pd.to_datetime(bars["date"]).dt.normalize()
        panel = bars.pivot(index="date", columns="symbol", values="open").sort_index()
        return panel.loc[:end], "snapshot", None
    if source == "db":
        try:
            long = read_bars_long(root / system.db, symbols, end=end)
        except InvVolError as exc:
            return None, "db_missing", f"{exc.code}: {exc.message}"
        panel = long.pivot(index="date", columns="symbol", values="open").sort_index()
        return panel.loc[:end], "db", None
    return None, "unknown_source", f"unsupported source: {source}"


def _actions_by_day(actions: pd.DataFrame | None, days: pd.DatetimeIndex) -> dict[pd.Timestamp, list[dict]]:
    if actions is None or actions.empty:
        return {}
    frame = actions.copy()
    if "type" not in frame.columns and "event_type" in frame.columns:
        frame = frame.rename(columns={"event_type": "type"})
    if "ex_date" not in frame.columns or "type" not in frame.columns:
        return {}
    frame["ex_date"] = pd.to_datetime(frame["ex_date"]).dt.normalize()
    scheduled: dict[pd.Timestamp, list[dict]] = {}
    for row in frame.to_dict("records"):
        ex_date = row.get("ex_date")
        if pd.isna(ex_date) or ex_date < days[0] or ex_date > days[-1]:
            continue
        position = int(days.searchsorted(ex_date))
        if position >= len(days):
            continue
        scheduled.setdefault(days[position], []).append(row)
    return scheduled


def _apply_day_actions(
    day: pd.Timestamp,
    scheduled: dict[pd.Timestamp, list[dict]],
    positions: dict[str, int],
    cash: float,
    notes: list[str],
) -> float:
    for event in scheduled.get(day, []):
        symbol = str(event.get("symbol"))
        shares = positions.get(symbol, 0)
        if not shares:
            continue
        kind = str(event.get("type", ""))
        if kind == "split":
            try:
                ratio = float(event.get("ratio"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(ratio) or ratio <= 0:
                notes.append(f"{day.date()} {symbol} 拆分比例无效，已跳过")
                continue
            positions[symbol] = int(round(shares * ratio))
        elif kind == "cash_dividend":
            try:
                per_share = float(event.get("cash_per_share"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(per_share) and per_share:
                cash += round(shares * per_share, 2)
    return cash


def _annualized(nav_last: float, span_days: int) -> float:
    if span_days <= 0 or nav_last <= 0:
        return 0.0
    return float(nav_last ** (365.25 / span_days) - 1.0)


def _seed_positions(
    targets: dict[str, float],
    closes: pd.Series,
    opening_equity: float,
    lot: int,
    universe: list[str],
) -> tuple[dict[str, int], float]:
    cash = float(opening_equity)
    positions = {symbol: 0 for symbol in universe}
    for symbol in universe:
        weight = float(targets.get(symbol, 0.0))
        price = float(closes.get(symbol, 0.0))
        if weight <= 0 or price <= 0:
            continue
        shares = floor_lot(weight * opening_equity, price, lot)
        positions[symbol] = shares
        cash -= shares * price
    return positions, cash


def build_theoretical_curve(
    root: str | Path,
    account: AccountConfig,
    system: SystemConfig,
    *,
    days: pd.DatetimeIndex,
    actual_nav: list[float],
    opening_equity: float,
) -> dict[str, Any]:
    """Replay local signal artifacts into an aligned theoretical unit-NAV curve."""
    base = Path(root)
    if len(days) == 0 or opening_equity <= 0:
        return _unavailable(account, "缺少有效统计区间或期初权益")
    universe = list(account.spec.universe)
    strategy_source = account.spec.data_source
    signals, skipped, signal_base = _collect_signals(base, account)
    if not signals:
        reason = f"未找到有效的策略信号文件：{signal_base}"
        if skipped:
            reason += f"（跳过 {len(skipped)} 个无效文件）"
        return _unavailable(account, reason, skipped_signals=skipped)

    start, end = days[0], days[-1]
    eligible = [signal for signal in signals if signal.effective_date <= end]
    if not eligible:
        return _unavailable(account, "统计截止日前没有可用的策略信号", skipped_signals=skipped)
    seed_candidates = [signal for signal in eligible if signal.effective_date <= start]
    seed_signal = max(
        seed_candidates, key=lambda item: (item.effective_date, item.signal_date)
    ) if seed_candidates else None
    in_window = [signal for signal in eligible if signal.effective_date > start]
    if seed_signal is None and not in_window:
        return _unavailable(account, "统计区间内没有可用的策略信号", skipped_signals=skipped)

    try:
        market = load_market_source(base, system, universe, strategy_source, end)
    except InvVolError as exc:
        return _unavailable(account, f"策略行情不可用：{exc.code}: {exc.message}")
    close_panel = market.panel.copy()
    close_panel.index = pd.DatetimeIndex(close_panel.index).normalize()
    close_panel = close_panel.sort_index().loc[:end]
    try:
        close_values, _close_days = price_tables(close_panel, universe, days)
    except InvVolError as exc:
        return _unavailable(account, f"策略收盘价不可用：{exc.code}: {exc.message}")
    execution_mode = account.schedule.execute
    close_execution = execution_mode in {"close", "next_close"}
    price_label = "收盘" if close_execution else "开盘"
    notes: list[str] = []
    open_panel = None
    if close_execution:
        price_source = f"{strategy_source}_close"
    else:
        open_panel, price_source, open_note = _load_open_panel(
            base, system, universe, strategy_source, end
        )
        if open_note:
            notes.append(open_note)
    if skipped:
        notes.append(f"跳过 {len(skipped)} 个无效或过期信号文件")
    scheduled_actions = _actions_by_day(market.actions, days)

    events: dict[pd.Timestamp, Any] = {}
    for signal in in_window:
        position = int(days.searchsorted(signal.effective_date))
        if position >= len(days):
            continue
        day = days[position]
        if day > end:
            continue
        if day != signal.effective_date:
            notes.append(
                f"信号 {signal.signal_date.date()} 执行日 {signal.effective_date.date()} "
                f"未落在统计交易日，顺延到 {day.date()} {price_label}"
            )
        events[day] = signal

    seed_targets = _signal_targets(seed_signal, universe) if seed_signal is not None else None
    if seed_signal is not None and seed_targets is None:
        notes.append(f"建账种子信号 {seed_signal.signal_date.date()} 权重异常，未建仓")
        seed_signal = None
    if seed_signal is not None and seed_targets is not None:
        positions, cash = _seed_positions(
            seed_targets, close_values.iloc[0], float(opening_equity),
            account.execution.lot, universe,
        )
        notes.append(
            f"建账日收盘按 {seed_signal.signal_date.date()} 信号权重整手建仓（不计首次建仓费用）"
        )
    else:
        positions = {symbol: 0 for symbol in universe}
        cash = float(opening_equity)

    nav_values: list[float] = [1.0]
    signal_dates_used: list[str] = []
    if seed_signal is not None:
        signal_dates_used.append(seed_signal.signal_date.strftime("%Y-%m-%d"))
    fees_paid = 0.0
    slippage_cost = 0.0
    trade_count = 0
    rebalance_count = 0
    first_rebalance_date: str | None = None
    last_rebalance_date: str | None = None
    rules = dict(
        lot=account.execution.lot,
        min_trade=account.execution.min_trade,
        max_order_pct=account.execution.max_order_pct,
        min_cash_ratio=account.strategy.min_cash_ratio,
        execution_buffer=account.strategy.execution_buffer,
        fee_bps=account.fees.bps,
        fee_minimum=account.fees.minimum,
    )

    for index in range(1, len(days)):
        day = days[index]
        cash = _apply_day_actions(day, scheduled_actions, positions, cash, notes)
        signal = events.get(day)
        if signal is not None:
            targets = _signal_targets(signal, universe)
            exec_row = None
            if close_execution:
                candidate = close_values.iloc[index]
                if all(
                    symbol in close_values.columns
                    and pd.notna(candidate.get(symbol))
                    and float(candidate.get(symbol)) > 0
                    for symbol in universe
                ):
                    exec_row = pd.Series(
                        {symbol: float(candidate[symbol]) for symbol in universe}
                    )
            elif open_panel is not None and day in open_panel.index:
                candidate = open_panel.loc[day]
                if all(
                    symbol in open_panel.columns
                    and pd.notna(candidate.get(symbol))
                    and float(candidate.get(symbol)) > 0
                    for symbol in universe
                ):
                    exec_row = pd.Series(
                        {symbol: float(candidate[symbol]) for symbol in universe}
                    )
            if targets is None:
                notes.append(f"{day.date()} 信号 {signal.signal_date.date()} 权重无效，跳过调仓")
            elif exec_row is None:
                notes.append(
                    f"{day.date()} 缺少{price_label}价，跳过信号 {signal.signal_date.date()} 调仓"
                )
            else:
                equity_exec = cash + sum(
                    positions[symbol] * float(exec_row[symbol]) for symbol in universe
                )
                if equity_exec <= 0:
                    notes.append(f"{day.date()} 执行时权益非正，跳过调仓")
                else:
                    try:
                        plan = build_orders(
                            cash=cash,
                            positions=positions,
                            prices=exec_row,
                            targets=targets,
                            equity=equity_exec,
                            **rules,
                        )
                    except InvVolError as exc:
                        notes.append(
                            f"{day.date()} 理论调仓失败（{exc.code}: {exc.message}），保持原仓位"
                        )
                    else:
                        cash = plan.cash
                        for order in plan.orders:
                            symbol = str(order["symbol"])
                            shares = int(order["shares"])
                            if order["side"] == "SELL":
                                positions[symbol] = positions.get(symbol, 0) - shares
                            else:
                                positions[symbol] = positions.get(symbol, 0) + shares
                            fees_paid += float(order["fee"])
                            trade_count += 1
                            reference = signal.prices.get(symbol)
                            try:
                                reference_price = float(reference)
                            except (TypeError, ValueError):
                                reference_price = 0.0
                            if reference_price > 0:
                                exec_price = float(exec_row[symbol])
                                if order["side"] == "BUY":
                                    slippage_cost += shares * (exec_price - reference_price)
                                else:
                                    slippage_cost += shares * (reference_price - exec_price)
                        rebalance_count += 1
                        signal_dates_used.append(signal.signal_date.strftime("%Y-%m-%d"))
                        day_str = day.strftime("%Y-%m-%d")
                        first_rebalance_date = first_rebalance_date or day_str
                        last_rebalance_date = day_str
        close_row = close_values.iloc[index]
        equity = cash + sum(
            positions[symbol] * float(close_row[symbol]) for symbol in universe
        )
        if not math.isfinite(equity) or equity <= 0:
            return _unavailable(account, f"{day.date()} 理论权益非正或非有限")
        nav_values.append(equity / float(opening_equity))

    theory = pd.Series(nav_values, index=days, dtype=float)
    actual = pd.Series([float(value) for value in actual_nav], index=days, dtype=float)
    span_days = int((days[-1] - days[0]).days)
    theory_cumulative = float(theory.iloc[-1] - 1.0)
    actual_cumulative = float(actual.iloc[-1] - 1.0)
    theory_annualized = _annualized(float(theory.iloc[-1]), span_days)
    actual_annualized = _annualized(float(actual.iloc[-1]), span_days)
    drawdown = theory / theory.cummax() - 1.0
    max_drawdown = float(drawdown.min()) if len(drawdown) else 0.0
    differences = actual.pct_change().dropna() - theory.pct_change().dropna()
    if len(differences) > 1:
        std = float(differences.std(ddof=1))
        tracking_error = std * math.sqrt(TRADING_DAYS) if math.isfinite(std) else 0.0
    else:
        tracking_error = 0.0

    return {
        "status": "ok",
        "preset": account.spec.preset,
        "signal_source": strategy_source,
        "execution": execution_mode,
        "execution_price_source": price_source,
        "lot": account.execution.lot,
        "fee_bps": account.fees.bps,
        "fee_minimum": account.fees.minimum,
        "signal_count": len(signals),
        "signal_dates_used": signal_dates_used,
        "skipped_signals": skipped,
        "seed_signal_date": (
            seed_signal.signal_date.strftime("%Y-%m-%d") if seed_signal is not None else None
        ),
        "first_rebalance_date": first_rebalance_date,
        "last_rebalance_date": last_rebalance_date,
        "rebalance_count": rebalance_count,
        "trade_count": trade_count,
        "fees_paid": round(fees_paid, 2),
        "fees_pct": _num(fees_paid / opening_equity),
        "slippage_cost": round(slippage_cost, 2),
        "slippage_cost_pct": _num(slippage_cost / opening_equity),
        "ending_nav": _num(float(theory.iloc[-1])),
        "cumulative_return": _num(theory_cumulative),
        "annualized": _num(theory_annualized),
        "max_drawdown": _num(max_drawdown),
        "tracking_difference": _num(actual_cumulative - theory_cumulative),
        "tracking_difference_annualized": _num(actual_annualized - theory_annualized),
        "tracking_error": _num(tracking_error),
        "curve": [
            [str(days[i].date()), _num(float(nav_values[i]))] for i in range(len(days))
        ],
        "notes": notes,
    }
