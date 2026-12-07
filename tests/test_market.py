"""Market helpers that do not need network access."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from helpers_db import database

from ivw.errors import InvVolError
from ivw.market import (
    check_data,
    create_schema,
    import_actions,
    load_snapshot,
    read_actions,
    read_bars,
    read_bars_long,
    write_snapshot,
)


def _db_with_bars(path: Path, prices: dict[str, list[float]], days: list[str]) -> Path:
    create_schema(path)
    with database(path) as connection:
        for symbol, values in prices.items():
            for day, price in zip(days, values, strict=True):
                connection.execute(
                    "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (symbol, day, price, price, price, price, 1_000, 1_000, "test", "now"),
                )
    return path


def test_import_actions_and_read_back(tmp_path):
    db_path = tmp_path / "market.db"
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-06,0.5,,seed\n",
        encoding="utf-8",
    )
    assert import_actions(db_path, seed) == 1
    assert import_actions(db_path, seed) == 1  # idempotent upsert
    actions = read_actions(db_path, ["A"])
    assert len(actions) == 1
    assert float(actions.iloc[0]["cash_per_share"]) == pytest.approx(0.5)
    assert import_actions(db_path, tmp_path / "missing.csv") == 0


def test_read_bars_long_and_wide(tmp_path):
    days = ["2026-01-05", "2026-01-06"]
    db_path = _db_with_bars(tmp_path / "market.db", {"A": [10.0, 11.0], "B": [20.0, 21.0]}, days)
    long = read_bars_long(db_path, ["A", "B"])
    assert len(long) == 4
    panel = read_bars(db_path, ["A", "B"])
    assert list(panel.columns) == ["A", "B"]
    assert panel.loc[pd.Timestamp("2026-01-06"), "A"] == pytest.approx(11.0)


def test_snapshot_round_trip_and_dropped_sessions(tmp_path):
    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    db_path = _db_with_bars(
        tmp_path / "market.db",
        {"A": [10.0, None, 12.0], "B": [20.0, 21.0, 22.0]},
        days,
    )
    with database(db_path) as connection:
        connection.execute(
            "UPDATE bars SET close=NULL, open=NULL WHERE symbol='A' AND date='2026-01-06'"
        )
    with pytest.raises(InvVolError) as error:
        write_snapshot(db_path, tmp_path / "snap", ["A", "B"], "2026-01-07", sessions=10)
    assert error.value.code == "DATA_GAPS"

    meta = write_snapshot(
        db_path,
        tmp_path / "snap",
        ["A", "B"],
        "2026-01-07",
        sessions=10,
        allow_missing=True,
    )
    assert meta["sessions"] == 2
    assert meta["dropped_sessions"] == ["2026-01-06"]
    panel, _, loaded_meta = load_snapshot(tmp_path / "snap")
    assert len(panel) == 2
    assert loaded_meta["snapshot_id"] == meta["snapshot_id"]
    assert (tmp_path / "snap" / "meta.json").exists()

    bars_path = tmp_path / "snap" / "bars.csv"
    bars_path.write_text(bars_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(InvVolError) as error:
        load_snapshot(tmp_path / "snap")
    assert error.value.code == "DATA_FINGERPRINT_MISMATCH"


def test_check_data_ok_and_missing_signal(tmp_path):
    days = ["2026-01-05", "2026-01-06"]
    db_path = _db_with_bars(tmp_path / "market.db", {"A": [10.0, 11.0]}, days)
    checks = check_data(db_path, ["A"], "2026-01-06")
    assert all(item["level"] != "ERROR" for item in checks)

    checks = check_data(db_path, ["A"], "2026-01-08")
    assert any(item["code"] == "DATA_MISSING_SIGNAL" for item in checks)


def test_check_data_flags_empty_action_seed(tmp_path):
    days = ["2026-01-05", "2026-01-06"]
    db_path = _db_with_bars(tmp_path / "market.db", {"A": [10.0, 11.0]}, days)
    seed = tmp_path / "seed.csv"
    seed.write_text("symbol,event_type,ex_date,cash_per_share,ratio,source\n", encoding="utf-8")

    checks = check_data(db_path, ["A"], "2026-01-06", seed_actions=seed)

    assert any(item["code"] == "ACTIONS_SEED_EMPTY" and item["level"] == "WARN" for item in checks)


def test_check_data_missing_db(tmp_path):
    checks = check_data(tmp_path / "missing.db", ["A"], "2026-01-06")
    assert checks[0]["level"] == "ERROR"
    assert checks[0]["code"] == "DATA_MISSING"
