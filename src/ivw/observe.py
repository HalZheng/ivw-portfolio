"""Append-only forward observations from verified local snapshots."""

import json
import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from .backtest import (
    _snapshot_frames,
    load_backtest_config,
    run_backtest,
    with_preset,
    write_backtest_outputs,
)
from .calendar import anchor_session, next_session, require_session, sessions_between
from .config import PRESET_ALIASES, load_system
from .data import prepare_market_data, sha256_file
from .errors import fail
from .strategy import portfolio_targets

FEATURED = (
    "guard-4", "guard-nasdaq-4", "guard-cash-4", "classic-4", "defensive-5",
    "fusion-4", "shrink-4", "tail-4",
)
COMPARISONS = ("adaptive-4", "balanced-5", "guard-soe-4")
CANDIDATES = FEATURED + COMPARISONS


def observe(root: Path, preset: str, now: pd.Timestamp) -> dict:
    """One close per invocation. Do not invent a signal for a missed month."""
    if preset not in CANDIDATES and preset not in PRESET_ALIASES:
        fail("CONFIG_INVALID", "unknown observation preset")
    day = require_session(now)
    if now.hour < 15:
        fail("NOT_CLOSED", "observe after 15:00 Asia/Shanghai")
    base = load_backtest_config(root / "config/backtest.yaml", apply_preset=False)
    config = with_preset(base, root, preset)
    source = root / load_system(root).snapshot_dir
    if not (source / "meta.json").is_file():
        fail("DATA_MISSING", "create today's snapshot before observing")
    directory = root / "out" / "forward" / preset
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / str(day.date())
    month_end = anchor_session(day, "month", "last") == day
    previous = sorted(directory.glob("????-??-??"))
    if not previous and not month_end:
        fail("NOT_SIGNAL_DATE", "start forward tracking on a signal day")
    if previous and previous[-1] > target:
        fail("OBSERVATION_CONFLICT", "cannot insert an earlier observation")

    with TemporaryDirectory(dir=directory) as temp:
        stage = Path(temp) / "record"
        inputs = stage / "inputs"
        inputs.mkdir(parents=True)
        for file in ("meta.json", "bars.csv", "actions.csv"):
            if not (source / file).is_file():
                fail("DATA_MISSING", f"snapshot missing {file}")
            shutil.copyfile(source / file, inputs / file)
        meta = json.loads((inputs / "meta.json").read_text(encoding="utf8"))
        if not all(meta.get("sha256", {}).get(k) for k in ("bars", "actions")):
            fail("DATA_INVALID", "snapshot must have bar and action checksums")
        close, op, actions, fingerprint = _snapshot_frames(inputs)
        cols = list(config.universe)
        if (close.empty or close.index[-1] != day or meta.get("asof") != str(day.date())
                or not set(cols).issubset(close.columns)):
            fail("DATA_MISSING", "need today's complete snapshot with all preset symbols")
        if meta.get("dropped_sessions") or not close.index.equals(sessions_between(close.index[0], day)):
            fail("DATA_GAPS", "forward tracking needs a gap-free snapshot")
        record = {
            "date": str(day.date()), "recorded_at": now.isoformat(), "preset": preset,
            "config_hash": config.config_hash, "snapshot": fingerprint, "sha256": meta["sha256"],
            "targets": None,
        }
        if month_end:
            market = prepare_market_data(close[cols], actions, cols, day)
            record["targets"] = portfolio_targets(market, cols, day, config.strategy)[0]
        signals = {}
        closes, opens, events = [], [], []
        last = None
        chain = None
        for path in [*previous, stage]:
            if path == stage:
                item = record
                item["previous"] = chain
                prices, opening, act = close, op, actions
            else:
                ledger = path / "record.json"
                item = json.loads(ledger.read_text(encoding="utf8"))
                if item["previous"] != chain or item["date"] != path.name:
                    fail("OBSERVATION_CONFLICT", "observation history changed")
                chain = sha256_file(ledger)
                prices, opening, act, _ = _snapshot_frames(path / "inputs")
                for key in ("bars", "actions"):
                    if sha256_file(path / "inputs" / f"{key}.csv") != item["sha256"][key]:
                        fail("OBSERVATION_CONFLICT", "archived inputs changed")
            if item["config_hash"] != config.config_hash:
                fail("OBSERVATION_CONFLICT", "strategy or simulation assumptions changed")
            stamp = pd.Timestamp(item["date"])
            if path == target:
                if item["sha256"] != record["sha256"]:
                    fail("OBSERVATION_CONFLICT", "close already frozen with different data")
                return item
            start = next_session(last) if last is not None else stamp
            segment = prices.loc[start:stamp, cols]
            if not segment.index.equals(sessions_between(start, stamp)) or segment.isna().any().any():
                fail("DATA_GAPS", "missing observation prices")
            due = anchor_session(start, "month", "last")
            if due < stamp:
                fail("MISSED_SIGNAL", f"no frozen targets on {due.date()}")
            if item["targets"] is not None:
                signals[stamp] = item["targets"]
            closes.append(segment)
            opens.append(opening.loc[start:stamp, cols])
            events.append(act[act.ex_date.between(start, stamp)])
            last = stamp
        if previous:
            cfg = replace(config, start=next_session(min(signals)), end=day, end_latest=False)
            result = run_backtest(cfg, pd.concat(closes), pd.concat(opens), pd.concat(events),
                                  fingerprint, research_targets=signals.__getitem__)
            write_backtest_outputs(stage, cfg, result)
            record["equity"] = result.final_state["equity"]
        (stage / "record.json").write_text(json.dumps(record, indent=2, allow_nan=False), encoding="utf8")
        stage.rename(target)
    return record
