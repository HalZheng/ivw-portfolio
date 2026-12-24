"""Orchestration for the two layers: strategy signals and personal plans."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .calendar import as_timestamp, effective_date, latest_signal_date, signal_date
from .config import (
    AccountConfig,
    StrategySpec,
    SystemConfig,
    load_account,
    load_strategy_spec,
    load_system,
)
from .data import load_actions, load_panel, market_fingerprint
from .errors import SYNTHETIC_DATA_WARNING, InvVolError, fail
from .rebalance import rebalance
from .holdings import Holdings, held_assets, holdings_hash, holdings_path, load_holdings
from .market import load_snapshot, read_actions, read_bars
from .planner import build_plan, load_plan, write_plan
from .signal import (
    STRATEGY_ALGORITHM_VERSION,
    Signal,
    build_signal,
    load_signal,
    signal_dir,
    verify_signal,
    write_signal,
)
from .valuation import load_quotes, value_portfolio


@dataclass(frozen=True)
class MarketSource:
    panel: pd.DataFrame
    actions: pd.DataFrame
    fingerprint: str


@dataclass(frozen=True)
class SignalBundle:
    spec: StrategySpec
    system: SystemConfig
    signal: Signal
    signal_dir: Path
    actions: pd.DataFrame


@dataclass(frozen=True)
class PlanBundle:
    account: AccountConfig
    system: SystemConfig
    plan: dict
    plan_dir: Path
    holdings: Holdings
    signal: Signal
    signal_dir: Path


def load_market_source(
    root: Path,
    system: SystemConfig,
    universe: tuple[str, ...] | list[str],
    source: str,
    as_of: pd.Timestamp,
) -> MarketSource:
    symbols = list(universe)
    if source == "fixture":
        panel_path = root / system.panel
        panel = load_panel(panel_path)
        actions = load_actions(root / system.actions)
        return MarketSource(
            panel=panel,
            actions=actions,
            fingerprint=market_fingerprint(panel, actions, as_of, symbols),
        )
    if source == "snapshot":
        panel, actions, meta = load_snapshot(root / system.snapshot_dir)
        missing = [symbol for symbol in symbols if symbol not in panel.columns]
        if missing:
            fail("DATA_MISSING", f"snapshot missing symbols: {', '.join(missing)}")
        return MarketSource(
            panel=panel,
            actions=actions,
            fingerprint=market_fingerprint(panel, actions, as_of, symbols),
        )
    if source == "db":
        db_path = root / system.db
        panel = read_bars(db_path, symbols, end=as_of)
        missing = [symbol for symbol in symbols
                   if symbol not in panel.columns or panel[symbol].dropna().empty]
        if missing:
            fail("DATA_MISSING", f"database missing symbols: {', '.join(missing)}")
        actions = read_actions(db_path, symbols)
        fingerprint = market_fingerprint(panel, actions, as_of, symbols)
        return MarketSource(panel=panel, actions=actions, fingerprint=fingerprint)
    fail("CONFIG_INVALID", f"unknown data source: {source}")


def resolve_signal(
    root: Path,
    spec: StrategySpec,
    system: SystemConfig,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> SignalBundle:
    """Return the signal for ``as_of``, reusing a matching artifact on disk.

    The signal layer reads market data only, from the strategy config's
    ``data_source`` unless ``source`` overrides it.  An existing artifact is
    reused when strategy and data fingerprints match; otherwise it is rebuilt,
    because a signal is fully determined by those two inputs.
    """
    stamp = as_timestamp(as_of)
    selected = source or spec.data_source
    day = signal_date(spec.schedule, stamp)
    market = load_market_source(root, system, spec.universe, selected, day)
    directory = signal_dir(root, spec, selected, day)
    if directory.exists() and not force:
        try:
            existing = load_signal(directory)
            verify_signal(existing)
        except InvVolError:
            existing = None
        if (
            existing is not None
            and existing.preset == spec.preset
            and existing.strategy_hash == spec.strategy_hash
            and existing.signal_date == day
            and existing.effective_date == effective_date(spec.schedule, day)
            and existing.data_hash == market.fingerprint
            and existing.source == selected
            and existing.algorithm_version == STRATEGY_ALGORITHM_VERSION
        ):
            return SignalBundle(spec, system, existing, directory, market.actions)
    signal = build_signal(
        spec,
        market.panel.loc[:stamp],
        market.actions,
        stamp,
        source=selected,
        data_hash=market.fingerprint,
    )
    write_signal(directory, signal)
    return SignalBundle(spec, system, signal, directory, market.actions)


def build_strategy_signal(
    root: Path,
    preset: str,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> SignalBundle:
    """Build a signal from one strategy config, without any account or holdings."""
    system = load_system(root)
    spec = load_strategy_spec(root, preset)
    return resolve_signal(root, spec, system, as_of, source=source, force=force)


def account_gap(root, account_id, as_of, *, source=None, change=0., mode="both"):
    account, system, _ = load_account(root, account_id)
    stamp = as_timestamp(as_of)
    path = holdings_path(root, account_id)
    holdings = load_holdings(path)
    selected = source or account.data_source
    outside = sorted(held_assets(holdings) - set(account.universe))
    market = load_market_source(root, system, [*account.universe, *outside], selected, stamp)
    view = value_portfolio(holdings, account.universe, market.panel, stamp,
                           market.actions, load_quotes(path.parent), source=selected, allow_empty=change > 0)
    signal_day = latest_signal_date(account.schedule, view["market_date"])
    signal_source = source or account.spec.data_source
    directory = signal_dir(root, account.spec, signal_source, signal_day)
    signal = None
    if (directory / "signal.json").exists():
        try:
            candidate = load_signal(directory)
            verify_signal(candidate)
        except InvVolError:
            candidate = None
        expected_data_hash = market_fingerprint(
            market.panel, market.actions, signal_day, account.spec.universe
        )
        if (
            candidate is not None
            and candidate.preset == account.spec.preset
            and candidate.strategy_hash == account.spec.strategy_hash
            and candidate.source == signal_source
            and candidate.signal_date == signal_day
            and candidate.effective_date == effective_date(account.schedule, signal_day)
            and candidate.data_hash == expected_data_hash
            and candidate.algorithm_version == STRATEGY_ALGORITHM_VERSION
        ):
            signal = candidate
    if signal is None:
        signal = resolve_signal(root, account.spec, system, signal_day, source=signal_source).signal
    targets = {**signal.targets, **{symbol: 0.0 for symbol in view.get("outside", [])}}
    result = rebalance(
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
        change=change,
        direction=mode,
        include_buy_now=True,
    )
    result.update(account=account_id, signal_date=str(signal_day.date()), signal_hash=signal.signal_hash,
                  as_of=str(stamp.date()), valuation=view, holdings_hash=holdings_hash(holdings),
                  signal_source=signal.source, valuation_source=selected)
    if "fixture" in (signal.source, selected):
        result["warnings"].append(SYNTHETIC_DATA_WARNING)
    return result


def _valued_plan(root: Path, account: AccountConfig, holdings: Holdings, signal: Signal,
                 actions: pd.DataFrame, system: SystemConfig) -> dict:
    day = signal.signal_date
    if holdings.as_of > day:
        fail(
            "HOLDINGS_AFTER_SIGNAL",
            f"holdings snapshot {holdings.as_of.date()} is after signal date "
            f"{day.date()}; use gap for current holdings, or plan for a later signal date",
        )
    outside = sorted(held_assets(holdings) - set(account.universe))
    frozen_prices = dict(signal.prices)
    valuation_actions = actions
    if outside:
        try:
            market = load_market_source(root, system, [*account.universe, *outside],
                                        signal.source, day)
        except InvVolError as exc:
            hint = "；请先同步并用 --account 生成包含当前持仓的快照" if exc.code == "DATA_MISSING" else ""
            fail(exc.code, f"资产池外持仓 {', '.join(outside)} 的行情不可用：{exc.message}{hint}")
        for symbol in outside:
            if (symbol not in market.panel.columns or day not in market.panel.index
                    or pd.isna(market.panel.at[day, symbol])):
                fail("DATA_MISSING_SIGNAL", f"signal-day close missing for held symbol {symbol}")
            frozen_prices[symbol] = float(market.panel.at[day, symbol])
        valuation_actions = market.actions
    # Monthly planning uses frozen signal prices, including for the ETF proxy.
    frozen = pd.DataFrame([frozen_prices], index=[day])
    quotes = load_quotes(holdings_path(root, account.id).parent)
    view = value_portfolio(holdings, account.universe, frozen, day, valuation_actions, quotes,
                           source=signal.source, require_fresh=True)
    return build_plan(account, holdings, signal, holdings_hash=holdings_hash(holdings), view=view)


def validate_execution_plan(root: Path, account: AccountConfig, system: SystemConfig,
                            holdings: Holdings, plan: dict, *, source: str) -> None:
    """Recheck signal-day inputs without rewriting the published signal or plan."""
    if plan.get("holdings_hash") != holdings_hash(holdings):
        fail("PLAN_STALE", "持仓快照已变化")
    if (plan.get("execution_hash") != account.execution_hash
            or plan.get("strategy_hash") != account.spec.strategy_hash or plan.get("source") != source):
        fail("PLAN_STALE", "策略、信号源或个人执行配置已变化")
    day = as_timestamp(plan["signal_date"])
    market = load_market_source(root, system, account.universe, source, day)
    # Recompute from signal-day inputs only: later closes or actions do not
    # change the fingerprint, while edits through the signal date still do.
    signal = build_signal(account.spec, market.panel.loc[:day], market.actions, day,
                          source=source, data_hash=market.fingerprint)
    candidate = _valued_plan(root, account, holdings, signal, market.actions, system)
    if candidate["plan_hash"] != plan["plan_hash"]:
        fail("PLAN_STALE", "信号日行情、产品报价、估值或计划内容已变化")


def build_account_plan(
    root: Path,
    account_id: str,
    as_of: str | pd.Timestamp,
    *,
    source: str | None = None,
    force: bool = False,
) -> PlanBundle:
    """Turn the account's strategy signal plus its holdings into orders.

    The signal comes from the strategy config the account is bound to, so the
    account's own ``data_source`` never changes the target weights it receives.
    """
    account, system, _ = load_account(root, account_id)
    stamp = as_timestamp(as_of)
    signal_bundle = resolve_signal(
        root, account.spec, system, stamp, source=source, force=force
    )
    signal = signal_bundle.signal
    holdings = load_holdings(holdings_path(root, account_id))
    plan = _valued_plan(root, account, holdings, signal, signal_bundle.actions, system)
    plan_dir = root / "accounts" / account_id / "plans" / signal.signal_date.strftime("%Y-%m-%d")
    if plan_dir.exists() and not force:
        existing = load_plan(plan_dir)
        unchanged = (
            existing.get("holdings_hash") == plan["holdings_hash"]
            and existing.get("signal_hash") == signal.signal_hash
            and existing.get("execution_hash") == account.execution_hash
            and existing.get("plan_hash") == plan["plan_hash"]
        )
        if unchanged:
            return PlanBundle(
                account, system, existing, plan_dir, holdings, signal, signal_bundle.signal_dir
            )
        fail(
            "PLAN_STALE",
            "an existing plan was generated from different holdings, signal, execution settings or "
            "valuation; rerun `ivw plan --account "
            f"{account_id} --as-of {signal.signal_date.strftime('%Y-%m-%d')} --force`",
        )
    write_plan(plan_dir, plan, account)
    return PlanBundle(account, system, plan, plan_dir, holdings, signal, signal_bundle.signal_dir)
