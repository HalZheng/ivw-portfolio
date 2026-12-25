"""Eastmoney F10 dividend draft discovery (all HTTP mocked)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pandas as pd
import pytest
import yaml
from helpers_repo import make_repo

from ivw import dividends as dividends_module
from ivw.cli import main
from ivw.errors import InvVolError
from ivw.market import import_actions, read_action_seed


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self) -> bytes:
        return self.text.encode("utf-8")


def _page(rows: str) -> str:
    return f"<html><body><table>{rows}</table></body></html>"


SAMPLE_ROWS = """
<tr><td>2026年</td><td>2026-01-07</td><td>2026-01-07</td><td>每10份派现金0.3100元</td><td>2026-01-09</td></tr>
<tr><td>2026年</td><td>2026-01-07</td><td>2026-01-07</td><td>每10份派现金0.3100元</td><td>2026-01-09</td></tr>
<tr><td>2026年</td><td>2025-12-01</td><td>2025-12-01</td><td>每10份派现金0.2000元</td><td>2025-12-03</td></tr>
<tr><td>2026年</td><td>2026-01-08</td><td>2026-01-08</td><td>每10份派现金0.5000美元</td><td>2026-01-10</td></tr>
<tr><td>2026年</td><td>2026-01-08</td><td>2026-01-08</td><td>份额拆分 1:5.0000</td></tr>
<tr><td>2026年</td><td>2026-01-09</td><td>2026-01-09</td><td>份额折算 1:1.0011</td></tr>
"""


def _repo(tmp_path: Path) -> Path:
    root = make_repo(tmp_path, start="2026-01-05", periods=5)
    system_path = root / "config" / "system.yaml"
    raw = yaml.safe_load(system_path.read_text(encoding="utf-8"))
    raw["data"]["history_start"] = "2026-01-01"
    system_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return root


def _patch_pages(monkeypatch, pages: dict[str, str | Exception]):
    calls: list[str] = []

    def fake_urlopen(request, timeout):
        url = request.full_url
        calls.append(url)
        response = pages.get(url, _page(""))
        if isinstance(response, Exception):
            raise response
        return _Response(response)

    monkeypatch.setattr(dividends_module.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(dividends_module.time, "sleep", lambda _: None)
    return calls


def _run(root: Path, capsys, *args: str) -> tuple[int, dict | str]:
    code = main(["--root", str(root), "data", "actions", *args])
    captured = capsys.readouterr()
    out = captured.out or captured.err
    try:
        return code, json.loads(out)
    except json.JSONDecodeError:
        return code, out


def test_draft_parses_units_dates_duplicates_and_marks_pending_review(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    url = dividends_module.EASTMONEY_FHSP_URL.format(symbol="A")
    calls = _patch_pages(monkeypatch, {
        url: _page(SAMPLE_ROWS),
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="B"): _page("<p>暂无分红信息</p>"),
    })

    code, summary = _run(root, capsys, "dividends", "--account", "demo",
                         "--start", "2026-01-01", "--end", "2026-01-10")
    assert code == 0
    assert summary["review_required"] is True
    assert summary["rows"] == 4
    assert summary["duplicates"] == 1
    assert summary["new"] == 4
    assert summary["fetched_symbols"] == 2
    assert any("non-CNY" in warning for warning in summary["warnings"])
    assert len(calls) == 2

    draft = pd.read_csv(Path(summary["draft"]), dtype={"symbol": str})
    assert list(draft.columns) == dividends_module.DRAFT_COLUMNS
    assert set(draft["source"]) == {dividends_module.DRAFT_SOURCE}

    cash = draft[(draft["symbol"] == "A") & (draft["event_type"] == "cash_dividend")].iloc[0]
    assert cash["ex_date"] == "2026-01-07"
    assert cash["record_date"] == "2026-01-07"
    assert cash["pay_date"] == "2026-01-09"
    assert cash["cash_per_share"] == pytest.approx(0.031)
    assert pd.isna(cash["ratio"])

    split = draft[draft["event_type"] == "split"].iloc[0]
    assert split["ex_date"] == "2026-01-08" and split["ratio"] == pytest.approx(5.0)
    review = draft[draft["event_type"] == "review"]
    assert set(review["ex_date"]) == {"2026-01-08", "2026-01-09"}

    # Draft cannot be imported until manually reviewed and retagged.
    assert not (root / "data" / "actions" / "seed.csv").exists()
    assert not (root / "data" / "market.db").exists()
    code, err = _run(root, capsys, "import", "--account", "demo", "--file", summary["draft"])
    assert code == 1
    assert "ACTION_REVIEW_REQUIRED" in str(err)


def test_draft_reports_overlap_and_conflict_with_seed_and_db(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    seed = root / "data" / "actions" / "seed.csv"
    seed.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-07,0.031,,manual\n"
        "A,split,2026-01-08,,5.0,manual\n",
        encoding="utf-8",
    )
    db = root / "data" / "market.db"
    connection = sqlite3.connect(db)
    try:
        connection.execute(
            "CREATE TABLE actions(symbol TEXT, event_type TEXT, ex_date TEXT, record_date TEXT, "
            "pay_date TEXT, cash_per_share REAL, ratio REAL, source TEXT, confirmed INTEGER)"
        )
        connection.execute(
            "INSERT INTO actions VALUES ('A','cash_dividend','2026-01-07',NULL,NULL,0.040,NULL,'manual',1)"
        )
        connection.commit()
    finally:
        connection.close()
    _patch_pages(monkeypatch, {
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="A"):
            _page("<tr><td>2026-01-07</td><td>2026-01-07</td><td>每10份派现金0.3100元</td><td>2026-01-09</td></tr>"
                  "<tr><td>2026-01-08</td><td>2026-01-08</td><td>份额拆分 1:5.0000</td></tr>"),
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="B"): _page(""),
    })

    code, summary = _run(root, capsys, "dividends", "--account", "demo",
                         "--start", "2026-01-01", "--end", "2026-01-10",
                         "--out", "data/actions/custom_draft.csv")
    assert code == 0
    assert summary["overlap"] == 2
    assert summary["conflict"] == 1  # db has 0.040 vs draft 0.031
    assert summary["new"] == 0
    assert summary["draft"].endswith("custom_draft.csv")
    assert len(read_action_seed(seed)) == 2  # existing seed untouched


def test_empty_or_failed_fetch_does_not_write_draft(tmp_path, monkeypatch, capsys):
    import urllib.error

    root = _repo(tmp_path)
    _patch_pages(monkeypatch, {
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="A"): _page(""),
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="B"): _page(""),
    })
    code, err = _run(root, capsys, "dividends", "--account", "demo")
    assert code == 1
    assert "DATA_FETCH_FAILED" in str(err)
    assert not (root / "data" / "actions" / "dividends_draft.csv").exists()

    # Partial success: one symbol fails, the other succeeds.
    _patch_pages(monkeypatch, {
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="A"):
            urllib.error.URLError("connection reset"),
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="B"):
            _page("<tr><td>2026-01-06</td><td>2026-01-06</td><td>每10份派现金0.1000元</td></tr>"),
    })
    code, summary = _run(root, capsys, "dividends", "--account", "demo",
                         "--start", "2026-01-01", "--end", "2026-01-10")
    assert code == 0
    assert summary["fetched_symbols"] == 1
    assert summary["rows"] == 1
    assert any("DATA_FETCH_FAILED" in warning for warning in summary["warnings"])


def test_import_actions_still_accepts_manual_seed(tmp_path):
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-07,0.031,,manual\n",
        encoding="utf-8",
    )
    assert import_actions(tmp_path / "market.db", seed) == 1
    with pytest.raises(InvVolError) as error:
        _bad_draft(tmp_path)
    assert error.value.code == "ACTION_REVIEW_REQUIRED"


def _bad_draft(tmp_path: Path) -> list:
    path = tmp_path / "draft.csv"
    path.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-08,0.031,,eastmoney_fhsp_draft_pending_review\n",
        encoding="utf-8",
    )
    return read_action_seed(path)


def test_seed_command_merges_clean_rows_skips_review_and_is_idempotent(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path)
    rows_a = (
        "<tr><td>2026年</td><td>2026-01-07</td><td>2026-01-07</td><td>每10份派现金0.3100元</td><td>2026-01-09</td></tr>"
        "<tr><td>2026年</td><td>2026-01-10</td><td>2026-01-10</td><td>份额拆分 1:5.0000</td></tr>"
        "<tr><td>2026年</td><td>2026-01-11</td><td>2026-01-11</td><td>每10份派现金0.5000美元</td><td>2026-01-13</td></tr>"
        "<tr><td>2026年</td><td>2026-01-12</td><td>2026-01-12</td><td>份额折算 1:1.0011</td></tr>"
    )
    _patch_pages(monkeypatch, {
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="A"): _page(rows_a),
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="B"): _page("<p>暂无分红信息</p>"),
    })
    seed = root / "data" / "actions" / "seed.csv"
    args = ("seed", "--account", "demo", "--start", "2026-01-01", "--end", "2026-01-20")

    code, preview = _run(root, capsys, *args, "--dry-run")
    assert code == 0
    assert preview["dry_run"] is True and preview["written"] is False
    assert preview["added"] == 2 and preview["rows"] == 2 and len(preview["review_skipped"]) == 2
    assert not seed.exists()

    code, applied = _run(root, capsys, *args)
    assert code == 0
    assert applied["written"] is True and applied["added"] == 2 and applied["conflicts"] == 0
    parsed = read_action_seed(seed)
    assert len(parsed) == 2
    assert {row[7] for row in parsed} == {"manual"}
    first_bytes = seed.read_bytes()

    code, again = _run(root, capsys, *args)
    assert code == 0
    assert again["added"] == 0 and again["unchanged"] == 2 and again["written"] is False
    assert again["note"].startswith("seed.csv 无变化")
    assert seed.read_bytes() == first_bytes


def test_seed_command_keeps_manual_values_on_conflict_and_refuses_bad_existing_seed(
    tmp_path, monkeypatch, capsys
):
    root = _repo(tmp_path)
    seed = root / "data" / "actions" / "seed.csv"
    seed.parent.mkdir(parents=True, exist_ok=True)
    seed.write_text(
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-07,0.05,,manual\n"
        "B,cash_dividend,2025-06-01,0.02,,manual\n",
        encoding="utf-8",
    )
    rows_a = (
        "<tr><td>2026年</td><td>2026-01-07</td><td>2026-01-07</td><td>每10份派现金0.3100元</td><td>2026-01-09</td></tr>"
        "<tr><td>2026年</td><td>2026-01-14</td><td>2026-01-14</td><td>每10份派现金0.1000元</td><td>2026-01-16</td></tr>"
    )
    _patch_pages(monkeypatch, {
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="A"): _page(rows_a),
        dividends_module.EASTMONEY_FHSP_URL.format(symbol="B"): _page(""),
    })
    args = ("seed", "--account", "demo", "--start", "2026-01-01", "--end", "2026-01-20")

    code, summary = _run(root, capsys, *args)
    assert code == 0
    assert summary["added"] == 1 and summary["conflicts"] == 1 and summary["rows"] == 3
    assert summary["conflict_details"][0]["existing_cash_per_share"] == pytest.approx(0.05)
    assert summary["conflict_details"][0]["fetched_cash_per_share"] == pytest.approx(0.031)
    by_key = {(row[0], row[2]): row for row in read_action_seed(seed)}
    assert by_key[("A", "2026-01-07")][5] == pytest.approx(0.05)
    assert by_key[("B", "2025-06-01")][5] == pytest.approx(0.02)
    assert by_key[("A", "2026-01-14")][5] == pytest.approx(0.01)

    # An existing unreviewed/draft seed is never silently rewritten.
    bad = (
        "symbol,event_type,ex_date,cash_per_share,ratio,source\n"
        "A,cash_dividend,2026-01-08,0.031,,eastmoney_fhsp_draft_pending_review\n"
    )
    seed.write_text(bad, encoding="utf-8")
    code, err = _run(root, capsys, *args)
    assert code == 1 and "ACTION_REVIEW_REQUIRED" in str(err)
    assert seed.read_text(encoding="utf-8") == bad
