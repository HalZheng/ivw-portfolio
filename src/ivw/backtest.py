"""Deterministic IVW backtest engine.

Rules:
- Target weights are computed from total-return data up to the signal close.
- Orders execute at the next session close by default (``next_close``); the
  engine also supports next-open and same-day close research modes.  No future
  data is used.
- Targets -> whole lots -> sells before buys -> cash floor / execution buffer -> fees.
- Daily equity = cash + sum(shares x close).
- Cash earns a configurable annual yield; no leverage and no shorting.
- Missing held-asset prices or a missing signal bar fail closed.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import yaml

from .calendar import anchor_session, as_timestamp, is_session, next_session
from .config import (
    ExecutionConfig,
    FeesConfig,
    ScheduleConfig,
    StrategyConfig,
    _strategy_config,
    load_strategy_spec,
)
from .data import (
    ACTION_COLUMNS,
    build_total_return,
    load_actions,
    load_panel,
    prepare_market_data,
    uncovered_price_jumps,
)
from .errors import InvVolError, fail
from .execution import build_orders, fee_for, floor_lot
from .regimes import market_states, regime_weights
from .scoring import TRADING_DAYS, scorecard, scorecard_v4
from .strategy import portfolio_targets

SCHEMA_VERSION = "1.0"
UNIT_FREQ = {"month": "M", "quarter": "Q", "year": "Y"}


@dataclass(frozen=True)
class BacktestConfig:
    universe: tuple[str, ...]
    strategy: StrategyConfig
    schedule: ScheduleConfig
    execution: ExecutionConfig
    fees: FeesConfig
    start: pd.Timestamp
    end: pd.Timestamp
    end_latest: bool
    initial_cash: float
    benchmark: str | None
    risk_free: float
    slippage_bps: float
    source: str
    panel: str
    open_panel: str
    actions: str
    snapshot_dir: str
    db: str
    missing_sessions: str
    out: str
    config_hash: str
    cash_yield: float = 0.0
    preset: str | None = None
    base_config_hash: str | None = None


@dataclass(frozen=True)
class BacktestResult:
    equity: pd.Series
    weights: pd.DataFrame
    trades: pd.DataFrame
    executions: pd.DataFrame
    metrics: dict[str, Any]
    benchmark: dict[str, Any] | None
    warnings: list[str]
    final_state: dict[str, Any]
    fingerprint: str
    attribution: pd.DataFrame


def with_preset(
    config: BacktestConfig,
    root: Path,
    preset: str,
    *,
    target_cash_weight: float | None = None,
    execute: str | None = None,
) -> BacktestConfig:
    """Keep the backtest's market, capital and execution assumptions.

    ``execute`` overrides the preset's schedule execution mode for research
    scripts that must reproduce historical next-open results after the
    built-in presets moved to ``next_close``.
    """
    spec = load_strategy_spec(root, preset, target_cash_weight=target_cash_weight)
    schedule = spec.schedule
    if execute is not None:
        _require(execute in {"next_open", "next_close", "close"}, "CONFIG_INVALID",
                 "with_preset execute must be next_open, next_close or close")
        schedule = replace(spec.schedule, execute=execute)
    base_hash = config.base_config_hash or config.config_hash
    fingerprint = _hash_config({
        "base": base_hash, "spec": spec.strategy_hash,
        "floor": spec.strategy.min_cash_ratio, "buffer": spec.strategy.execution_buffer,
    })
    return replace(config, universe=spec.universe, strategy=spec.strategy, schedule=schedule,
                   preset=preset, config_hash=fingerprint, base_config_hash=base_hash)


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        fail(code, message)


def _number(value: Any, name: str, default: float | None = None) -> float:
    if value is None:
        if default is None:
            fail("CONFIG_INVALID", f"{name} is required")
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        fail("CONFIG_INVALID", f"{name} must be a number")


def _integer(value: Any, name: str, default: int | None = None) -> int:
    if value is None:
        if default is None:
            fail("CONFIG_INVALID", f"{name} is required")
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError):
        fail("CONFIG_INVALID", f"{name} must be an integer")


def _hash_config(raw: dict[str, Any]) -> str:
    text = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load_backtest_config(path: str | Path, *, apply_preset: bool = True,
                         root: Path | None = None) -> BacktestConfig:
    file = Path(path)
    if not file.exists():
        fail("CONFIG_MISSING", f"missing backtest config: {file}")
    try:
        raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        fail("CONFIG_INVALID", f"cannot read backtest config {file}: {exc}")
    _require(isinstance(raw, dict), "CONFIG_INVALID", "backtest config must be a mapping")
    preset = raw.pop("preset", None)

    universe = raw.get("universe")
    _require(isinstance(universe, list) and len(universe) >= 2, "CONFIG_INVALID", "universe needs >=2 assets")
    symbols = tuple(str(item) for item in universe)
    _require(len(set(symbols)) == len(symbols), "CONFIG_INVALID", "universe has duplicates")

    strategy_raw = raw.get("strategy") or {}
    schedule_raw = raw.get("schedule") or {}
    execution_raw = raw.get("execution") or {}
    fees_raw = raw.get("fees") or {}
    data_raw = raw.get("data") or {}
    bt_raw = raw.get("backtest") or {}

    strategy = _strategy_config(strategy_raw, len(symbols))

    unit = str(schedule_raw.get("unit", "month"))
    anchor = str(schedule_raw.get("anchor", "last"))
    execute = str(schedule_raw.get("execute", "next_close"))
    every = _integer(schedule_raw.get("every"), "schedule.every", 1)
    _require(unit in UNIT_FREQ, "CONFIG_INVALID", "schedule.unit must be month/quarter/year")
    _require(anchor in {"first", "mid", "last"}, "CONFIG_INVALID", "schedule.anchor must be first/mid/last")
    _require(
        execute in {"next_open", "next_close", "close"},
        "CONFIG_INVALID",
        "schedule.execute must be next_open, next_close or close",
    )
    _require(every == 1, "NOT_IMPLEMENTED", "backtest only supports schedule.every=1")
    custom = schedule_raw.get("custom_dates") or []
    _require(isinstance(custom, list), "CONFIG_INVALID", "custom_dates must be a list")

    lot = _integer(execution_raw.get("lot"), "lot", 100)
    _require(lot > 0, "CONFIG_INVALID", "lot must be positive")
    min_trade = _number(execution_raw.get("min_trade"), "min_trade", 0.005)
    _require(0 <= min_trade < 0.1, "CONFIG_INVALID", "min_trade out of range")
    max_order = execution_raw.get("max_order_pct")
    if max_order is not None:
        max_order = _number(max_order, "max_order_pct")
        _require(0 < max_order <= 1, "CONFIG_INVALID", "max_order_pct out of range")
        _require(max_order >= min_trade, "CONFIG_INVALID", "max_order_pct must be >= min_trade")
    slippage_bps = _number(execution_raw.get("slippage_bps"), "slippage_bps", 0.0)
    _require(0 <= slippage_bps <= 200, "CONFIG_INVALID", "slippage_bps out of range")

    fees_bps = _number(fees_raw.get("bps"), "fees.bps", 5.0)
    fees_min = _number(fees_raw.get("min"), "fees.min", 5.0)
    _require(0 <= fees_bps <= 100, "CONFIG_INVALID", "fees.bps out of range")
    _require(fees_min >= 0, "CONFIG_INVALID", "fees.min must be >=0")

    if not bt_raw.get("start") or not bt_raw.get("end"):
        fail("CONFIG_INVALID", "backtest.start and backtest.end are required")
    start = as_timestamp(bt_raw["start"])
    end_raw = bt_raw["end"]
    end_latest = isinstance(end_raw, str) and end_raw.strip().lower() == "latest"
    end = start if end_latest else as_timestamp(end_raw)
    _require(is_session(start), "NOT_SESSION", f"backtest.start {start.date()} is not an XSHG session")
    if not end_latest:
        _require(start < end, "CONFIG_INVALID", "backtest.start must be before backtest.end")
        _require(is_session(end), "NOT_SESSION", f"backtest.end {end.date()} is not an XSHG session")
    initial_cash = _number(bt_raw.get("initial_cash"), "initial_cash", 1_000_000.0)
    _require(initial_cash > 0, "CONFIG_INVALID", "initial_cash must be positive")
    risk_free = _number(bt_raw.get("risk_free"), "risk_free", 0.0)
    cash_yield = _number(bt_raw.get("cash_yield"), "cash_yield", 0.0)
    _require(0 <= cash_yield <= 1, "CONFIG_INVALID", "cash_yield must be in [0, 1]")
    benchmark = bt_raw.get("benchmark")
    benchmark = str(benchmark) if benchmark else None

    source = str(data_raw.get("source", "fixture"))
    _require(source in {"fixture", "snapshot", "db"}, "CONFIG_INVALID", "data.source must be fixture/snapshot/db")
    panel = str(data_raw.get("panel", "examples/fixtures/panel.csv"))
    open_panel = str(data_raw.get("open_panel", "examples/fixtures/panel_open.csv"))
    actions = str(data_raw.get("actions", "examples/fixtures/actions.csv"))
    snapshot_dir = str(data_raw.get("snapshot_dir", "data/snapshot/latest"))
    db = str(data_raw.get("db", "data/market.db"))
    missing_sessions = str(data_raw.get("missing_sessions", "fail"))
    _require(
        missing_sessions in {"fail", "drop"},
        "CONFIG_INVALID",
        "data.missing_sessions must be fail or drop",
    )
    out = str(bt_raw.get("out", "out/backtest"))

    config = BacktestConfig(
        universe=symbols,
        strategy=strategy,
        schedule=ScheduleConfig(
            every=every,
            unit=unit,
            anchor=anchor,
            execute=execute,
            custom_dates=tuple(str(item) for item in custom),
        ),
        execution=ExecutionConfig(
            lot=lot,
            min_trade=min_trade,
            max_order_pct=max_order,
        ),
        fees=FeesConfig(bps=fees_bps, minimum=fees_min),
        start=start,
        end=end,
        end_latest=end_latest,
        initial_cash=initial_cash,
        benchmark=benchmark,
        risk_free=risk_free,
        cash_yield=cash_yield,
        slippage_bps=slippage_bps,
        source=source,
        panel=panel,
        open_panel=open_panel,
        actions=actions,
        snapshot_dir=snapshot_dir,
        db=db,
        missing_sessions=missing_sessions,
        out=out,
        config_hash=_hash_config(raw),
    )
    if apply_preset and preset is not None:
        return with_preset(config, root or file.resolve().parent.parent, str(preset))
    return config


def _normalise_actions(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame(columns=ACTION_COLUMNS)
    output = frame.copy()
    if "type" not in output.columns and "event_type" in output.columns:
        output = output.rename(columns={"event_type": "type"})
    for column in ACTION_COLUMNS:
        if column not in output.columns:
            output[column] = None
    output["ex_date"] = pd.to_datetime(output["ex_date"]).dt.normalize()
    return output


def _snapshot_frames(directory: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, str]:
    bars_path = directory / "bars.csv"
    meta_path = directory / "meta.json"
    if not bars_path.exists() or not meta_path.exists():
        fail(
            "DATA_MISSING",
            f"snapshot not found: {directory}; run ivw data sync then ivw data snapshot first",
        )
    bars = pd.read_csv(bars_path, dtype={"symbol": str})
    bars["date"] = pd.to_datetime(bars["date"]).dt.normalize()
    if "open" not in bars.columns:
        fail("DATA_MISSING", "snapshot bars.csv has no open column")
    close = bars.pivot(index="date", columns="symbol", values="close").sort_index()
    open_ = bars.pivot(index="date", columns="symbol", values="open").sort_index()
    actions_path = directory / "actions.csv"
    actions = pd.read_csv(actions_path, dtype={"symbol": str}) if actions_path.exists() else pd.DataFrame()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    from .market import verify_snapshot

    verify_snapshot(directory, meta)
    return close, open_, _normalise_actions(actions), str(meta.get("snapshot_id", "snapshot"))


def _reject_uncovered_jumps(
    close: pd.DataFrame, actions: pd.DataFrame, universe: tuple[str, ...] | list[str]
) -> None:
    jumps = uncovered_price_jumps(close, actions, universe)
    if not jumps:
        return
    detail = ", ".join(
        f"{item['symbol']} {item['date'].date()} {item['return']:.2%}" for item in jumps[:5]
    )
    fail(
        "PRICE_JUMP_UNCOVERED",
        f"unadjusted price jump without corporate action: {detail}; "
        "verify fund announcements and add the split/dividend to data/actions/seed.csv",
    )


def load_backtest_data(
    config: BacktestConfig, root: Path
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, str, list[str]]:
    if config.source == "fixture":
        close = load_panel(root / config.panel)
        open_ = load_panel(root / config.open_panel)
        actions = _normalise_actions(load_actions(root / config.actions))
        _require(close.index.equals(open_.index), "DATA_INVALID", "panel and open panel dates differ")
        _require(list(close.columns) == list(open_.columns), "DATA_INVALID", "panel and open panel columns differ")
        actions_path = root / config.actions
        actions_bytes = actions_path.read_bytes() if actions_path.exists() else b""
        fingerprint = hashlib.sha256(
            (root / config.panel).read_bytes()
            + b"\n" + (root / config.open_panel).read_bytes()
            + b"\n" + actions_bytes
        ).hexdigest()[:16]
        return close, open_, actions, fingerprint, []
    if config.source == "snapshot":
        close, open_, actions, fingerprint = _snapshot_frames(root / config.snapshot_dir)
        _reject_uncovered_jumps(close, actions, config.universe)
        meta = json.loads((root / config.snapshot_dir / "meta.json").read_text(encoding="utf-8"))
        dropped = list(meta.get("dropped_sessions") or [])
        warnings = [f"DROPPED_SESSION {day}: universe bar missing" for day in dropped]
        return close, open_, actions, fingerprint, warnings
    from .market import read_actions, read_bars_long

    db_path = root / config.db
    if not db_path.exists():
        fail("DATA_MISSING", f"database not found: {db_path}")
    symbols = list(config.universe)
    if config.benchmark and config.benchmark not in symbols:
        symbols.append(config.benchmark)
    long = read_bars_long(db_path, symbols)
    full = long.pivot(index="date", columns="symbol", values="close").sort_index()
    incomplete = full.index[full[list(config.universe)].isna().any(axis=1)]
    if len(incomplete) and config.missing_sessions == "fail":
        dates = ", ".join(day.strftime("%Y-%m-%d") for day in incomplete[:10])
        suffix = "" if len(incomplete) <= 10 else f" (+{len(incomplete) - 10} more)"
        fail(
            "DATA_GAPS",
            f"universe has missing bars on {len(incomplete)} sessions: {dates}{suffix}; "
            "set data.missing_sessions=drop to exclude them explicitly",
        )
    close = full.dropna(subset=list(config.universe))
    open_ = (
        long[long["symbol"].isin(config.universe)]
        .pivot(index="date", columns="symbol", values="open")
        .sort_index()
        .loc[close.index]
    )
    actions = _normalise_actions(read_actions(db_path, symbols))
    _reject_uncovered_jumps(close, actions, config.universe)
    fingerprint_text = "\n".join([
        full.to_csv(),
        open_.to_csv(),
        actions.to_csv(index=False),
    ])
    fingerprint = hashlib.sha256(fingerprint_text.encode("utf-8")).hexdigest()[:16]
    warnings = [f"DROPPED_SESSION {day.date()}: universe bar missing" for day in incomplete]
    return close, open_, actions, fingerprint, warnings


def _signal_dates(config: BacktestConfig, index: pd.DatetimeIndex) -> list[pd.Timestamp]:
    if config.schedule.custom_dates:
        dates = [as_timestamp(item) for item in config.schedule.custom_dates]
        for stamp in dates:
            _require(stamp in index, "DATA_MISSING_SIGNAL", f"custom signal date missing: {stamp.date()}")
        return sorted(stamp for stamp in dates if config.start <= stamp <= config.end)
    freq = UNIT_FREQ[config.schedule.unit]
    # Include one period before start so the portfolio can be seeded on the
    # first session inside the window instead of sitting in cash for a month.
    first = pd.Period(config.start, freq=freq) - 1
    signals: list[pd.Timestamp] = []
    for period in pd.period_range(first.start_time, config.end, freq=freq):
        anchor = anchor_session(as_timestamp(period.start_time), config.schedule.unit, config.schedule.anchor)
        if anchor > config.end:
            continue
        if anchor not in index:
            _require(anchor < config.start, "DATA_MISSING_SIGNAL", f"signal-day bar missing: {anchor.date()}")
            continue
        signals.append(anchor)
    return signals


def _target_weights(
    config: BacktestConfig,
    panel: pd.DataFrame,
    actions: pd.DataFrame,
    signal: pd.Timestamp,
) -> dict[str, float]:
    market = prepare_market_data(panel.loc[:signal], actions, config.universe, signal)
    return portfolio_targets(market, config.universe, signal, config.strategy)[0]


def _schedule_actions(actions: pd.DataFrame, index: pd.DatetimeIndex) -> pd.DataFrame:
    """Map each ex-date to the first session on or after it."""
    if actions.empty:
        return actions.assign(session=pd.Series(dtype="datetime64[ns]"))
    frame = actions.copy()
    frame["session"] = [index[pos] if pos < len(index) else pd.NaT for pos in index.searchsorted(frame["ex_date"])]
    return frame.dropna(subset=["session"])


def _apply_actions(
    day: pd.Timestamp,
    actions: pd.DataFrame,
    positions: dict[str, int],
    cash: float,
) -> tuple[float, list[dict[str, Any]]]:
    if actions.empty:
        return cash, []
    events = actions[actions["session"] == day]
    if events.empty:
        return cash, []
    rows: list[dict[str, Any]] = []
    for event in events.itertuples():
        symbol = str(event.symbol)
        shares = positions.get(symbol, 0)
        if not shares:
            continue
        kind = str(event.type)
        if kind == "cash_dividend":
            per_share = float(event.cash_per_share) if pd.notna(event.cash_per_share) else 0.0
            amount = round(shares * per_share, 2)
            if amount:
                cash += amount
                rows.append({"date": day, "symbol": symbol, "type": "cash_dividend", "shares": 0, "amount": amount})
        elif kind == "split":
            ratio = float(event.ratio) if pd.notna(event.ratio) else 1.0
            if ratio <= 0:
                fail("DATA_INVALID", f"split ratio must be positive for {symbol}")
            new_shares = round(shares * ratio)
            positions[symbol] = new_shares
            rows.append({"date": day, "symbol": symbol, "type": "split", "shares": new_shares - shares, "amount": 0.0})
    return cash, rows


def run_backtest(
    config: BacktestConfig,
    close: pd.DataFrame,
    open_: pd.DataFrame,
    actions: pd.DataFrame,
    fingerprint: str,
    data_warnings: list[str] | None = None,
    *,
    research_targets: Callable[[pd.Timestamp], dict[str, float]] | None = None,
    research_buy_blocks: dict[pd.Timestamp, set[str]] | None = None,
    research_delayed_buys: dict[pd.Timestamp, dict[str, int]] | None = None,
    research_delayed_sells: dict[pd.Timestamp, dict[str, int]] | None = None,
    research_conditional_orders: dict[pd.Timestamp, dict[str, dict[str, Any]]] | None = None,
    high: pd.DataFrame | None = None,
    low: pd.DataFrame | None = None,
    execution_delay: int = 0,
    freeze_orders: bool = False,
) -> BacktestResult:
    universe = list(config.universe)
    missing = [symbol for symbol in universe if symbol not in close.columns or symbol not in open_.columns]
    _require(not missing, "DATA_MISSING", f"missing symbols: {', '.join(missing)}")
    full_close = close.sort_index()
    close = full_close[universe]
    open_ = open_[universe].sort_index()
    _require(close.index.equals(open_.index), "DATA_INVALID", "close and open dates differ")
    sessions = close.index[(close.index >= config.start) & (close.index <= config.end)]
    _require(len(sessions) > 0, "DATA_MISSING", "no sessions in backtest window")
    _require(config.start in close.index, "DATA_MISSING", f"no bar on start date {config.start.date()}")
    _require(config.end in close.index, "DATA_MISSING", f"no bar on end date {config.end.date()}")

    scheduled_actions = _schedule_actions(actions, close.index)
    signals = _signal_dates(config, close.index)
    executions: dict[pd.Timestamp, pd.Timestamp] = {}
    targets_by_exec: dict[pd.Timestamp, dict[str, float]] = {}
    regimes = {}
    warnings: list[str] = list(data_warnings or [])
    relevant_actions = scheduled_actions[
        scheduled_actions["session"].between(sessions[0], sessions[-1])
        & scheduled_actions["symbol"].astype(str).isin(universe)
    ] if not scheduled_actions.empty else scheduled_actions
    action_symbols = (
        set(relevant_actions["symbol"].astype(str)) if not relevant_actions.empty else set()
    )
    for symbol in universe:
        if symbol not in action_symbols:
            warnings.append(
                f"NO_CORPORATE_ACTIONS[{symbol}]: 本次回测区间内该标的没有分红或拆分事件，"
                "未计入公司行动；请核对数据导入再解读含分红口径的结果"
            )
    execution_mode = config.schedule.execute
    same_day_close = execution_mode == "close"
    close_execution = execution_mode in {"close", "next_close"}
    _require(
        0 <= execution_delay <= 10
        and not (execution_mode != "next_open" and (execution_delay or freeze_orders)),
        "CONFIG_INVALID",
        "execution experiments require next_open and delay 0..10",
    )
    _require(not ((research_delayed_buys or research_delayed_sells)
                  and (execution_mode != "next_open" or execution_delay or freeze_orders)),
             "CONFIG_INVALID", "delayed trades are a standalone research experiment on next_open")
    delayed_map = research_delayed_buys or {}
    delayed_sell_map = research_delayed_sells or {}
    conditional_map = research_conditional_orders or {}
    _require(not (conditional_map and (execution_mode != "next_open" or execution_delay
                                       or freeze_orders or delayed_map or delayed_sell_map)),
             "CONFIG_INVALID", "conditional orders are a standalone research experiment on next_open")
    high_panel = low_panel = None
    if conditional_map:
        _require(high is not None and low is not None, "DATA_MISSING",
                 "conditional orders require high and low price panels")
        high_panel = high.sort_index()[universe]
        low_panel = low.sort_index()[universe]
        _require(high_panel.index.equals(close.index) and low_panel.index.equals(close.index),
                 "DATA_INVALID", "high/low dates differ from close")
    pending_delayed: dict[pd.Timestamp, list[dict[str, Any]]] = {}
    pending_conditional: list[dict[str, Any]] = []
    rules = dict(
        lot=config.execution.lot,
        min_trade=config.execution.min_trade,
        max_order_pct=config.execution.max_order_pct,
        min_cash_ratio=config.strategy.min_cash_ratio,
        execution_buffer=config.strategy.execution_buffer,
        fee_bps=config.fees.bps,
        fee_minimum=config.fees.minimum,
    )
    if freeze_orders or execution_delay:
        warnings.append(f"EXECUTION_EXPERIMENT freeze_orders={freeze_orders}, extra_sessions={execution_delay}")
    if same_day_close:
        warnings.append(
            "EXECUTION_MODE close: research-only, assumes the signal-day close can be traded at that same close"
        )
    warmup_skips = 0
    for signal in signals:
        if signal == config.end and not same_day_close:
            warnings.append(f"SKIP_SIGNAL {signal.date()}: next session is outside backtest")
            continue
        effective = signal if same_day_close else next_session(signal)
        for _ in range(execution_delay):
            if effective > config.end:
                break
            effective = next_session(effective)
        if effective < config.start:
            continue
        if effective > config.end:
            warnings.append(f"SKIP_SIGNAL {signal.date()}: effective date {effective.date()} is after backtest end")
            continue
        _require(effective in close.index, "DATA_MISSING_EXECUTION", f"execution bar missing: {effective.date()}")
        try:
            if research_targets is None and config.strategy.type == "nav_regime":
                market = prepare_market_data(close.loc[:signal], actions, universe, signal)
                tail = replace(config.strategy, type="tail_guard")
                targets = portfolio_targets(market, universe, signal, tail)[0]
                daily = market.total_return.loc[:signal].drop(columns=tail.bond).pct_change()
                regimes[signal] = market_states(daily, [signal], 60).iloc[0]
            elif research_targets is None:
                targets = _target_weights(config, close, actions, signal)
            else:
                targets = research_targets(signal)
        except InvVolError as exc:
            # A strict 60-day lookback means the first signals of a backtest may
            # not have enough history. Stay in cash for that rebalance instead of
            # guessing weights; any later failure is still fatal.
            if (
                exc.code in {"INSUFFICIENT_HISTORY", "VOL_TOO_LOW"}
                and not targets_by_exec
                and "bond_step replay" not in exc.message
            ):
                warmup_skips += 1
                warnings.append(f"WARMUP_SKIP {signal.date()}: {exc.code}")
                continue
            raise
        _require(effective not in executions, "CONFIG_INVALID", "overlapping executions")
        executions[effective] = signal
        targets_by_exec[effective] = targets
    if warmup_skips and not targets_by_exec:
        fail(
            "INSUFFICIENT_HISTORY",
            f"no signal in {config.start.date()}..{config.end.date()} could be computed "
            f"({warmup_skips} warmup skips); refusing an all-cash backtest",
        )

    cash = float(config.initial_cash)
    positions = {symbol: 0 for symbol in universe}
    cost_basis = {symbol: 0.0 for symbol in universe}
    realized = 0.0
    fees_paid = 0.0
    dividends = 0.0
    interest = 0.0
    trade_rows: list[dict[str, Any]] = []
    execution_rows: list[dict[str, Any]] = []
    action_rows: list[dict[str, Any]] = []
    equity_values: list[float] = []
    equity_dates: list[pd.Timestamp] = []
    weight_rows: list[dict[str, Any]] = []
    pnl_rows = []
    previous_market = dict.fromkeys(universe, 0.)
    frozen = {}

    def _book_order(order: dict[str, Any], signal: pd.Timestamp, day: pd.Timestamp,
                    pnl: dict[str, float]) -> None:
        nonlocal cash, realized, fees_paid
        symbol = str(order["symbol"])
        side = str(order["side"])
        shares = int(order["shares"])
        price = float(order["price"])
        amount = float(order["amount"])
        fee = float(order["fee"])
        held = positions[symbol]
        if side == "SELL":
            average = cost_basis[symbol] / held if held else 0.0
            removed = average * shares
            positions[symbol] = held - shares
            cost_basis[symbol] = cost_basis[symbol] - removed
            realized += amount - fee - removed
            cash += amount - fee
        else:
            positions[symbol] = held + shares
            cost_basis[symbol] = cost_basis[symbol] + amount + fee
            cash -= amount + fee
        fees_paid += fee
        signed = shares if side == "BUY" else -shares
        pnl[symbol] += signed * (float(close.at[day, symbol]) - price) - fee
        trade_rows.append({
            "signal_date": signal.strftime("%Y-%m-%d"),
            "date": day.strftime("%Y-%m-%d"),
            "symbol": symbol,
            "side": side,
            "shares": shares,
            "price": round(price, 3),
            "amount": round(amount, 2),
            "fee": fee,
            "target_weight": round(float(order["target_weight"]), 6),
        })

    def _book(order_plan, signal: pd.Timestamp, day: pd.Timestamp, pnl: dict[str, float]) -> None:
        for order in order_plan.orders:
            _book_order(order, signal, day, pnl)

    for day in sessions:
        pnl = dict.fromkeys(universe, 0.)
        earned = 0.
        if equity_dates and config.cash_yield:
            days = (day - equity_dates[-1]).days
            earned = cash * ((1 + config.cash_yield) ** (days / 365) - 1)
            cash += earned
            interest += earned
        cash, applied = _apply_actions(day, scheduled_actions, positions, cash)
        for symbol, shares in positions.items():
            pnl[symbol] = (shares * float(close.at[day, symbol]) if shares else 0.) - previous_market[symbol]
        for row in applied:
            action_rows.append(row)
            if row["type"] == "cash_dividend":
                dividends += float(row["amount"])
                pnl[row["symbol"]] += float(row["amount"])

        signal = executions.get(day)
        if signal is not None:
            targets = targets_by_exec[day]
            if signal in regimes:
                # Exclude intervening closes even in delayed-execution experiments.
                nav = pd.Series(equity_values, index=pd.DatetimeIndex(equity_dates), dtype=float)
                targets = regime_weights(targets, config.strategy.bond, regimes[signal],
                                         nav.loc[:signal], config.initial_cash, signal)
            prices = close.loc[day] if close_execution else open_.loc[day]
            price_kind = "close" if close_execution else "open"
            missing_price = [symbol for symbol in universe if not float(prices[symbol]) > 0]
            _require(not missing_price, "DATA_MISSING",
                     f"missing {price_kind} price on {day.date()}: {', '.join(missing_price)}")
            equity_open = cash + sum(positions[symbol] * float(prices[symbol]) for symbol in universe)
            _require(equity_open > 0, "STATE_INVALID", "equity must be positive")
            if research_buy_blocks:
                targets = targets.copy()
                for symbol in research_buy_blocks.get(signal, set()):
                    held = positions[symbol] * float(prices[symbol]) / equity_open
                    if targets[symbol] > held:
                        targets["CASH"] = targets.get("CASH", 0.0) + targets[symbol] - held
                        targets[symbol] = held
            delays = delayed_map.get(signal, {})
            sell_delays = delayed_sell_map.get(signal, {})
            if delays or sell_delays:
                targets = targets.copy()
                for symbol, extra in sell_delays.items():
                    extra = int(extra)
                    _require(symbol in universe and 1 <= extra <= 20, "CONFIG_INVALID",
                             f"invalid delayed sell {symbol}: {extra}")
                    held = positions[symbol] * float(prices[symbol]) / equity_open
                    wanted = float(targets.get(symbol, 0.0))
                    if wanted >= held:
                        continue
                    pos = close.index.get_loc(day)
                    if pos + extra >= len(close.index) or close.index[pos + extra] > config.end:
                        warnings.append(f"DELAYED_SELL_SKIPPED {symbol} {signal.date()}: no session {extra} later")
                        continue
                    targets[symbol] = held
                    targets["CASH"] = 1.0 - sum(float(targets.get(s, 0.0)) for s in universe)
                    pending_delayed.setdefault(close.index[pos + extra], []).append(
                        {"signal": signal, "symbol": symbol, "target_weight": wanted, "side": "SELL"}
                    )
                for symbol, extra in delays.items():
                    extra = int(extra)
                    _require(symbol in universe and 1 <= extra <= 20, "CONFIG_INVALID",
                             f"invalid delayed buy {symbol}: {extra}")
                    held = positions[symbol] * float(prices[symbol]) / equity_open
                    wanted = float(targets.get(symbol, 0.0))
                    if wanted <= held:
                        continue
                    pos = close.index.get_loc(day)
                    if pos + extra >= len(close.index) or close.index[pos + extra] > config.end:
                        warnings.append(f"DELAYED_BUY_SKIPPED {symbol} {signal.date()}: no session {extra} later")
                        continue
                    targets["CASH"] = targets.get("CASH", 0.0) + wanted - held
                    targets[symbol] = held
                    pending_delayed.setdefault(close.index[pos + extra], []).append(
                        {"signal": signal, "symbol": symbol, "target_weight": wanted, "side": "BUY"}
                    )
            cond_specs = conditional_map.get(signal, {})
            if cond_specs:
                targets = targets.copy()
                for symbol, spec in cond_specs.items():
                    _require(symbol in universe, "CONFIG_INVALID", f"unknown conditional symbol {symbol}")
                    side_spec = str(spec.get("side", "")).upper()
                    _require(side_spec in {"BUY", "SELL", "ANY"}, "CONFIG_INVALID",
                             f"invalid conditional side {side_spec}")
                    offset = float(spec.get("offset", 0.0))
                    valid = int(spec.get("valid", 5))
                    fallback = str(spec.get("fallback", "expire"))
                    reference = str(spec.get("reference", "signal_close"))
                    _require(0.0 <= offset <= 0.1 and 1 <= valid <= 10
                             and fallback in {"expire", "market"} and reference in {"signal_close", "open"},
                             "CONFIG_INVALID", f"invalid conditional spec for {symbol}")
                    held = positions[symbol] * float(prices[symbol]) / equity_open
                    wanted = float(targets.get(symbol, 0.0))
                    actual_side = "BUY" if wanted > held else "SELL" if wanted < held else None
                    if actual_side is None or (side_spec != "ANY" and side_spec != actual_side):
                        continue
                    side = actual_side
                    if side == "SELL" and cash < config.strategy.min_cash_ratio * equity_open - 1e-9:
                        # 调整池已低于执行底线时先按市价卖，避免把现金拖到地板下。
                        continue
                    target_shares = floor_lot(wanted * equity_open, float(prices[symbol]), config.execution.lot)
                    desired_shares = (target_shares - positions[symbol]) if side == "BUY" \
                        else (positions[symbol] - target_shares)
                    if desired_shares <= 0:
                        continue
                    if desired_shares * float(prices[symbol]) < config.execution.min_trade * equity_open:
                        continue
                    ref_price = float(close.at[signal, symbol]) if reference == "signal_close" \
                        else float(prices[symbol])
                    limit_price = ref_price * (1.0 - offset) if side == "BUY" else ref_price * (1.0 + offset)
                    if side == "BUY":
                        targets["CASH"] = targets.get("CASH", 0.0) + wanted - held
                        targets[symbol] = held
                    else:
                        targets[symbol] = held
                        targets["CASH"] = 1.0 - sum(float(targets.get(s, 0.0)) for s in universe)
                    pending_conditional.append({
                        "signal": signal, "symbol": symbol, "side": side,
                        "shares": int(desired_shares), "limit": float(limit_price),
                        "remaining": valid, "fallback": fallback,
                        "target_weight": wanted, "force_market": False,
                    })
            desired = None
            if freeze_orders:
                _require(not any(r.type == "split" and r.symbol in universe and signal < r.session <= day
                                 for r in scheduled_actions.itertuples()), "SPLIT_REVIEW",
                         "split between signal and execution requires revised orders")
                old_cash, old_positions = frozen.pop(signal, (config.initial_cash, dict.fromkeys(universe, 0)))
                refs = close.loc[signal]
                planned = build_orders(cash=old_cash, positions=old_positions, prices=refs,
                                       equity=old_cash + sum(n * refs[s] for s, n in old_positions.items()),
                                       targets=targets, **rules)
                desired = old_positions.copy()
                for order in planned.orders:
                    desired[order["symbol"]] += order["shares"] * (1 if order["side"] == "BUY" else -1)
            order_plan = build_orders(
                cash=cash, positions=positions, prices=prices[universe], targets=targets,
                equity=equity_open, slippage_bps=config.slippage_bps, frozen_shares=desired, **rules,
            )
            warnings.extend(f"{warning} on {day.date()}" for warning in order_plan.warnings)
            _book(order_plan, signal, day, pnl)
            execution_rows.append({
                "date": day.strftime("%Y-%m-%d"),
                "signal_date": signal.strftime("%Y-%m-%d"),
                "equity_open": round(equity_open, 2),
                "cash_after": round(cash, 2),
                "cash_weight_after": round(cash / equity_open, 6),
            })

        due_items = pending_delayed.pop(day, [])
        if due_items:
            prices = close.loc[day] if close_execution else open_.loc[day]
            price_kind = "close" if close_execution else "open"
            missing_price = [symbol for symbol in universe if not float(prices[symbol]) > 0]
            _require(not missing_price, "DATA_MISSING",
                     f"missing {price_kind} price on {day.date()}: {', '.join(missing_price)}")
            equity_open = cash + sum(positions[symbol] * float(prices[symbol]) for symbol in universe)
            _require(equity_open > 0, "STATE_INVALID", "equity must be positive")
            for sig in dict.fromkeys(item["signal"] for item in due_items):
                items = [item for item in due_items if item["signal"] == sig]
                delayed_targets: dict[str, float] = {}
                for item in items:
                    symbol = str(item["symbol"])
                    held = positions[symbol] * float(prices[symbol]) / equity_open
                    if item["side"] == "BUY":
                        delayed_targets[symbol] = max(float(item["target_weight"]), held)
                    else:
                        delayed_targets[symbol] = min(float(item["target_weight"]), held)
                order_plan = build_orders(
                    cash=cash, positions=positions, prices=prices[universe], targets=delayed_targets,
                    equity=equity_open, slippage_bps=config.slippage_bps, **rules,
                )
                warnings.extend(f"{warning} on {day.date()}" for warning in order_plan.warnings)
                _book(order_plan, sig, day, pnl)
                execution_rows.append({
                    "date": day.strftime("%Y-%m-%d"),
                    "signal_date": sig.strftime("%Y-%m-%d"),
                    "equity_open": round(equity_open, 2),
                    "cash_after": round(cash, 2),
                    "cash_weight_after": round(cash / equity_open, 6),
                })

        if pending_conditional:
            open_prices = open_.loc[day]
            equity_pending = cash + sum(positions[s] * float(open_prices[s]) for s in universe)
            high_row = high_panel.loc[day]
            low_row = low_panel.loc[day]
            slip = config.slippage_bps / 10000.0
            keep: list[dict[str, Any]] = []
            for order in pending_conditional:
                symbol = str(order["symbol"])
                side = str(order["side"])
                shares = int(order["shares"])
                if order.get("force_market"):
                    px = float(open_prices[symbol]) * (1.0 + slip if side == "BUY" else 1.0 - slip)
                    if side == "BUY":
                        spendable = max(cash - config.strategy.min_cash_ratio * equity_pending, 0.0)
                        amount = shares * px
                        fee = fee_for(amount, config.fees.bps, config.fees.minimum)
                        while shares > 0 and amount + fee > spendable + 1e-9:
                            shares -= config.execution.lot
                            amount = shares * px
                            fee = fee_for(amount, config.fees.bps, config.fees.minimum)
                        if shares <= 0:
                            continue
                    else:
                        shares = min(shares, positions[symbol])
                        if shares <= 0:
                            continue
                        amount = shares * px
                        fee = fee_for(amount, config.fees.bps, config.fees.minimum)
                    _book_order({"symbol": symbol, "side": side, "shares": shares, "price": px,
                                 "amount": amount, "fee": fee, "target_weight": order["target_weight"]},
                                order["signal"], day, pnl)
                    continue
                if int(order["remaining"]) <= 0:
                    if order["fallback"] == "market":
                        order["force_market"] = True
                        keep.append(order)
                    continue
                o = float(open_prices[symbol])
                hi = float(high_row[symbol])
                lo = float(low_row[symbol])
                fill_price = None
                if side == "BUY":
                    if o <= float(order["limit"]):
                        fill_price = o
                    elif lo <= float(order["limit"]):
                        fill_price = float(order["limit"])
                else:
                    if o >= float(order["limit"]):
                        fill_price = o
                    elif hi >= float(order["limit"]):
                        fill_price = float(order["limit"])
                if fill_price is not None:
                    if side == "BUY":
                        spendable = max(cash - config.strategy.min_cash_ratio * equity_pending, 0.0)
                        amount = shares * fill_price
                        fee = fee_for(amount, config.fees.bps, config.fees.minimum)
                        while shares > 0 and amount + fee > spendable + 1e-9:
                            shares -= config.execution.lot
                            amount = shares * fill_price
                            fee = fee_for(amount, config.fees.bps, config.fees.minimum)
                        if shares <= 0:
                            order["remaining"] = int(order["remaining"]) - 1
                            if int(order["remaining"]) > 0:
                                keep.append(order)
                            elif order["fallback"] == "market":
                                order["force_market"] = True
                                keep.append(order)
                            continue
                    else:
                        shares = min(shares, positions[symbol])
                        if shares <= 0:
                            continue
                        amount = shares * fill_price
                        fee = fee_for(amount, config.fees.bps, config.fees.minimum)
                    _book_order({"symbol": symbol, "side": side, "shares": shares, "price": fill_price,
                                 "amount": amount, "fee": fee, "target_weight": order["target_weight"]},
                                order["signal"], day, pnl)
                else:
                    order["remaining"] = int(order["remaining"]) - 1
                    if int(order["remaining"]) > 0:
                        keep.append(order)
                    elif order["fallback"] == "market":
                        order["force_market"] = True
                        keep.append(order)
            pending_conditional = keep

        prices_close = close.loc[day]
        missing_close = [symbol for symbol in universe if positions[symbol] and not float(prices_close[symbol]) > 0]
        _require(not missing_close, "DATA_MISSING_VALUATION", f"missing close on {day.date()}: {', '.join(missing_close)}")
        equity = cash + sum(positions[symbol] * float(prices_close[symbol]) for symbol in universe)
        _require(equity > 0, "STATE_INVALID", "equity must be positive")
        equity_dates.append(day)
        equity_values.append(equity)
        if freeze_orders and day in signals:
            frozen[day] = (cash, positions.copy())
        pnl["CASH"] = earned
        pnl_rows.append(pnl)
        row: dict[str, Any] = {"date": day.strftime("%Y-%m-%d")}
        for symbol in universe:
            previous_market[symbol] = positions[symbol] * float(prices_close[symbol]) if positions[symbol] else 0.
            row[symbol] = round(previous_market[symbol] / equity, 6)
        row["CASH"] = round(cash / equity, 6)
        weight_rows.append(row)

    equity = pd.Series(equity_values, index=pd.DatetimeIndex(equity_dates), name="equity")
    weights = pd.DataFrame(weight_rows).set_index("date")
    trades = pd.DataFrame(trade_rows)
    metrics = compute_metrics(equity, weights, trades, config)
    pnl = pd.DataFrame(pnl_rows, index=equity.index)
    prior = equity.shift(fill_value=config.initial_cash)
    _require((pnl.sum(axis=1) - (equity - prior)).abs().max() < .0001,
             "STATE_INVALID", "daily contribution does not reconcile")
    contributions = pnl.div(prior, axis=0)
    returns = contributions.sum(axis=1)
    variance = returns.var() if len(returns) > 1 else 0.
    attribution = pd.DataFrame({"pnl": pnl.sum(), "return_contribution": pnl.sum() / config.initial_cash,
                                "average_weight": weights.mean()})
    attribution["risk_share"] = (contributions.apply(lambda r: r.cov(returns)) / variance
                                 if variance > 0 else 0.)
    attribution.index.name = "symbol"
    benchmark = _benchmark_metrics(config, full_close, sessions, actions)
    unrealized = sum(
        positions[symbol] * float(close.loc[sessions[-1], symbol]) - cost_basis[symbol]
        for symbol in universe
        if positions[symbol]
    )
    final_state = {
        "cash": round(cash, 2),
        "positions": {symbol: int(shares) for symbol, shares in positions.items() if shares},
        "cost_basis": {symbol: round(value, 2) for symbol, value in cost_basis.items() if value},
        "realized_pnl": round(realized, 2),
        "unrealized_pnl": round(unrealized, 2),
        "dividends": round(dividends, 2),
        "cash_interest": round(interest, 2),
        "fees": round(fees_paid, 2),
        "equity": round(float(equity.iloc[-1]), 2),
    }
    return BacktestResult(
        equity=equity,
        weights=weights,
        trades=trades,
        executions=pd.DataFrame(execution_rows),
        metrics=metrics,
        benchmark=benchmark,
        warnings=warnings,
        final_state=final_state,
        fingerprint=fingerprint,
        attribution=attribution,
    )


def _curve_metrics(
    equity: pd.Series,
    risk_free: float,
    *,
    initial_value: float | None = None,
) -> dict[str, Any]:
    """Calculate metrics from daily closes, optionally anchored to initial cash.

    The backtest starts immediately before the first session.  Supplying
    ``initial_value`` therefore adds one return period: initial cash -> first
    close.  Without this anchor, first-day P&L and costs disappear from total
    return, CAGR, Sharpe and drawdown.
    """
    curve = equity.astype(float)
    if initial_value is not None:
        if not math.isfinite(initial_value) or initial_value <= 0:
            fail("CONFIG_INVALID", "initial value must be positive")
        baseline = pd.Series(
            [float(initial_value)],
            index=pd.DatetimeIndex([curve.index[0] - pd.Timedelta(nanoseconds=1)]),
        )
        curve = pd.concat([baseline, curve])
    returns = curve.pct_change().dropna()
    periods = len(returns)
    if periods == 0:
        return {"total_return": 0.0, "cagr": 0.0, "sharpe": 0.0, "max_drawdown": 0.0, "annual_volatility": 0.0}
    total_return = float(curve.iloc[-1] / curve.iloc[0] - 1.0)
    cagr = float((curve.iloc[-1] / curve.iloc[0]) ** (TRADING_DAYS / periods) - 1.0)
    std = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    excess = returns - risk_free / TRADING_DAYS
    sharpe = float(excess.mean() / std * math.sqrt(TRADING_DAYS)) if std > 0 else 0.0
    drawdown = curve / curve.cummax() - 1.0
    return {
        "total_return": round(total_return, 6),
        "cagr": round(cagr, 6),
        "sharpe": round(sharpe, 6),
        "max_drawdown": round(float(drawdown.min()), 6),
        "annual_volatility": round(std * math.sqrt(TRADING_DAYS), 6),
    }


def compute_metrics(
    equity: pd.Series,
    weights: pd.DataFrame,
    trades: pd.DataFrame,
    config: BacktestConfig,
) -> dict[str, Any]:
    base = _curve_metrics(equity, config.risk_free, initial_value=config.initial_cash)
    # There are len(equity) daily returns when the curve is anchored to the
    # initial cash immediately before the first session.
    periods = len(equity)
    years = periods / TRADING_DAYS if periods > 0 else 0.0
    traded = float(trades["amount"].sum()) if not trades.empty else 0.0
    average_equity = float(equity.mean())
    turnover = traded / average_equity / years if years > 0 and average_equity > 0 else 0.0
    risky = 1.0 - weights["CASH"].astype(float)
    annual: list[dict[str, Any]] = []
    previous = float(config.initial_cash)
    for year, group in equity.groupby(equity.index.year):
        last = float(group.iloc[-1])
        annual.append({"year": int(year), "return": round(last / previous - 1.0, 6)})
        previous = last
    metrics = {
        **base,
        "annual_turnover": round(float(turnover), 6),
        "average_risky_exposure": round(float(risky.mean()), 6),
        "trades": len(trades),
        "years": round(float(years), 4),
        "annual_returns": annual,
        "final_equity": round(float(equity.iloc[-1]), 2),
    }
    metrics["scorecard"] = scorecard(equity, config.initial_cash, metrics)
    metrics["scorecard_v4"] = scorecard_v4(
        equity, config.initial_cash, metrics, len(trades)
    )
    return metrics


def _benchmark_metrics(
    config: BacktestConfig,
    close: pd.DataFrame,
    sessions: pd.DatetimeIndex,
    actions: pd.DataFrame | None = None,
) -> dict[str, Any] | None:
    if not config.benchmark:
        return None
    if config.benchmark not in close.columns:
        return {"symbol": config.benchmark, "warning": "benchmark not in price panel"}
    series = close.loc[sessions, config.benchmark].astype(float)
    if series.isna().any() or (series <= 0).any():
        return {"symbol": config.benchmark, "warning": "benchmark has missing or non-positive prices"}
    benchmark_actions = (
        actions[actions["symbol"].astype(str) == str(config.benchmark)]
        if actions is not None and not actions.empty else None
    )
    applicable = None
    if benchmark_actions is not None and not benchmark_actions.empty:
        in_window = benchmark_actions[benchmark_actions["ex_date"] >= sessions[0]]
        if not in_window.empty:
            applicable = _schedule_actions(in_window, pd.DatetimeIndex(sessions))
            applicable = applicable[applicable["session"].notna()]
    if applicable is not None and not applicable.empty:
        total = build_total_return(
            series.to_frame(name=str(config.benchmark)), applicable
        )[config.benchmark]
        basis = "total_return"
    else:
        total = series
        basis = "raw_close_price"
    curve = total / float(total.iloc[0]) * config.initial_cash
    price_curve = series / float(series.iloc[0]) * config.initial_cash
    return {
        "symbol": config.benchmark,
        "return_basis": basis,
        **_curve_metrics(curve, config.risk_free, initial_value=config.initial_cash),
        "price_return": {
            "return_basis": "raw_close_price",
            **_curve_metrics(price_curve, config.risk_free, initial_value=config.initial_cash),
        },
    }


def write_backtest_outputs(directory: str | Path, config: BacktestConfig, result: BacktestResult) -> Path:
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    equity_frame = pd.DataFrame({
        "date": result.equity.index.strftime("%Y-%m-%d"),
        "equity": result.equity.round(2).values,
    })
    peaks = result.equity.cummax().clip(lower=config.initial_cash)
    equity_frame["drawdown"] = (result.equity / peaks - 1.0).round(6).values
    equity_frame.to_csv(out / "equity.csv", index=False)
    result.weights.to_csv(out / "weights.csv")
    result.trades.to_csv(out / "trades.csv", index=False)
    result.attribution.to_csv(out / "attribution.csv")
    summary = {
        "schema_version": SCHEMA_VERSION,
        "config_hash": config.config_hash,
        "data_fingerprint": result.fingerprint,
        "period": {"start": config.start.strftime("%Y-%m-%d"), "end": config.end.strftime("%Y-%m-%d")},
        "execution_mode": config.schedule.execute,
        "universe": list(config.universe),
        "preset": config.preset,
        "attribution": result.attribution.to_dict(orient="index"),
        "initial_cash": config.initial_cash,
        "cash_yield": config.cash_yield,
        "risk_free": config.risk_free,
        "strategy": {
            "type": config.strategy.type,
            "bond": config.strategy.bond,
            "target_vol": config.strategy.target_vol,
            "bond_step": config.strategy.bond_step,
            "lookback": config.strategy.lookback,
            "max_weight": config.strategy.max_weight,
            "target_cash_weight": config.strategy.target_cash_weight,
            "min_cash_ratio": config.strategy.min_cash_ratio,
        },
        "costs": {"bps": config.fees.bps, "min": config.fees.minimum, "slippage_bps": config.slippage_bps},
        "metrics": result.metrics,
        "benchmark": result.benchmark,
        "final_state": result.final_state,
        "warnings": result.warnings,
    }
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out / "report.md").write_text(render_backtest_report(summary), encoding="utf-8")
    return out


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def render_backtest_report(summary: dict[str, Any]) -> str:
    metrics = summary["metrics"]
    lines = [
        f"# IVW 回测报告 · {summary['period']['start']} → {summary['period']['end']}",
        "",
        f"- 策略预设：{summary['preset'] or '直接使用回测配置'}",
        f"- 资产池：{', '.join(summary['universe'])}",
        (
            "- 成交时点：信号日收盘（研究口径，假设按同一收盘价成交，不可直接执行）"
            if summary.get("execution_mode") == "close"
            else (
                "- 成交时点：信号日次一交易日收盘（默认可执行口径）"
                if summary.get("execution_mode") == "next_close"
                else "- 成交时点：信号日次一交易日开盘（可执行口径）"
            )
        ),
        (
            f"- 策略：{summary['strategy']['type']}，回看 {summary['strategy']['lookback']} 日，"
            f"单资产上限 {_pct(summary['strategy']['max_weight'])}，"
            f"目标现金 {_pct(summary['strategy']['target_cash_weight'])}"
        ),
        (
            f"- 成本：{summary['costs']['bps']} bps / 最低 {summary['costs']['min']:.0f} 元，"
            f"滑点 {summary['costs']['slippage_bps']} bps"
        ),
        f"- 期初 {summary['initial_cash']:,.0f} → 期末 {metrics['final_equity']:,.0f}",
        f"- 现金年收益假设 {_pct(summary['cash_yield'])}｜夏普无风险利率 {_pct(summary['risk_free'])}",
        f"- 数据指纹：`{summary['data_fingerprint']}`｜配置指纹：`{summary['config_hash']}`",
        "",
        "## 核心指标",
        "",
        "| 指标 | 数值 |",
        "|---|---:|",
        f"| 累计收益 | {_pct(metrics['total_return'])} |",
        f"| 年化收益 (CAGR) | {_pct(metrics['cagr'])} |",
        f"| 夏普比率 | {metrics['sharpe']:.3f} |",
        f"| 最大回撤 | {_pct(metrics['max_drawdown'])} |",
        f"| 年化波动 | {_pct(metrics['annual_volatility'])} |",
        f"| 年换手 | {_pct(metrics['annual_turnover'])} |",
        f"| 平均风险资产暴露 | {_pct(metrics['average_risky_exposure'])} |",
        f"| 成交笔数 | {metrics['trades']} |",
        "",
    ]
    v4 = metrics["scorecard_v4"]
    lines.append("## 表现评分 v4")
    if v4["total"] is None:
        lines.extend(["", "不足 756 期，暂不评分。"])
    else:
        lines.extend(["", f"v4：{v4['total']:.2f}/100。"])
    lines.extend(["", "| 维度 | 表现 | v4 得分 |", "|---|---:|---:|"])
    for key, label in [
        ("cagr", "年化收益"), ("sharpe", "夏普"), ("max_drawdown", "最大回撤"),
        ("es_1", "最差 1% 日均收益"), ("worst_year", "最差滚动一年"),
        ("worst_three_year_cagr", "最差滚动三年年化"),
        ("longest_underwater", "最长低于前高（交易日，含未恢复）"),
        ("annual_turnover", "年换手"), ("execution_drag", "额外执行成本估算（年化）"),
    ]:
        value = v4["values"].get(key)
        if value is not None:
            if key == "sharpe":
                text = f"{value:.3f}"
            elif key == "longest_underwater":
                text = f"{int(value)} 日"
            else:
                text = _pct(value)
            points = v4["points"].get(key)
            lines.append(f"| {label} | {text} | {f'{points:.2f}' if points is not None else '—'} |")
    lines.extend(["", "额外执行成本按同换手、同笔数，10 万元账户每笔另加 5 元和单边 10 bp 估算，未从净值扣除。"])
    lines.extend(["", "## 收益与风险归因", "", "| 标的 | 平均仓位 | 净损益 | 累计收益贡献 | 方差贡献 |",
                  "|---|---:|---:|---:|---:|"])
    for symbol, a in summary["attribution"].items():
        lines.append(f"| {symbol} | {_pct(a['average_weight'])} | {a['pnl']:,.2f} | "
                     f"{_pct(a['return_contribution'])} | {_pct(a['risk_share'])} |")
    lines.extend(["", "## 年度收益", "", "| 年份 | 收益 |", "|---|---:|"])
    for row in metrics["annual_returns"]:
        lines.append(f"| {row['year']} | {_pct(row['return'])} |")
    benchmark = summary.get("benchmark")
    if benchmark:
        lines.extend(["", "## 基准对比", ""])
        if "warning" in benchmark:
            lines.append(f"- {benchmark['symbol']}：{benchmark['warning']}")
        else:
            lines.extend([
                f"| 指标 | 策略 | {benchmark['symbol']} |",
                "|---|---:|---:|",
                f"| 年化收益 | {_pct(metrics['cagr'])} | {_pct(benchmark['cagr'])} |",
                f"| 夏普比率 | {metrics['sharpe']:.3f} | {benchmark['sharpe']:.3f} |",
                f"| 最大回撤 | {_pct(metrics['max_drawdown'])} | {_pct(benchmark['max_drawdown'])} |",
            ])
            if benchmark.get("price_return"):
                basis = benchmark.get("return_basis", "")
                if basis == "total_return":
                    label = "基准口径：total_return（含分红与拆分）"
                else:
                    label = "基准口径：raw_close_price（区间内无基准公司行动记录，按原始收盘价计算）"
                lines.append(
                    f"- {label}；原始收盘价格年化 "
                    f"{_pct(benchmark['price_return']['cagr'])}。"
                )
    final = summary["final_state"]
    lines.extend([
        "",
        "## 期末状态与恒等式",
        "",
        f"- 现金 {final['cash']:,.2f}｜持仓 {final['positions'] or '空'}",
        (
            f"- 已实现 {final['realized_pnl']:,.2f}｜浮盈 {final['unrealized_pnl']:,.2f}｜"
            f"分红 {final['dividends']:,.2f}｜费用 {final['fees']:,.2f}"
        ),
        (
            f"- 校验：期初 + 已实现 + 浮盈 + 分红 + 现金收益（{final['cash_interest']:,.2f}） = "
            f"{summary['initial_cash'] + final['realized_pnl'] + final['unrealized_pnl'] + final['dividends'] + final['cash_interest']:,.2f}"
            f"（期末权益 {final['equity']:,.2f}；费用已计入成本与已实现）"
        ),
    ])
    if summary["warnings"]:
        lines.extend(["", "## 警告", ""])
        lines.extend(f"- {warning}" for warning in summary["warnings"])
    lines.extend([
        "",
        "## 输出",
        "",
        "`summary.json` / `equity.csv` / `weights.csv` / `trades.csv` / `attribution.csv` / `report.md`",
        "",
        "> 年换手 = 总成交额 / 平均权益 / 年数，包含首次建仓。",
        "> 回测是研究估算，不是可投资业绩。数据缺失时 fail-closed，不做前向填充。",
    ])
    return "\n".join(lines) + "\n"
