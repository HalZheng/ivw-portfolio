import pandas as pd
import pytest

from ivw.errors import InvVolError
from ivw.market import detect_dividends, import_actions


def test_additive_prices_do_not_create_dividends_on_price_moves():
    dates = pd.date_range("2025-01-01", periods=10)
    raw = pd.DataFrame({"date": dates, "close": [1.1, 1.2, 1.3, 1.1, 1.3, 1.4, 1.5, 1.1, 1.2, 1.4]})
    adjusted = raw.copy()
    adjusted["close"] -= [.5] * 7 + [.1] * 3
    events = detect_dividends("X", raw, adjusted)
    assert events["ex_date"].tolist() == ["2025-01-08"]
    assert events["cash_per_share"].tolist() == [.4]


def test_rounding_before_split_is_not_a_distribution():
    dates = pd.date_range("2022-01-11", periods=4)
    raw = pd.DataFrame({"date": dates, "close": [3.802, 3.828, 3.9, .781]})
    qfq = pd.DataFrame({"date": dates, "close": [.760, .766, .780, .781]})
    assert detect_dividends("X", raw, qfq)["event_type"].tolist() == ["split"]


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


def test_fractional_conversion_requires_review_instead_of_fake_cash():
    dates = pd.date_range("2026-01-01", periods=6)
    raw = pd.DataFrame({"date": dates, "close": [7.1, 7.2, 7.3, 7.1, 7.2, 6.3]})
    qfq = pd.DataFrame({"date": dates, "close": [6.2, 6.29, 6.37, 6.2, 6.29, 6.3]})
    events = detect_dividends("X", raw, qfq)
    assert events["event_type"].tolist() == ["review"]
    assert events["ex_date"].tolist() == ["2026-01-06"]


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
