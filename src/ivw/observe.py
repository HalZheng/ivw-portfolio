"""Append-only forward observations from verified local snapshots."""

import json
import os
import re
import shutil
import uuid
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
from .fsutil import atomic_write_text
from .strategy import portfolio_targets

FEATURED = (
    "guard-4-515450-erp", "guard-4-515450", "guard-4", "guard-nasdaq-4", "guard-cash-4", "classic-4", "defensive-5",
    "fusion-4", "shrink-4", "tail-4",
)
COMPARISONS = ("guard-4-515450-erp-all", "adaptive-4", "balanced-5", "guard-soe-4")
CANDIDATES = FEATURED + COMPARISONS
MANIFEST_RELPATH = Path("docs") / "forward-manifest.json"


def _archive_input(source: Path, dest: Path, objects: Path) -> str:
    """Store snapshot inputs once in a content-addressed object store.

    Records keep the same ``inputs/`` layout; identical files (for example the
    same empty ``actions.csv`` across months and presets) are hard-linked to a
    single object instead of being copied again.
    """
    digest = sha256_file(source)
    object_path = objects / digest
    if not object_path.exists():
        objects.mkdir(parents=True, exist_ok=True)
        temporary = objects / f".{digest}.{uuid.uuid4().hex}.tmp"
        try:
            shutil.copyfile(source, temporary)
            os.replace(temporary, object_path)
        finally:
            temporary.unlink(missing_ok=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    try:
        os.link(object_path, dest)
    except OSError:
        shutil.copyfile(object_path, dest)
    return digest


def _load_manifest(root: Path) -> dict:
    path = Path(root) / MANIFEST_RELPATH
    if not path.exists():
        return {"schema_version": "1.0", "records": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail("OBSERVATION_CONFLICT", f"forward manifest is unreadable: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        fail("OBSERVATION_CONFLICT", "forward manifest has an invalid structure")
    return data


def _sync_default_preset_count(root: Path, preset: str, count: int) -> None:
    """Keep docs/default-preset.json's observation count in step with the manifest.

    ``test_default_preset.py`` compares the committed count with the manifest;
    updating it here prevents a normal ``ivw observe`` run from turning the test
    suite red.  Only the numeric field is rewritten so the file's formatting and
    prose stay untouched.
    """
    path = Path(root) / "docs" / "default-preset.json"
    if not path.exists():
        return
    try:
        decision = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(decision, dict) or decision.get("default_preset") != preset:
        return
    text = path.read_text(encoding="utf-8")
    updated, replaced = re.subn(
        r'("prospective_observations"\s*:\s*)\d+', rf"\g<1>{count}", text, count=1
    )
    if replaced and updated != text:
        atomic_write_text(path, updated)


def _update_manifest(root: Path, preset: str, date: str, record_path: Path) -> None:
    path = Path(root) / MANIFEST_RELPATH
    data = _load_manifest(root)
    record = json.loads(record_path.read_text(encoding="utf-8"))
    targets = record.get("targets")
    entry = {
        "preset": preset,
        "date": date,
        "record_hash": sha256_file(record_path),
        "previous_record_hash": record.get("previous"),
        "snapshot_id": record.get("snapshot"),
        "config_hash": record.get("config_hash"),
        "sha256": record.get("sha256"),
        "targets": (
            {symbol: round(float(value), 6) for symbol, value in sorted(targets.items())}
            if isinstance(targets, dict) else None
        ),
    }
    records = [item for item in data["records"]
               if not (item.get("preset") == preset and item.get("date") == date)]
    old = next((item for item in data["records"]
                if item.get("preset") == preset and item.get("date") == date), None)
    records.append(entry)
    records.sort(key=lambda item: (str(item.get("preset")), str(item.get("date"))))
    if data.get("records") == records and old is not None:
        _sync_default_preset_count(
            root, preset, sum(1 for item in records if item.get("preset") == preset)
        )
        return
    data["records"] = records
    data.setdefault("schema_version", "1.0")
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    _sync_default_preset_count(
        root, preset, sum(1 for item in records if item.get("preset") == preset)
    )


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
    objects = root / "out" / "forward" / ".objects"
    target = directory / str(day.date())
    month_end = anchor_session(day, "month", "last") == day
    previous = sorted(directory.glob("????-??-??"))
    if not previous and not month_end:
        fail("NOT_SIGNAL_DATE", "start forward tracking on a signal day")
    if previous and previous[-1] > target:
        fail("OBSERVATION_CONFLICT", "cannot insert an earlier observation")
    restart_gap: dict | None = None
    if previous:
        start_after = next_session(pd.Timestamp(previous[-1].name))
        due = anchor_session(start_after, "month", "last")
        if due < day:
            # A month-end was missed.  Never invent its targets, but do not lock
            # forward tracking forever either: start a fresh chain segment and
            # record which signal dates were skipped.
            missed: list[str] = []
            cursor = due
            while cursor < day:
                missed.append(str(cursor.date()))
                next_month = cursor.to_period("M").to_timestamp() + pd.offsets.MonthBegin(1)
                cursor = anchor_session(next_month, "month", "last")
            restart_gap = {"after": previous[-1].name, "missed_signals": missed}
    chain_start = 0
    for index, path in enumerate(previous):
        try:
            item = json.loads((path / "record.json").read_text(encoding="utf8"))
        except (OSError, json.JSONDecodeError):
            continue
        if index > 0 and item.get("previous") is None:
            chain_start = index
    current_chain = previous[chain_start:]

    with TemporaryDirectory(dir=directory) as temp:
        stage = Path(temp) / "record"
        inputs = stage / "inputs"
        inputs.mkdir(parents=True)
        for file in ("meta.json", "bars.csv", "actions.csv"):
            if not (source / file).is_file():
                fail("DATA_MISSING", f"snapshot missing {file}")
            _archive_input(source / file, inputs / file, objects)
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
        paths = [stage] if restart_gap else [*current_chain, stage]
        for path in paths:
            if path == stage:
                item = record
                item["previous"] = chain
                if restart_gap:
                    item["gap"] = restart_gap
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
                _update_manifest(root, preset, str(day.date()), target / "record.json")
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
        if signals and next_session(min(signals)) <= day:
            cfg = replace(config, start=next_session(min(signals)), end=day, end_latest=False)
            result = run_backtest(cfg, pd.concat(closes), pd.concat(opens), pd.concat(events),
                                  fingerprint, research_targets=signals.__getitem__)
            write_backtest_outputs(stage, cfg, result)
            record["equity"] = result.final_state["equity"]
        (stage / "record.json").write_text(json.dumps(record, indent=2, allow_nan=False), encoding="utf8")
        stage.rename(target)
    _update_manifest(root, preset, str(day.date()), target / "record.json")
    return record
