"""Network-facing market helpers tested with mock responses only."""

from __future__ import annotations

from typing import Self

import pandas as pd
import pytest
from helpers_db import database

from ivw import market
from ivw.errors import InvVolError


class _JsonResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        import json

        return json.dumps(self.payload).encode("utf-8")


def _bars(closes: list[float], *, qfq: bool = False) -> pd.DataFrame:
    frame = pd.DataFrame({
        "date": pd.to_datetime(["2026-01-05", "2026-01-06"]),
        "open": closes,
        "high": closes,
        "low": closes,
        "close": closes,
        "volume": [1000.0, 1100.0],
    })
    if qfq:
        return frame[["date", "open", "high", "low", "close", "volume"]]
    frame["amount"] = [None, None]
    return frame


def test_http_json_retries_transient_error(monkeypatch):
    calls: list[int] = []
    sleeps: list[int] = []

    def fake_urlopen(request, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise OSError("temporary outage")
        return _JsonResponse({"ok": True})

    monkeypatch.setattr(market.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(market.time, "sleep", lambda seconds: sleeps.append(seconds))

    assert market._http_json("https://example.test/data", timeout=7) == {"ok": True}
    assert calls == [7, 7]
    assert sleeps == [1]


def test_http_json_reports_exhausted_retries(monkeypatch):
    sleeps: list[int] = []

    def fake_urlopen(request, timeout):
        raise OSError("offline")

    monkeypatch.setattr(market.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(market.time, "sleep", lambda seconds: sleeps.append(seconds))

    with pytest.raises(InvVolError) as error:
        market._http_json("https://example.test/data", retries=2)
    assert error.value.code == "DATA_FETCH_FAILED"
    assert sleeps == [1]


def test_exchange_prefix_comes_from_asset_metadata():
    assert market._prefix("511270", "SZ") == "sz"
    assert market._prefix("000001", "SH") == "sh"
    assert market._prefix("511270") == "sh"  # fallback for ad-hoc product codes
    assert market._secid("511270", "SZ") == "0.511270"
    with pytest.raises(InvVolError) as error:
        market._prefix("511270", "HK")
    assert error.value.code == "CONFIG_INVALID"


def test_fetch_tencent_parses_raw_bars(monkeypatch):
    urls: list[str] = []
    payload = {
        "data": {
            "sh511270": {
                "day": [
                    ["2026-01-05", "10", "10.5", "10.6", "9.9", "1000"],
                    ["2026-01-06", "10.5", "10.8", "10.9", "10.4", "1100"],
                ]
            }
        }
    }

    def fake_json(url: str) -> dict:
        urls.append(url)
        return payload

    monkeypatch.setattr(market, "_http_json", fake_json)
    frame = market.fetch_tencent("511270", "2026-01-05", "2026-01-06")

    assert list(frame.columns) == ["date", "open", "high", "low", "close", "volume", "amount"]
    assert len(frame) == 2
    assert frame.iloc[1]["close"] == pytest.approx(10.8)
    assert frame.iloc[0]["amount"] != frame.iloc[0]["amount"]  # NaN
    assert "sh511270" in urls[0]


def test_fetch_tencent_qfq_uses_qfq_endpoint(monkeypatch):
    urls: list[str] = []
    payload = {
        "data": {
            "sh511270": {
                "qfqday": [
                    ["2026-01-05", "9.5", "9.5", "9.6", "9.4", "1000"],
                    ["2026-01-06", "9.5", "9.5", "9.6", "9.4", "1100"],
                ]
            }
        }
    }

    def fake_json(url: str) -> dict:
        urls.append(url)
        return payload

    monkeypatch.setattr(market, "_http_json", fake_json)
    frame = market.fetch_tencent_qfq("511270", "2026-01-05", "2026-01-06")

    assert len(frame) == 2
    assert "amount" not in frame.columns
    assert "fqkline" in urls[0]
    assert "qfq" in urls[0]


def test_fetch_eastmoney_parses_klines(monkeypatch):
    urls: list[str] = []
    payload = {
        "data": {
            "klines": [
                "2026-01-05,10,10.5,10.6,9.9,1000,12345",
                "2026-01-06,10.5,10.8,10.9,10.4,1100,13000",
            ]
        }
    }

    def fake_json(url: str) -> dict:
        urls.append(url)
        return payload

    monkeypatch.setattr(market, "_http_json", fake_json)
    frame = market.fetch_eastmoney("511270", "2026-01-05", "2026-01-06")

    assert list(frame.columns) == ["date", "open", "close", "high", "low", "volume", "amount"]
    assert frame.iloc[0]["amount"] == pytest.approx(12345)
    assert frame.iloc[1]["close"] == pytest.approx(10.8)
    assert "1.511270" in urls[0]


def test_detect_dividend_split_and_review():
    dates = pd.to_datetime(["2026-01-05", "2026-01-06"])

    dividend = market.detect_dividends(
        "A",
        pd.DataFrame({"date": dates, "close": [10.0, 9.5]}),
        pd.DataFrame({"date": dates, "close": [9.5, 9.5]}),
    )
    assert dividend.iloc[0]["event_type"] == "cash_dividend"
    assert float(dividend.iloc[0]["cash_per_share"]) == pytest.approx(0.5)

    split = market.detect_dividends(
        "B",
        pd.DataFrame({"date": dates, "close": [10.0, 2.0]}),
        pd.DataFrame({"date": dates, "close": [2.0, 2.0]}),
    )
    assert split.iloc[0]["event_type"] == "split"
    assert float(split.iloc[0]["ratio"]) == pytest.approx(5.0)

    review = market.detect_dividends(
        "C",
        pd.DataFrame({"date": dates, "close": [10.0, 3.0]}),
        pd.DataFrame({"date": dates, "close": [2.0, 2.5]}),
    )
    assert review.iloc[0]["event_type"] == "review"


def test_detect_actions_wraps_qfq_failure(tmp_path, monkeypatch):
    db_path = tmp_path / "market.db"
    market.create_schema(db_path)
    with database(db_path) as connection:
        for day in ("2026-01-05", "2026-01-06"):
            connection.execute(
                "INSERT INTO bars(symbol,date,open,high,low,close,volume,amount,source,fetched_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("A", day, 10, 10, 10, 10, 1000, None, "test", "now"),
            )

    def broken_fetch(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(market, "fetch_tencent_qfq", broken_fetch)
    with pytest.raises(InvVolError) as error:
        market.detect_actions(db_path, ["A"], "2026-01-05", "2026-01-06")
    assert error.value.code == "DATA_FETCH_FAILED"


def test_sync_bars_writes_primary_and_verifies_secondary(tmp_path, monkeypatch):
    db_path = tmp_path / "market.db"
    primary = _bars([10.0, 10.5])
    secondary = primary.copy()
    secondary["close"] = [10.0, 10.5]

    monkeypatch.setattr(market, "fetch_tencent", lambda *args: primary.copy())
    monkeypatch.setattr(market, "fetch_eastmoney", lambda *args: secondary.copy())

    report = market.sync_bars(db_path, ["A"], "2026-01-05", "2026-01-06")

    assert report["symbols"]["A"] == {"rows": 2, "source": "tencent", "verify": "ok"}
    assert report["warnings"] == []
    stored = market.read_bars_long(db_path, ["A"])
    assert len(stored) == 2
    with database(db_path) as connection:
        sources = pd.read_sql_query("SELECT DISTINCT source FROM bars", connection)["source"].tolist()
    assert sources == ["tencent"]


def test_sync_bars_degrades_when_verify_source_unavailable(tmp_path, monkeypatch):
    db_path = tmp_path / "market.db"
    primary = _bars([10.0, 10.5])

    def unavailable(*args):
        raise InvVolError("DATA_FETCH_FAILED", "verify source unavailable")

    monkeypatch.setattr(market, "fetch_tencent", lambda *args: primary.copy())
    monkeypatch.setattr(market, "fetch_eastmoney", unavailable)

    report = market.sync_bars(db_path, ["A"], "2026-01-05", "2026-01-06")

    assert report["symbols"]["A"]["verify"].startswith("unavailable:")
    assert any("verify unavailable" in item for item in report["warnings"])
    assert len(market.read_bars_long(db_path, ["A"])) == 2


def test_sync_bars_is_all_or_nothing_on_fetch_failure(tmp_path, monkeypatch):
    db_path = tmp_path / "market.db"
    primary = _bars([10.0, 10.5])

    def fetch(symbol, *args, **kwargs):
        if symbol == "B":
            raise RuntimeError("offline")
        return primary.copy()

    monkeypatch.setattr(market, "fetch_tencent", fetch)
    with pytest.raises(RuntimeError):
        market.sync_bars(db_path, ["A", "B"], "2026-01-05", "2026-01-06", verify=False)

    with database(db_path) as connection:
        count = pd.read_sql_query("SELECT COUNT(*) AS n FROM bars", connection)["n"].iloc[0]
    assert count == 0


def test_sync_bars_rejects_symbol_missing_from_asset_map(tmp_path):
    with pytest.raises(InvVolError) as error:
        market.sync_bars(
            tmp_path / "market.db",
            ["B"],
            "2026-01-05",
            "2026-01-06",
            exchanges={"A": "SH"},
        )
    assert error.value.code == "CONFIG_INVALID"
    assert "config/assets.yaml" in error.value.message


def test_sync_bars_skips_actions_when_fetch_fails(tmp_path, monkeypatch):
    db_path = tmp_path / "market.db"
    action_rows = [
        ("A", "cash_dividend", "2026-01-05", None, None, 0.5, None, "seed"),
    ]

    def fetch(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(market, "fetch_tencent", fetch)
    with pytest.raises(RuntimeError):
        market.sync_bars(
            db_path,
            ["A"],
            "2026-01-05",
            "2026-01-06",
            verify=False,
            action_rows=action_rows,
        )
    with database(db_path) as connection:
        count = pd.read_sql_query("SELECT COUNT(*) AS n FROM actions", connection)["n"].iloc[0]
    assert count == 0


def test_sync_bars_strict_rejects_close_mismatch(tmp_path, monkeypatch):
    db_path = tmp_path / "market.db"
    primary = _bars([10.0, 10.5])
    secondary = primary.copy()
    secondary["close"] = [99.0, 99.0]

    monkeypatch.setattr(market, "fetch_tencent", lambda *args: primary.copy())
    monkeypatch.setattr(market, "fetch_eastmoney", lambda *args: secondary.copy())

    with pytest.raises(InvVolError) as error:
        market.sync_bars(db_path, ["A"], "2026-01-05", "2026-01-06", strict=True)
    assert error.value.code == "DATA_SOURCE_MISMATCH"
