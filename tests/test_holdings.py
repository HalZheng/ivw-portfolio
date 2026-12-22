"""Latest holdings snapshot validation and persistence."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import pandas as pd
import pytest

from ivw.errors import InvVolError
from ivw.holdings import (
    holdings_hash,
    load_holdings,
    make_holdings,
    parse_positions,
    replace_holdings,
    save_holdings,
    weights_at,
)


def test_make_holdings_normalizes_and_omits_zero_positions():
    holdings = make_holdings("2026-11-30", 100_000.126, {"510300": 1000, "510500": 0})

    assert holdings.as_of == pd.Timestamp("2026-11-30")
    assert holdings.cash == pytest.approx(100_000.13)
    assert holdings.positions == {"510300": 1000}


@pytest.mark.parametrize(
    ("cash", "positions", "code"),
    [
        (-1, {}, "HOLDINGS_INVALID"),
        (float("nan"), {}, "HOLDINGS_INVALID"),
        (1, {"51030$": 100}, "HOLDINGS_INVALID"),
        (1, {"510300": -100}, "HOLDINGS_INVALID"),
        (1, {"510300": 1.5}, "HOLDINGS_INVALID"),
    ],
)
def test_make_holdings_rejects_invalid_state(cash, positions, code):
    with pytest.raises(InvVolError) as error:
        make_holdings("2026-11-30", cash, positions)
    assert error.value.code == code


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "accounts" / "demo" / "holdings.json"
    holdings = make_holdings("2026-11-30", 123_456.78, {"510300": 500})

    save_holdings(path, holdings)
    loaded = load_holdings(path)

    assert loaded.as_of == holdings.as_of
    assert loaded.cash == holdings.cash
    assert loaded.positions == holdings.positions
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == "1.0"


def test_holdings_lock_rejects_live_owner_and_recovers_stale_lock(tmp_path):
    path = tmp_path / "holdings.json"
    holdings = make_holdings("2026-11-30", 100, {"510300": 100})
    lock = path.with_name(".holdings.lock")
    lock.write_text(json.dumps({
        "pid": os.getpid(),
        "created_at": datetime.now().astimezone().isoformat(),
    }), encoding="utf-8")

    with pytest.raises(InvVolError) as error:
        save_holdings(path, holdings)
    assert error.value.code == "HOLDINGS_BUSY"

    lock.write_text(json.dumps({
        "pid": 999999,
        "created_at": (datetime.now().astimezone() - timedelta(hours=1)).isoformat(),
    }), encoding="utf-8")
    save_holdings(path, holdings)
    assert load_holdings(path).cash == pytest.approx(100)
    assert not lock.exists()


def test_missing_and_invalid_snapshot_fail(tmp_path):
    with pytest.raises(InvVolError) as missing:
        load_holdings(tmp_path / "missing.json")
    assert missing.value.code == "HOLDINGS_MISSING"

    path = tmp_path / "invalid.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(InvVolError) as invalid:
        load_holdings(path)
    assert invalid.value.code == "HOLDINGS_INVALID"


def test_parse_positions_requires_complete_code_share_pairs():
    assert parse_positions(["510300=100", "510500=200"]) == {"510300": 100, "510500": 200}
    with pytest.raises(InvVolError) as error:
        parse_positions(["510300:100"])
    assert error.value.code == "HOLDINGS_INVALID"
    with pytest.raises(InvVolError) as duplicate:
        parse_positions(["510300=100", "510300=200"])
    assert duplicate.value.code == "HOLDINGS_INVALID"


def test_replace_holdings_overwrites_previous_snapshot(tmp_path):
    path = tmp_path / "holdings.json"
    replace_holdings(path, as_of="2026-10-30", cash=100, positions={"510300": 100})
    replaced = replace_holdings(path, as_of="2026-11-30", cash=50, positions={"510500": 200})

    assert replaced.positions == {"510500": 200}
    assert load_holdings(path).cash == pytest.approx(50)


def test_hash_ignores_update_metadata():
    first = make_holdings("2026-11-30", 100, {"510300": 100}, updated_at="a", notes="x")
    second = make_holdings("2026-11-30", 100, {"510300": 100}, updated_at="b", notes="y")

    assert holdings_hash(first) == holdings_hash(second)
    changed = make_holdings("2026-11-30", 101, {"510300": 100})
    assert holdings_hash(changed) != holdings_hash(first)


def test_weights_at_uses_cash_and_latest_shares():
    holdings = make_holdings("2026-11-30", 100, {"510300": 10})
    prices = pd.Series({"510300": 9.0, "510500": 20.0})

    weights = weights_at(holdings, prices, ("510300", "510500"))

    assert weights == pytest.approx({"510300": 0.473684, "510500": 0.0, "CASH": 0.526316}, abs=1e-6)
