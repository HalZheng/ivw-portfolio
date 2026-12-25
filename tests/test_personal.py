"""Personal snapshot, valuation and guidance workflows."""

import json

import pandas as pd
import pytest
from helpers_repo import make_repo

from ivw.cli import main
from ivw.errors import InvVolError
from ivw.gap import amounts
from ivw.holdings import holdings_path, load_holdings, make_holdings
from ivw.run_due import run_due
from ivw.service import account_gap, build_account_plan
from ivw.valuation import load_quotes, update_quotes, value_portfolio


@pytest.fixture
def root(tmp_path):
    return make_repo(tmp_path, start="2025-12-01", periods=85, vary=True)


def command(root, capsys, *args):
    assert main(["--root", str(root), *args, "--account", "demo"]) == 0
    return json.loads(capsys.readouterr().out)


def test_partial_dates_retry_guard_and_reversible_restore(root, capsys):
    full = command(root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "10000",
                   "--position", "510300=1000", "--position", "510500=400")
    args = ["holdings", "update", "--date", "2026-01-19", "--cash-change", "-2000",
            "--position", "510300=0", "--if-hash", full["holdings_hash"]]
    result = command(root, capsys, *args)
    assert result["positions"] == {"510500": 400}
    assert result["cash"] == 8000
    assert result["dates"] == {"FULL": "2026-01-05", "CASH": "2026-01-19", "510500": "2026-01-05"}
    assert main(["--root", str(root), *args, "--account", "demo"]) == 1
    assert "HOLDINGS_STALE" in capsys.readouterr().err
    history = command(root, capsys, "holdings", "history")
    preview = command(root, capsys, "holdings", "show", "--snapshot", history[0])
    assert preview["cash"] == 10000 and load_holdings(holdings_path(root, "demo")).cash == 8000
    original = command(root, capsys, "holdings", "restore", "--snapshot", history[0])
    assert original["holdings_hash"] == full["holdings_hash"]
    newer = command(root, capsys, "holdings", "history")
    assert len(newer) == len(history) + 1
    assert command(root, capsys, "holdings", "restore", "--snapshot", newer[0])["cash"] == 8000


def test_mixed_products_and_month_end_are_valued_without_future_prices(root, capsys):
    command(root, capsys, "quotes", "set", "--date", "2026-01-30",
            "--price", "000001=1.25", "--price", "510300=12")
    command(root, capsys, "quotes", "set", "--date", "2026-02-02", "--price", "000001=2.0")
    command(root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "10000",
            "--exchange", "510300:A=100", "--otc", "000001:A=800.8", "--value", "other:B=5000")
    plan = build_account_plan(root, "demo", "2026-01-30")
    assert plan.plan["mode"] == "mixed" and plan.plan["orders"] == []
    assert plan.plan["valuation"]["values"]["A"] == pytest.approx(2201)
    assert plan.plan["guidance"]["rows"][0]["product"] is None
    plan_md = (plan.plan_dir / "plan.md").read_text(encoding="utf8")
    assert "金额指引" in plan_md and "ivw holdings set" not in plan_md
    assert "ivw fill" not in plan_md and "ivw holdings update" in plan_md
    command(root, capsys, "holdings", "update", "--date", "2026-02-03", "--cash-change", "400")
    path = holdings_path(root, "demo")
    before = path.read_bytes()
    result = account_gap(root, "demo", "2026-02-10", change=1000)
    assert result["signal_hash"] == plan.signal.signal_hash
    assert result["valuation"]["values"]["A"] == pytest.approx(2801.6)
    panel = pd.read_csv(root / "examples/fixtures/panel.csv", index_col="date")
    expected = 5000 * panel.loc["2026-02-10", "B"] / panel.loc["2026-01-05", "B"]
    assert result["valuation"]["values"]["B"] == pytest.approx(expected)
    assert path.read_bytes() == before
    assert result["mode"] == "buy"
    assert all(row["adjustment"] >= 0 for row in result["rows"])
    command(root, capsys, "quotes", "set", "--date", "2026-01-30", "--price", "000001=1.26")
    assert load_holdings(path).dates["FULL"] == "2026-01-05"


def test_nav_revaluation_invalidates_old_plan(root, capsys):
    command(root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "2000",
            "--otc", "f:A=123.4")
    with pytest.raises(InvVolError, match="DATA_MISSING"):
        build_account_plan(root, "demo", "2026-01-30")
    command(root, capsys, "quotes", "set", "--date", "2026-01-28", "--price", "f=1.1")
    build_account_plan(root, "demo", "2026-01-30")
    command(root, capsys, "quotes", "set", "--date", "2026-01-30", "--price", "f=1.2")
    with pytest.raises(InvVolError, match="PLAN_STALE"):
        build_account_plan(root, "demo", "2026-01-30")


def test_proportional_flow_both_directions_and_drift():
    view = dict(values={"A": 6000, "B": 3000, "CASH": 1000}, available=1000,
                pending={}, products=[], warnings=[])
    targets = {"A": .6, "B": .3, "CASH": .1}
    for flow in (1000, -1000, -10000):
        report = amounts(view, targets, change=flow)
        assert [r["adjustment"] for r in report["rows"]] == [flow * .6, flow * .3]
        assert report["cash_after_settlement"] == (10000 + flow) * .1
    with pytest.raises(InvVolError):
        amounts(view, targets, change=-10001)
    view["values"].update(A=8000, B=1000)
    assert [r["adjustment"] for r in amounts(view, targets, change=1000)["rows"]] == [0, 900]
    assert [r["adjustment"] for r in amounts(view, targets, change=-1000)["rows"]] == [-900, 0]
    assert sum(r["buy_now"] for r in amounts(view, targets)["rows"]) == 0


def test_in_flight_money_counted_once_and_not_spent(root, capsys):
    command(root, capsys, "quotes", "set", "--date", "2026-01-05", "--price", "fund=1")
    command(root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "200",
            "--otc", "fund:A=1000", "--pending-buy", "p:A=500", "--pending-sell", "r:B=300")
    before = account_gap(root, "demo", "2026-01-30")
    assert before["valuation"]["equity"] == 2000
    assert before["valuation"]["available"] == 200
    assert before["valuation"]["receivable"] == 300
    assert all(row["pending"] and row["adjustment"] == 0 for row in before["rows"])
    assert main(["--root", str(root), "holdings", "update", "--account", "demo",
                 "--date", "2026-02-02", "--settle", "p"]) == 1
    capsys.readouterr()
    result = command(root, capsys, "holdings", "update", "--date", "2026-02-02",
                     "--cash", "500", "--otc", "fund:A=1500", "--settle", "p", "--settle", "r")
    assert result["pending"] == {}
    after = account_gap(root, "demo", "2026-02-02")
    assert after["valuation"]["equity"] == 2000
    assert after["valuation"]["available"] == 500


def test_confirmation_does_not_execute_a_plan(root, capsys):
    def events(day):
        result = run_due(root, ["demo"], day)
        return [event["event_type"] for event in result["accounts"][0]["events"]]
    assert "PLAN_DUE" in events("2026-01-30")
    command(root, capsys, "holdings", "update", "--date", "2026-02-03", "--cash-change", "1000")
    assert "HOLDINGS_STALE" in events("2026-02-04")
    assert "PLAN_DUE" not in events("2026-02-27")
    result = command(root, capsys, "holdings", "confirm", "--status", "skipped", "--date", "2026-02-27")
    assert result["positions"] == {}
    assert result["cash"] == 101000
    assert "PLAN_DUE" in events("2026-02-27")
    actual = command(root, capsys, "holdings", "confirm", "--status", "partial", "--date", "2026-03-02",
                     "--otc", "fund:A=250", "--cash", "100750")
    assert actual["confirmation"]["status"] == "partial"
    assert actual["products"]["fund"]["amount"] == 250


def test_split_and_dividend_do_not_rewrite_actual_snapshot():
    panel = pd.DataFrame({"A": [10, 5]}, index=pd.to_datetime(["2026-01-05", "2026-01-08"]))
    actions = pd.DataFrame([dict(symbol="A", type="split", ratio=2, ex_date="2026-01-06"),
                            dict(symbol="A", type="cash_dividend", cash_per_share=.1, ex_date="2026-01-07")])
    original = make_holdings("2026-01-05", 100, {"A": 100})
    view = value_portfolio(original, ["A"], panel, "2026-01-08", actions)
    assert view["positions"]["A"] == 200
    assert view["equity"] == 1120 and view["available"] == 100
    assert original.positions["A"] == 100
    confirmed = make_holdings("2026-01-08", 120, {"A": 200})
    assert value_portfolio(confirmed, ["A"], panel, "2026-01-08", actions)["equity"] == 1120


def test_value_portfolio_allows_outside_holding_as_exit():
    panel = pd.DataFrame({"A": [10.0], "B": [20.0]}, index=pd.DatetimeIndex(["2026-02-02"]))
    holdings = make_holdings("2026-02-02", 1000.0, {"A": 100, "B": 100})

    view = value_portfolio(holdings, ["B"], panel, "2026-02-02")

    assert view["outside"] == ["A"]
    assert view["values"] == {"B": 2000.0, "A": 1000.0, "CASH": 1000.0}
    assert view["equity"] == 4000.0
    assert any("资产池外持仓" in item for item in view["warnings"])
    with pytest.raises(InvVolError, match="DATA_MISSING"):
        value_portfolio(holdings, ["B"], panel[["B"]], "2026-02-02")


def test_nav_sync_overwrites_existing_quote_and_filters_future(tmp_path, monkeypatch):
    from io import BytesIO
    rows = [{"x": pd.Timestamp(d, tz="Asia/Shanghai").value // 10**6, "y": i + 1}
            for i, d in enumerate(["2026-02-02", "2026-02-03", "2026-02-04"])]
    data = "var Data_netWorthTrend=" + json.dumps(rows) + ";"
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: BytesIO(data.encode()))
    update_quotes(tmp_path, "2026-02-02", ["000001=1.2"], {})
    update_quotes(tmp_path, "2026-02-03", [], {"000001": {"kind": "otc"}})
    # Fetched NAV replaces the stale manual value on the same date; future rows are dropped.
    assert load_quotes(tmp_path)["000001"] == {"2026-02-02": 1.0, "2026-02-03": 2.0}


def test_preferred_product_only_affects_execution(root, capsys):
    command(root, capsys, "quotes", "set", "--date", "2026-01-30", "--price", "fund=2", "--price", "etf=10")
    command(root, capsys, "holdings", "set", "--date", "2026-01-30", "--cash", "500",
            "--exchange", "etf:A=500", "--otc", "fund:A=2000")
    first = account_gap(root, "demo", "2026-01-30")
    config = root / "accounts/demo/account.yaml"
    with config.open("a", encoding="utf8") as f:
        f.write("\npreferences:\n  A: {buy: fund, sell: etf}\n")
    second = account_gap(root, "demo", "2026-01-30")
    assert second["signal_hash"] == first["signal_hash"]
    assert first["rows"][0]["product"] is None
    assert second["rows"][0]["product"] == "etf"
    assert second["rows"][0]["reference_shares"] == 400


def test_gap_rebuilds_cached_signal_when_signal_day_data_changed(root, capsys):
    first = account_gap(root, "demo", "2026-02-10")
    panel_path = root / "examples" / "fixtures" / "panel.csv"
    panel = pd.read_csv(panel_path)
    mask = panel["date"] <= "2026-01-30"
    panel.loc[mask, "A"] = panel.loc[mask, "A"] * 1.5
    panel.to_csv(panel_path, index=False)
    second = account_gap(root, "demo", "2026-02-10")
    assert second["signal_hash"] != first["signal_hash"]


def test_stale_plan_on_execution_day_is_not_an_instruction(root, capsys):
    run_due(root, ["demo"], "2026-01-30")
    command(root, capsys, "holdings", "update", "--date", "2026-02-02", "--cash", "110000")
    events = run_due(root, ["demo"], "2026-02-02")["accounts"][0]["events"]
    assert [e["event_type"] for e in events] == ["PLAN_STALE"]
    assert events[0]["payload"]["guidance"] is None


@pytest.mark.parametrize("change", ["nav", "execution", "signal", "future_only"])
def test_execution_rechecks_signal_day_inputs(root, capsys, change):
    command(root, capsys, "quotes", "set", "--date", "2026-01-28", "--price", "f=1.1")
    command(root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "2000",
            "--otc", "f:A=123.4")
    initial = run_due(root, ["demo"], "2026-01-30")
    account_dir = holdings_path(root, "demo").parent
    plan_file = account_dir / "plans/2026-01-30/plan.json"
    before = plan_file.read_bytes()
    signal_dir = initial["signals"][0]["events"][0]["payload"]["signal_dir"]
    signal_file = root / signal_dir / "signal.json"
    signal_before = signal_file.read_bytes()
    if change == "nav":
        command(root, capsys, "quotes", "set", "--date", "2026-01-30", "--price", "f=1.2")
    elif change == "execution":
        with (account_dir / "account.yaml").open("a", encoding="utf8") as f:
            f.write("\nfees: {bps: 8}\n")
    else:
        panel = root / "examples/fixtures/panel.csv"
        prices = pd.read_csv(panel, index_col="date")
        day = "2026-01-29" if change == "signal" else "2026-02-02"
        prices.loc[day, "A"] *= 1.02
        prices.to_csv(panel)
        if change == "future_only":
            command(root, capsys, "quotes", "set", "--date", "2026-02-02", "--price", "f=1.2")
    events = run_due(root, ["demo"], "2026-02-02")["accounts"][0]["events"]
    expected = "EXECUTION_DUE" if change == "future_only" else "PLAN_STALE"
    assert [event["event_type"] for event in events] == [expected]
    assert (events[0]["payload"]["guidance"] is not None) == (expected == "EXECUTION_DUE")
    assert plan_file.read_bytes() == before
    assert signal_file.read_bytes() == signal_before


def test_stale_nav_is_visible_in_report_but_blocks_plan_and_reminders(root, capsys):
    command(root, capsys, "quotes", "set", "--date", "2026-01-27", "--price", "f=1.1")
    command(root, capsys, "holdings", "set", "--date", "2026-01-05", "--cash", "2000",
            "--otc", "f:A=123.4")
    assert main(["--root", str(root), "report", "--account", "demo", "--as-of", "2026-01-30"]) == 0
    report = capsys.readouterr().out
    assert "DATA_STALE" in report and "2026-01-27" in report and "135.74" in report
    with pytest.raises(InvVolError, match="DATA_STALE"):
        build_account_plan(root, "demo", "2026-01-30")
    result = run_due(root, ["demo"], "2026-01-30")
    assert [e["event_type"] for e in result["signals"][0]["events"]] == ["SIGNAL_DUE"]
    assert [e["event_type"] for e in result["accounts"][0]["events"]] == ["DATA_STALE"]

    command(root, capsys, "quotes", "set", "--date", "2026-01-28", "--price", "f=1.1")
    result = run_due(root, ["demo"], "2026-01-30")
    assert [e["event_type"] for e in result["accounts"][0]["events"]] == ["PLAN_DUE"]
    path = holdings_path(root, "demo").with_name("quotes.json")
    quotes = json.loads(path.read_text(encoding="utf8"))
    del quotes["f"]["2026-01-28"]
    path.write_text(json.dumps(quotes), encoding="utf8")
    events = run_due(root, ["demo"], "2026-02-02")["accounts"][0]["events"]
    assert [e["event_type"] for e in events] == ["DATA_STALE"]
    assert events[0]["payload"]["guidance"] is None


def test_holiday_does_not_age_quotes_but_missing_next_session_does():
    panel = pd.DataFrame({"A": [10., 11.], "B": [12., float("nan")]},
                         index=pd.to_datetime(["2026-01-30", "2026-02-02"]))
    holdings = make_holdings("2026-01-30", 100, {"B": 10}, products={
        "etf": {"asset": "A", "kind": "exchange", "as_of": "2026-01-30", "amount": 100},
    })
    quotes = {"etf": {"2026-01-30": 20.}}
    friday = value_portfolio(holdings, ["A", "B"], panel, "2026-01-30", quotes=quotes)
    weekend = value_portfolio(holdings, ["A", "B"], panel, "2026-02-01", quotes=quotes,
                              require_fresh=True)
    assert weekend["equity"] == friday["equity"]
    monday = value_portfolio(holdings, ["A", "B"], panel, "2026-02-02", quotes=quotes)
    assert monday["equity"] == friday["equity"]
    assert monday["prices"] == {"A": 11., "B": 12.}
    stale = [line for line in monday["warnings"] if line.startswith("DATA_STALE")]
    assert len(stale) == 2
    assert all("2026-01-30" in line for line in stale)


def test_small_deposit_and_unsettled_withdrawal():
    view = dict(values={"A": 10, "B": 10, "CASH": 0}, available=0,
                pending={}, products=[], warnings=[])
    targets = {"A": .5, "B": .5, "CASH": 0}
    result = amounts(view, targets, change=.03)
    assert sorted(r["adjustment"] for r in result["rows"]) == [.01, .02]
    view["pending"] = {"p": {"asset": "A", "kind": "buy", "amount": 10}}
    result = amounts(view, targets, change=-20)
    assert result["cash_shortfall"] == 10
    assert result["rows"][0]["adjustment"] == 0


def test_no_trade_plan_can_be_confirmed_executed_without_cash_or_positions(tmp_path, capsys):
    from ivw.config import load_account
    from ivw.holdings import holdings_path
    from ivw.planner import load_plan

    repo = make_repo(tmp_path / "empty_plan", capital=1000.0, start="2025-12-01", periods=80, vary=True)
    account, _, _ = load_account(repo, "demo")
    plan_dir = repo / "accounts" / "demo" / "plans" / "2026-01-30"
    plan_dir.mkdir(parents=True)
    plan = {
        "schema_version": "4.0",
        "mode": "lots",
        "orders": [],
        "shortfalls": [],
        "effective_date": "2026-02-02",
        "signal_date": "2026-01-30",
        "strategy_hash": account.spec.strategy_hash,
        "plan_hash": "no-trade-plan",
        "guidance": {"rows": []},
        "targets": {},
        "warnings": [],
    }
    (plan_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    assert main([
        "--root", str(repo), "holdings", "confirm", "--account", "demo",
        "--date", "2026-02-02", "--status", "executed",
    ]) == 0
    capsys.readouterr()
    holdings = load_holdings(holdings_path(repo, "demo"))
    assert holdings.confirmed(load_plan(plan_dir))
    assert holdings.confirmation["status"] == "executed"


def test_update_quotes_locks_and_writes_atomically(tmp_path):
    from ivw.locks import file_lock

    directory = tmp_path / "account"
    directory.mkdir()
    with file_lock(directory / ".quotes.lock"):
        with pytest.raises(InvVolError) as error:
            update_quotes(directory, "2026-01-30", ["fund=1.2"], {})
        assert error.value.code == "QUOTES_BUSY"
    assert not (directory / "quotes.json").exists()

    changed = update_quotes(directory, "2026-01-30", ["fund=1.2"], {})
    assert changed == {"fund": "2026-01-30"}
    assert load_quotes(directory)["fund"]["2026-01-30"] == pytest.approx(1.2)
