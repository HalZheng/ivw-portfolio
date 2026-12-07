"""Shared plan-generation service."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .calendar import as_timestamp
from .config import AccountConfig, SystemConfig, load_account
from .data import data_hash, load_actions, load_panel
from .errors import fail
from .holdings import Holdings, holdings_hash, holdings_path, load_holdings
from .market import load_snapshot, read_actions, read_bars
from .planner import build_plan, load_plan, write_plan
from .strategy import compute_targets


@dataclass(frozen=True)
class MarketSource:
    panel: pd.DataFrame
    actions: pd.DataFrame
    fingerprint: str


@dataclass(frozen=True)
class PlanBundle:
    account: AccountConfig
    system: SystemConfig
    plan: dict
    plan_dir: Path
    holdings: Holdings


def load_market_source(
    root: Path,
    system: SystemConfig,
    account: AccountConfig,
    source: str,
    as_of: pd.Timestamp,
) -> MarketSource:
    if source == "fixture":
        panel_path = root / system.panel
        return MarketSource(
            panel=load_panel(panel_path),
            actions=load_actions(root / system.actions),
            fingerprint=data_hash(panel_path),
        )
    if source == "snapshot":
        panel, actions, meta = load_snapshot(root / system.snapshot_dir)
        missing = [symbol for symbol in account.universe if symbol not in panel.columns]
        if missing:
            fail("DATA_MISSING", f"snapshot missing symbols: {', '.join(missing)}")
        return MarketSource(panel=panel, actions=actions, fingerprint=str(meta["snapshot_id"]))
    if source == "db":
        db_path = root / system.db
        panel = read_bars(db_path, account.universe, end=as_of)
        missing = [symbol for symbol in account.universe if symbol not in panel.columns]
        if missing:
            fail("DATA_MISSING", f"database missing symbols: {', '.join(missing)}")
        actions = read_actions(db_path, account.universe)
        fingerprint = hashlib.sha256(panel.tail(60).to_csv().encode("utf-8")).hexdigest()[:16]
        return MarketSource(panel=panel, actions=actions, fingerprint=fingerprint)
    fail("CONFIG_INVALID", f"unknown data source: {source}")


def build_account_plan(
    root: Path,
    account_id: str,
    as_of: str | pd.Timestamp,
    *,
    source: str = "fixture",
    force: bool = False,
) -> PlanBundle:
    account, system, _ = load_account(root, account_id)
    stamp = as_timestamp(as_of)
    market = load_market_source(root, system, account, source, stamp)
    target = compute_targets(account, market.panel, market.actions, stamp)
    holdings = load_holdings(holdings_path(root, account_id))
    if holdings.as_of > target.signal_date:
        fail(
            "HOLDINGS_AFTER_SIGNAL",
            f"holdings snapshot {holdings.as_of.date()} is after signal date {target.signal_date.date()}",
        )
    prices = market.panel.loc[target.signal_date]
    current_holdings_hash = holdings_hash(holdings)
    plan = build_plan(
        account,
        holdings,
        prices,
        target.weights,
        target.signal_date,
        target.effective_date,
        data_hash=market.fingerprint,
        holdings_hash=current_holdings_hash,
        source=source,
    )
    plan_dir = root / "accounts" / account_id / "plans" / target.signal_date.strftime("%Y-%m-%d")
    if plan_dir.exists() and not force:
        existing = load_plan(plan_dir)
        unchanged = (
            existing.get("holdings_hash") == current_holdings_hash
            and existing.get("config_hash") == account.config_hash
            and existing.get("data_hash") == market.fingerprint
        )
        if unchanged:
            return PlanBundle(account, system, existing, plan_dir, holdings)
        fail(
            "PLAN_STALE",
            "an existing plan was generated from different holdings/config/data; rerun with --force",
        )
    write_plan(plan_dir, plan, account)
    return PlanBundle(account, system, plan, plan_dir, holdings)
