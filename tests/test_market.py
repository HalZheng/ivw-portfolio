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


def test_read_paths_do_not_create_empty_db(tmp_path):
    db_path = tmp_path / "market.db"
    checks = check_data(db_path, ["A"], "2026-01-06")
    assert checks[0]["code"] == "DATA_MISSING"
    assert not db_path.exists()
    with pytest.raises(InvVolError, match="DATA_MISSING"):
        read_bars(db_path, ["A"])
    with pytest.raises(InvVolError, match="DATA_MISSING"):
        read_actions(db_path, ["A"])
    assert not db_path.exists()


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


def test_rolling_snapshot_keeps_earliest_rows_and_fingerprint(tmp_path):
    days = [day.strftime("%Y-%m-%d") for day in pd.bdate_range("2026-01-05", periods=30)]
    db_path = _db_with_bars(
        tmp_path / "market.db",
        {
            "A": [round(10.0 + 0.1 * index, 4) for index in range(30)],
            "B": [round(20.0 + 0.2 * index, 4) for index in range(30)],
        },
        days,
    )
    snap = tmp_path / "snap"

    first = write_snapshot(db_path, snap, ["A", "B"], days[24], sessions=20)
    panel_first, actions_first, _ = load_snapshot(snap)
    assert first["sessions"] == 20
    assert panel_first.index[0] == pd.Timestamp(days[5])

    second = write_snapshot(db_path, snap, ["A", "B"], days[29], sessions=20)
    panel_second, actions_second, _ = load_snapshot(snap)
    assert second["sessions"] == 25
    assert panel_second.index[0] == pd.Timestamp(days[5])
    assert panel_second.index[-1] == pd.Timestamp(days[29])

    from ivw.data import market_fingerprint

    signal_day = pd.Timestamp(days[24])
    assert market_fingerprint(panel_first, actions_first, signal_day, ["A", "B"]) == (
        market_fingerprint(panel_second, actions_second, signal_day, ["A", "B"])
    )


def _days(count: int) -> list[str]:
    return [day.strftime("%Y-%m-%d") for day in pd.bdate_range("2026-01-05", periods=count)]


def _panel_prices(count: int) -> dict[str, list[float]]:
    return {
        "A": [round(10.0 + 0.1 * index, 4) for index in range(count)],
        "B": [round(20.0 + 0.2 * index, 4) for index in range(count)],
    }


def _insert_dividend(db_path: Path, ex_date: str, cash: float) -> None:
    with database(db_path) as connection:
        connection.execute(
            "INSERT INTO actions(symbol,event_type,ex_date,record_date,pay_date,cash_per_share,ratio,source) "
            "VALUES ('A','cash_dividend',?,'','',?,NULL,'test')",
            (ex_date, cash),
        )


def test_snapshot_replaces_corrected_action_instead_of_summing(tmp_path):
    days = _days(10)
    db_path = _db_with_bars(tmp_path / "market.db", _panel_prices(10), days)
    _insert_dividend(db_path, days[5], 0.5)
    snap = tmp_path / "snap"
    write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=10)

    with database(db_path) as connection:  # correct the dividend in the database
        connection.execute(
            "UPDATE actions SET cash_per_share = 0.8 WHERE symbol='A' AND ex_date=?",
            (days[5],),
        )
    write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=10)

    merged = pd.read_csv(snap / "actions.csv")
    assert len(merged) == 1
    assert float(merged.iloc[0]["cash_per_share"]) == pytest.approx(0.8)

    fresh = tmp_path / "fresh"
    write_snapshot(db_path, fresh, ["A", "B"], days[-1], sessions=10, rebuild=True)
    merged_tr = pd.read_csv(snap / "bars.csv")["close_tr"].tolist()
    fresh_tr = pd.read_csv(fresh / "bars.csv")["close_tr"].tolist()
    assert merged_tr == pytest.approx(fresh_tr)


def test_snapshot_rebuild_propagates_deletions_and_resets_window(tmp_path):
    days = _days(10)
    db_path = _db_with_bars(tmp_path / "market.db", _panel_prices(10), days)
    _insert_dividend(db_path, days[5], 0.5)
    snap = tmp_path / "snap"
    write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=10)

    with database(db_path) as connection:
        connection.execute("DELETE FROM actions WHERE symbol='A' AND ex_date=?", (days[5],))
        connection.execute("DELETE FROM bars WHERE date=?", (days[2],))

    kept = write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=10)
    assert kept["merged_previous"] is True
    panel, actions, _ = load_snapshot(snap)
    assert pd.Timestamp(days[2]) in panel.index
    assert len(actions) == 1

    rebuilt = write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=5, rebuild=True)
    assert rebuilt["merged_previous"] is False
    assert rebuilt["requested_sessions"] == 5
    panel, actions, _ = load_snapshot(snap)
    assert pd.Timestamp(days[2]) not in panel.index
    assert actions.empty
    assert panel.index[0] == pd.Timestamp(days[5])
    assert len(panel) == 5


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


def test_import_actions_replace_removes_entries_deleted_from_seed(tmp_path):
    db_path = tmp_path / "market.db"
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-06,0.5,,seed\n"
        "A,cash_dividend,2026-01-07,0.2,,seed\n",
        encoding="utf-8",
    )
    assert import_actions(db_path, seed, replace=True) == 2
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-06,0.5,,seed\n",
        encoding="utf-8",
    )
    assert import_actions(db_path, seed, replace=True) == 1
    actions = read_actions(db_path, ["A"])
    assert actions["ex_date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-01-06"]

    seed.write_text("symbol,event_type,ex_date,cash_per_share,ratio,source\n", encoding="utf-8")
    assert import_actions(db_path, seed, replace=True) == 0
    assert read_actions(db_path, ["A"]).empty


def test_import_actions_validates_required_values(tmp_path):
    db_path = tmp_path / "market.db"
    for content, message in (
        ("symbol,event_type,ex_date\nA,cash_dividend,2026-01-06\n", "cash_per_share"),
        ("event_type,ex_date\ncash_dividend,2026-01-06\n", "symbol"),
        ("symbol,event_type,ex_date,cash_per_share\nA,cash_dividend,2026-01-06,-1\n", "cash_per_share"),
        ("symbol,event_type,ex_date,ratio\nA,split,2026-01-06,0\n", "ratio"),
        ("symbol,event_type,ex_date,cash_per_share\nA,cash_dividend,not-a-date,0.5\n", "ex_date"),
        ("symbol,event_type,ex_date,pay_date,cash_per_share\n"
         "A,cash_dividend,2026-01-06,bad-date,0.5\n", "pay_date"),
    ):
        seed = tmp_path / "bad.csv"
        seed.write_text(content, encoding="utf-8")
        with pytest.raises(InvVolError) as error:
            import_actions(db_path, seed, replace=True)
        assert error.value.code == "DATA_INVALID"
        assert message in error.value.message


def test_import_actions_keeps_record_and_pay_dates(tmp_path):
    db_path = tmp_path / "market.db"
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "symbol,type,ex_date,record_date,pay_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-06,2026-01-05,2026-01-09,0.5,,seed\n",
        encoding="utf-8",
    )
    assert import_actions(db_path, seed, replace=True) == 1
    actions = read_actions(db_path, ["A"])
    row = actions.iloc[0]
    assert str(pd.Timestamp(row["record_date"]).date()) == "2026-01-05"
    assert str(pd.Timestamp(row["pay_date"]).date()) == "2026-01-09"


def test_snapshot_seed_import_replaces_removed_actions(tmp_path):
    days = _days(4)
    db_path = _db_with_bars(tmp_path / "market.db", _panel_prices(4), days)
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        f"A,cash_dividend,{days[1]},0.1,,manual\n",
        encoding="utf-8",
    )
    snap = tmp_path / "snap"
    write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=10, seed_actions=seed)
    assert len(pd.read_csv(snap / "actions.csv")) == 1

    seed.write_text("symbol,event_type,ex_date,cash_per_share,ratio,source\n", encoding="utf-8")
    write_snapshot(db_path, snap, ["A", "B"], days[-1], sessions=10, seed_actions=seed)
    assert pd.read_csv(snap / "actions.csv").empty


def test_seed_refresh_preserves_manually_imported_actions(tmp_path):
    days = _days(4)
    db_path = _db_with_bars(tmp_path / "market.db", _panel_prices(4), days)
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        f"A,cash_dividend,{days[1]},0.1,,seed\n",
        encoding="utf-8",
    )
    assert import_actions(db_path, seed, replace=True) == 1

    extra = tmp_path / "extra.csv"
    extra.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        f"B,cash_dividend,{days[2]},0.2,,manual-import\n",
        encoding="utf-8",
    )
    assert import_actions(db_path, extra) == 1
    assert len(read_actions(db_path, ["A", "B"])) == 2

    # A seed refresh that drops the A row must not wipe the imported B row.
    seed.write_text("symbol,event_type,ex_date,cash_per_share,ratio,source\n", encoding="utf-8")
    assert import_actions(db_path, seed, replace=True) == 0
    remaining = read_actions(db_path, ["A", "B"])
    assert remaining["symbol"].tolist() == ["B"]
    assert remaining["source"].tolist() == ["manual-import"]


def test_snapshot_meta_corruption_reports_data_invalid(tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "meta.json").write_text("{bad json", encoding="utf-8")
    (snap / "bars.csv").write_text("date,symbol,open,high,low,close,volume,amount\n", encoding="utf-8")
    with pytest.raises(InvVolError) as error:
        load_snapshot(snap)
    assert error.value.code == "DATA_INVALID"
