"""Live performance reconstruction: unit NAV, TWRR/MWRR, diagnostics and HTML."""

from __future__ import annotations

import json

import pandas as pd
import pytest
from helpers_repo import make_repo

from ivw.calendar import as_timestamp, sessions_between
from ivw.cli import main
from ivw.errors import SYNTHETIC_DATA_WARNING
from ivw.holdings import holdings_path, replace_holdings
from ivw.performance import xirr


def command(root, capsys, *args):
    assert main(["--root", str(root), *args, "--account", "demo"]) == 0
    return json.loads(capsys.readouterr().out)


def _panel(root):
    return pd.read_csv(
        root / "examples" / "fixtures" / "panel.csv", index_col="date", parse_dates=["date"]
    )


def _nav_by_date(payload):
    return {row[0]: row[1] for row in payload["nav"]}


def test_xirr_matches_closed_form():
    result = xirr([("2025-01-01", -100000), ("2026-01-01", 110000)])
    assert result["status"] == "ok"
    assert result["annualized"] == pytest.approx(1.1 ** (365.25 / 365) - 1, abs=1e-6)
    assert abs(result["residual"]) < 1e-6

    result = xirr([("2025-01-01", -100), ("2025-07-01", -50), ("2026-01-01", 165)])
    assert result["status"] == "ok"
    rate = result["annualized"]
    origin = pd.Timestamp("2025-01-01")
    npv = 0.0
    for day, amount in [("2025-01-01", -100), ("2025-07-01", -50), ("2026-01-01", 165)]:
        years = (pd.Timestamp(day) - origin).days / 365.25
        npv += amount / (1 + rate) ** years
    assert abs(npv) < 1e-6
    assert xirr([("2025-01-01", -100)])["status"] == "unavailable"


def test_performance_rebuild_twrr_mwrr_and_html(tmp_path, capsys):
    root = make_repo(tmp_path, capital=100_000.0, start="2026-01-05", periods=60, vary=True)
    panel = _panel(root)
    replace_holdings(
        holdings_path(root, "demo"), as_of="2026-01-05", cash=50_000.0, positions={"A": 5000}
    )

    base = command(root, capsys, "performance", "--as-of", "2026-02-06", "--json")
    price_end = float(panel.loc["2026-02-06", "A"])
    price_start = float(panel.loc["2026-01-05", "A"])
    expected_start = 50_000.0 + 5000 * price_start
    expected_end = 50_000.0 + 5000 * price_end

    assert base["start"] == "2026-01-05"
    assert base["as_of"] == "2026-02-06"
    assert base["opening"]["source"] == "auto"
    assert base["opening_equity"] == pytest.approx(expected_start, abs=0.01)
    assert base["ending_equity"] == pytest.approx(expected_end, abs=0.01)
    assert base["net_invested"] == pytest.approx(expected_start, abs=0.01)
    assert base["cumulative_pnl"] == pytest.approx(expected_end - expected_start, abs=0.01)
    assert base["nav"][0][1] == 1.0
    assert base["twrr"]["cumulative_return"] == pytest.approx(expected_end / expected_start - 1, abs=1e-5)
    assert base["twrr"]["annualized"] == pytest.approx(
        (expected_end / expected_start) ** (365.25 / 32) - 1, abs=1e-5
    )
    assert base["mwrr"]["status"] == "ok"
    assert base["mwrr"]["annualized"] == pytest.approx(base["twrr"]["annualized"], abs=1e-4)
    assert base["max_drawdown"] <= 0
    assert base["diagnostics"]["reconcile"]["difference"] == pytest.approx(0.0, abs=0.01)
    assert SYNTHETIC_DATA_WARNING in base["warnings"]
    assert len(base["yearly"]) == 1
    assert base["yearly"][0]["year"] == 2026
    assert base["yearly"][0]["from_start"] is True
    assert base["yearly"][0]["partial"] is True

    html_path = root / "accounts" / "demo" / "reports" / "performance.html"
    html = html_path.read_text(encoding="utf-8")
    assert "__DATA__" not in html and "__ECHARTS__" not in html
    assert "cdn.jsdelivr.net" not in html
    assert "echarts" in html.lower()
    assert "累计收益" in html and "时间加权" in html and "资金加权" in html

    # A pure cash inflow must not move unit NAV on or before the flow day, and
    # must not change cumulative profit amount.
    flow = command(
        root, capsys, "cashflow", "add", "--date", "2026-01-20", "--amount", "10000",
        "--note", "工资", "--also-cash", "--request-id", "flow-1",
    )
    assert flow["duplicate"] is False
    with_flow = command(root, capsys, "performance", "--as-of", "2026-02-06", "--json")

    base_nav = _nav_by_date(base)
    flow_nav = _nav_by_date(with_flow)
    for day, value in base_nav.items():
        if day <= "2026-01-20":
            assert flow_nav[day] == pytest.approx(value, abs=1e-9)
    assert flow_nav["2026-01-21"] != base_nav["2026-01-21"]

    assert with_flow["opening_equity"] == pytest.approx(expected_start, abs=0.01)
    assert with_flow["ending_equity"] == pytest.approx(expected_end + 10000, abs=0.01)
    assert with_flow["tracked_net_flow"] == 10000.0
    assert with_flow["net_invested"] == pytest.approx(expected_start + 10000, abs=0.01)
    assert with_flow["cumulative_pnl"] == pytest.approx(base["cumulative_pnl"], abs=0.01)
    assert with_flow["yearly"][0]["net_flow"] == 10000.0

    active = [row for row in with_flow["flows"] if row["status"] == "active"]
    assert len(active) == 1
    assert active[0]["amount"] == 10000.0
    assert active[0]["nav_at"] == pytest.approx(base_nav["2026-01-20"], abs=1e-6)
    expected_flow_day_equity = 60_000.0 + 5000 * float(panel.loc["2026-01-20", "A"])
    assert active[0]["equity_after"] == pytest.approx(expected_flow_day_equity, abs=0.01)
    assert with_flow["diagnostics"]["flows_in_window"] == 1

    text_out = capsys.readouterr()
    assert text_out.err == ""
    assert main([
        "--root", str(root), "performance", "--account", "demo", "--as-of", "2026-02-06",
    ]) == 0
    text = capsys.readouterr().out
    assert "累计收益" in text and "TWRR" in text and "MWRR" in text
    assert str(html_path) in text


def test_timeline_uses_effective_snapshot_per_day(tmp_path, capsys):
    root = make_repo(tmp_path, capital=100_000.0, start="2026-01-05", periods=60, vary=True)
    panel = _panel(root)
    path = holdings_path(root, "demo")
    replace_holdings(path, as_of="2026-01-05", cash=100_000.0, positions={})
    replace_holdings(path, as_of="2026-01-20", cash=50_000.0, positions={"A": 5000})

    before = command(root, capsys, "performance", "--as-of", "2026-01-19", "--json")
    assert before["ending_equity"] == pytest.approx(100_000.0, abs=0.01)
    assert before["diagnostics"]["latest_snapshot"] == "2026-01-05"

    after = command(root, capsys, "performance", "--as-of", "2026-01-21", "--json")
    expected = 50_000.0 + 5000 * float(panel.loc["2026-01-21", "A"])
    assert after["ending_equity"] == pytest.approx(expected, abs=0.01)
    assert after["diagnostics"]["latest_snapshot"] == "2026-01-20"
    assert after["diagnostics"]["reconcile"]["difference"] == pytest.approx(0.0, abs=0.01)


def test_performance_values_otc_products_with_quotes(tmp_path, capsys):
    root = make_repo(tmp_path, capital=6_000.0, start="2026-01-05", periods=30)
    command(root, capsys, "quotes", "set", "--date", "2026-01-05", "--price", "000001=1.0")
    command(root, capsys, "quotes", "set", "--date", "2026-01-20", "--price", "000001=1.1")
    command(root, capsys, "quotes", "set", "--date", "2026-02-02", "--price", "000001=1.2")
    command(
        root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "5000",
        "--otc", "000001:A=1000",
    )
    payload = command(root, capsys, "performance", "--as-of", "2026-02-02", "--json")
    assert payload["opening_equity"] == pytest.approx(6000.0, abs=0.01)
    assert payload["ending_equity"] == pytest.approx(6200.0, abs=0.01)
    assert payload["twrr"]["cumulative_return"] == pytest.approx(6200 / 6000 - 1, abs=1e-5)
    assert payload["diagnostics"]["reconcile"]["difference"] == pytest.approx(0.0, abs=0.01)


def test_performance_notes_abnormal_nav_move_without_flow(tmp_path, capsys):
    root = make_repo(tmp_path, capital=100_000.0, start="2026-01-05", periods=30)
    command(root, capsys, "holdings", "update", "--date", "2026-01-15", "--cash", "200000")
    payload = command(root, capsys, "performance", "--as-of", "2026-01-20", "--json")
    assert payload["cumulative_pnl"] == pytest.approx(100_000.0, abs=0.01)
    assert any("单日变动超过 8%" in note for note in payload["notes"])


def test_performance_rejects_as_of_before_tracking_start(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    assert main([
        "--root", str(root), "performance", "--account", "demo", "--as-of", "2026-01-02",
    ]) == 1
    assert "before tracking start" in capsys.readouterr().err


def test_yearly_partial_uses_last_session_of_year(tmp_path, capsys):
    sessions = sessions_between(as_timestamp("2026-01-01"), as_timestamp("2026-12-31"))
    last_session = str(sessions[-1].date())
    before_last = str(sessions[-2].date())
    root = make_repo(tmp_path, capital=100_000.0, start="2025-12-01", periods=320, vary=True)
    path = holdings_path(root, "demo")
    path.unlink()
    replace_holdings(path, as_of="2025-12-01", cash=100_000.0, positions={})

    full = command(root, capsys, "performance", "--as-of", last_session, "--json")
    rows = {row["year"]: row for row in full["yearly"]}
    assert rows[2025]["partial"] is True
    assert rows[2026]["partial"] is False

    short = command(root, capsys, "performance", "--as-of", before_last, "--json")
    rows = {row["year"]: row for row in short["yearly"]}
    assert rows[2026]["partial"] is True


def test_same_day_snapshots_are_only_a_diagnostic(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    command(root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "1000", "--also-cash")
    command(root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "500", "--also-cash")
    payload = command(root, capsys, "performance", "--as-of", "2026-01-12", "--json")
    assert "2026-01-08" in payload["diagnostics"]["duplicate_dates"]
    assert not any("同一日期多份" in note for note in payload["notes"])
    assert payload["ending_equity"] == pytest.approx(11500.0, abs=0.01)
    assert payload["cumulative_pnl"] == pytest.approx(0.0, abs=0.01)


def test_holdings_write_refreshes_existing_report(tmp_path, capsys):
    root = make_repo(tmp_path, capital=10_000.0, start="2026-01-05", periods=20)
    command(root, capsys, "cashflow", "add", "--date", "2026-01-08", "--amount", "1000", "--also-cash")
    html_path = root / "accounts" / "demo" / "reports" / "performance.html"
    assert html_path.exists()
    html_path.unlink()
    command(root, capsys, "holdings", "update", "--date", "2026-01-15", "--cash", "12000")
    assert html_path.exists()
    # A report that exists without a ledger is kept fresh after holdings writes too.
    (root / "accounts" / "demo" / "state" / "cashflows.json").unlink()
    command(root, capsys, "performance", "--as-of", "2026-01-15", "--json")
    assert html_path.exists()
    html_path.write_text("stale", encoding="utf-8")
    command(root, capsys, "holdings", "update", "--date", "2026-01-16", "--cash", "12500")
    assert "实盘收益" in html_path.read_text(encoding="utf-8")
