import pandas as pd
import pytest

from ivw.errors import InvVolError
from ivw.market import detect_dividends, import_actions


def test_detect_cash_dividend_from_qfq_ratio():
    raw = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]),
        "close": [100.0, 99.0, 99.0],
    })
    qfq = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07"]),
        "close": [100.0, 101.0, 101.0],
    })
    events = detect_dividends("X", raw, qfq, threshold=0.0005)
    assert len(events) == 1
    assert events.iloc[0]["ex_date"] == "2026-01-06"
    assert events.iloc[0]["cash_per_share"] == pytest.approx(2.0, abs=0.01)
    assert events.iloc[0]["source"] == "tencent_qfq_raw"


def test_detect_forward_split_is_not_booked_as_cash_dividend():
    raw = pd.DataFrame({
        "date": pd.to_datetime(["2022-01-12", "2022-01-14"]),
        "close": [5.0, 1.0],
    })
    qfq = pd.DataFrame({
        "date": pd.to_datetime(["2022-01-12", "2022-01-14"]),
        "close": [1.0, 1.01],
    })

    events = detect_dividends("513100", raw, qfq)

    assert len(events) == 1
    assert events.iloc[0]["event_type"] == "split"
    assert events.iloc[0]["ratio"] == pytest.approx(5.0)
    assert pd.isna(events.iloc[0]["cash_per_share"])


def test_large_unclassified_jump_requires_manual_review(tmp_path):
    raw = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06"]),
        "close": [100.0, 40.0],
    })
    qfq = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06"]),
        "close": [100.0, 120.0],
    })

    events = detect_dividends("X", raw, qfq)

    assert len(events) == 1
    assert events.iloc[0]["event_type"] == "review"
    path = tmp_path / "actions.csv"
    events.to_csv(path, index=False)
    with pytest.raises(InvVolError) as error:
        import_actions(tmp_path / "market.db", path)
    assert error.value.code == "ACTION_REVIEW_REQUIRED"
