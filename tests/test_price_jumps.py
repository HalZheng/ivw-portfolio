"""Regression tests for uncovered split/conversion price jumps.

513100 split 1:5 on 2022-01-13 (suspended) and resumed on 2022-01-14 with a
raw close of 1.015 vs 5.192 before the split. With the split missing from
seed.csv, the backtest booked a fake -80% crash years before the 70-session
check window. These tests keep that failure mode loud and immediate.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from helpers_backtest import make_config, sessions
from helpers_db import database

from ivw.backtest import load_backtest_data
from ivw.data import build_total_return, uncovered_price_jumps
from ivw.errors import InvVolError
from ivw.market import check_data, create_schema, import_actions, read_actions


def _fixture(tmp_path: Path, *, with_split: bool):
    all_days = sessions("2025-01-01", "2026-12-24")
    ex_date = all_days[50]  # split day: suspended, no bar
    resume = all_days[51]
    panel_days = all_days.delete(50)
    close = pd.DataFrame({"A": 1.015, "B": 10.0}, index=panel_days)
    close.loc[:ex_date, "A"] = 5.192
    db_path = tmp_path / "market.db"
    create_schema(db_path)
    with database(db_path) as connection:
        for symbol in ("A", "B"):
            for day in panel_days:
                price = float(close.loc[day, symbol])
                connection.execute(
                    "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (symbol, day.strftime("%Y-%m-%d"), price, price, price, price, 1, 1, "test", "now"),
                )
    if with_split:
        seed = tmp_path / "seed.csv"
        seed.write_text(
            "symbol,event_type,ex_date,record_date,pay_date,cash_per_share,ratio,source\n"
            f"A,split,{ex_date.date()},{all_days[49].date()},,,5,manual\n",
            encoding="utf-8",
        )
        import_actions(db_path, seed)
    return db_path, close, ex_date, resume, panel_days[-1]


def test_uncovered_split_jump_is_flagged_beyond_recent_window(tmp_path):
    db_path, close, _ex_date, resume, as_of = _fixture(tmp_path, with_split=False)
    jumps = uncovered_price_jumps(close, None, ("A", "B"))
    assert len(jumps) == 1
    assert jumps[0]["symbol"] == "A"
    assert jumps[0]["date"] == resume
    assert jumps[0]["return"] == pytest.approx(1.015 / 5.192 - 1)

    checks = check_data(db_path, ["A", "B"], as_of)
    errors = [item for item in checks if item["level"] == "ERROR"]
    assert len(errors) == 1
    assert errors[0]["code"] == "PRICE_JUMP_UNCOVERED"


def test_mapped_split_restores_total_return_and_clears_error(tmp_path):
    db_path, close, _ex_date, resume, as_of = _fixture(tmp_path, with_split=True)
    actions = read_actions(db_path, ["A", "B"])
    assert uncovered_price_jumps(close, actions, ("A", "B")) == []
    assert not any(item["level"] == "ERROR" for item in check_data(db_path, ["A", "B"], as_of))

    total = build_total_return(close, actions)
    day_return = total["A"].pct_change().loc[resume]
    assert day_return == pytest.approx(1.015 * 5.0 / 5.192 - 1, abs=1e-6)
    assert day_return > -0.05


def test_backtest_db_rejects_uncovered_jump_and_accepts_mapped_split(tmp_path):
    for with_split, expect_error in ((False, "PRICE_JUMP_UNCOVERED"), (True, None)):
        case = tmp_path / ("covered" if with_split else "uncovered")
        case.mkdir()
        db_path, _close, _ex_date, _resume, as_of = _fixture(case, with_split=with_split)
        config = replace(
            make_config(start="2025-01-01", end=as_of.strftime("%Y-%m-%d")),
            source="db",
            db="market.db",
        )
        if expect_error:
            with pytest.raises(InvVolError) as error:
                load_backtest_data(config, case)
            assert error.value.code == expect_error
        else:
            loaded, _, _, _, _ = load_backtest_data(config, case)
            assert not loaded.empty
