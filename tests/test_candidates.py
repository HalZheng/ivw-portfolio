import json
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml
from helpers_backtest import empty_actions, sessions

from ivw.backtest import _target_weights, load_backtest_config, run_backtest, with_preset
from ivw.cli import main
from ivw.config import PRESET_ALIASES, load_account, load_strategy_spec
from ivw.data import sha256_file
from ivw.errors import InvVolError
from ivw.observe import CANDIDATES, observe
from ivw.regimes import regime_weights
from ivw.strategy import compute_targets, weights_from_vol

ROOT = Path(__file__).resolve().parents[1]


def test_default_preset_matches_demo_and_explicit_default():
    path = ROOT / "config/backtest.yaml"
    default = load_backtest_config(path)
    assert default.preset == load_account(ROOT, "demo")[0].preset == "guard-4-515450-erp"
    assert default == with_preset(load_backtest_config(path, apply_preset=False), ROOT, "guard-4-515450-erp")


def test_guard_cash_preset_is_a_distinct_public_signal():
    spec = load_strategy_spec(ROOT, "guard-cash-4")
    base = load_strategy_spec(ROOT, "guard-4")
    assert spec.strategy.hot_cash_weight == pytest.approx(.55)
    assert base.strategy.hot_cash_weight == pytest.approx(.10)
    assert spec.universe == ("511270", "515450", "518880", "513100")
    assert base.universe == ("511270", "512890", "518880", "513100")
    assert spec.schedule == base.schedule
    assert spec.strategy_hash != base.strategy_hash


def test_backtest_cash_variant_keeps_hot_defense_and_changes_fingerprint():
    base = load_backtest_config(ROOT / "config/backtest.yaml", apply_preset=False)
    ten = with_preset(base, ROOT, "guard-cash-4")
    zero = with_preset(base, ROOT, "guard-cash-4", target_cash_weight=0.0)

    assert zero.strategy.target_cash_weight == pytest.approx(0.0)
    assert zero.strategy.min_cash_ratio == pytest.approx(0.0)
    assert zero.strategy.hot_cash_weight == pytest.approx(.55)
    assert zero.config_hash != ten.config_hash


def test_preset_variant_can_lower_target_cash_with_hot_defense(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    path = tmp_path / "config" / "presets" / "guard-cash-4.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["strategy"]["target_cash_weight"] = 0.0
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    variant = load_strategy_spec(tmp_path, "guard-cash-4")
    base = load_strategy_spec(ROOT, "guard-cash-4")

    assert variant.strategy.target_cash_weight == pytest.approx(0.0)
    assert variant.strategy.hot_cash_weight == pytest.approx(.55)
    assert variant.strategy_hash != base.strategy_hash
    day = pd.Timestamp("2026-01-30")
    out = compute_targets(variant, prices(), empty_actions(), day).weights
    assert out.get("CASH", 0.0) == pytest.approx(0.0)
    assert sum(out.values()) == pytest.approx(1.0)


@pytest.mark.parametrize("old,new", PRESET_ALIASES.items())
def test_legacy_names_keep_their_own_identity(tmp_path, old, new):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    account = tmp_path / "accounts/demo"
    account.mkdir(parents=True)
    (account / "account.yaml").write_text(f"preset: {old}\n", encoding="utf8")
    legacy = load_strategy_spec(tmp_path, old)
    current = load_strategy_spec(tmp_path, new)
    assert legacy.strategy == current.strategy == load_account(tmp_path, "demo")[0].strategy
    assert legacy.universe == current.universe
    assert legacy.preset == old
    path = tmp_path / "config/backtest.yaml"
    original = with_preset(load_backtest_config(path, apply_preset=False), tmp_path, old)
    assert original.config_hash == with_preset(load_backtest_config(path), tmp_path, old).config_hash
    first = snapshot(tmp_path, "2026-01-30")
    assert observe(tmp_path, old, first)["preset"] == old


def prices(start="2025-01-02"):
    index = sessions(start, "2026-12-31")
    rng = np.random.default_rng(101)
    returns = rng.normal(0, [.001, .015, .017, .013, .012, .016, .016], size=(len(index), 7))
    return pd.DataFrame(10 * np.cumprod(1 + returns, axis=0), index=index,
                        columns=["511270", "512890", "518880", "513100", "159985", "561580", "515450"])


@pytest.mark.parametrize("preset", CANDIDATES)
def test_candidate_matches_backtest_and_ignores_future(preset):
    panel = prices()
    stamp = pd.Timestamp("2026-01-30")
    spec = load_strategy_spec(ROOT, preset)
    cfg = with_preset(load_backtest_config(ROOT / "config/backtest.yaml"), ROOT, preset)
    frozen = compute_targets(spec, panel.loc[:stamp], empty_actions(), stamp)
    panel.loc[panel.index > stamp] *= .2
    assert _target_weights(cfg, panel, empty_actions(), stamp) == pytest.approx(frozen.weights)
    assert sum(frozen.weights.values()) == pytest.approx(1)
    assert frozen.weights["CASH"] == .1
    assert max(frozen.weights.values()) <= .4500001


def test_dynamic_cap_replays_previous_limits():
    panel = prices()
    spec = load_strategy_spec(ROOT, "adaptive-4")
    spec = replace(spec, strategy=replace(spec.strategy, target_vol=.001))
    day = pd.Timestamp("2026-01-30")
    panel = panel.loc[:day]
    with pytest.raises(InvVolError, match="INSUFFICIENT_HISTORY"):
        compute_targets(spec, panel.tail(61), empty_actions(), day)
    assert compute_targets(spec, panel, empty_actions(), day).weights["511270"] == pytest.approx(.45)


def test_fusion_combines_only_the_bond_target():
    panel = prices()
    day = pd.Timestamp("2026-01-30")
    spec = load_strategy_spec(ROOT, "fusion-4")
    adaptive = load_strategy_spec(ROOT, "adaptive-4")
    bond = spec.strategy.bond
    closes = panel.loc[:day, list(spec.universe)]
    with pytest.raises(InvVolError, match="121 closes"):
        compute_targets(spec, closes.tail(120), empty_actions(), day)

    returns = closes.pct_change()
    vol60 = returns.tail(60).std()
    ewma = returns.ewm(halflife=40).std().iloc[-1]
    score = (closes.iloc[-1] / closes.iloc[-121] - 1) / (vol60 * np.sqrt(120))
    anchor_vol = ewma * (1 + .2 * np.tanh(score))
    anchor_vol[bond] *= 4
    anchor_bond = weights_from_vol(anchor_vol, .5, .1)[bond]
    adaptive_bond = compute_targets(adaptive, closes, empty_actions(), day).weights[bond]
    actual = compute_targets(spec, closes, empty_actions(), day).weights
    assert actual[bond] == pytest.approx(.75 * anchor_bond + .25 * adaptive_bond)

    rating = ((closes.iloc[-1] / closes.iloc[-61] - 1) / (vol60 * np.sqrt(60))).drop(bond)
    expected = (ewma.drop(bond) * (1 + .2 * np.tanh(rating - rating.median()))) ** -1.5
    expected = expected / expected.sum() * (.9 - actual[bond])
    assert max(expected) < .45  # This fixture exercises the uncapped relative allocation.
    assert {symbol: actual[symbol] for symbol in expected.index} == pytest.approx(expected.to_dict())


def test_fusion_snapshot_requests_longer_history(monkeypatch):
    requests = []

    def snapshot_request(*args, sessions, **kwargs):
        requests.append(sessions)
        return {}

    monkeypatch.setattr("ivw.service.write_snapshot", snapshot_request)
    args = ["--root", str(ROOT), "data", "snapshot", "--as-of", "2026-01-30", "--preset"]
    assert main([*args, "c0-270"]) == 0
    assert main([*args, "fusion-4"]) == 0
    assert main([*args, "fusion-4", "--sessions", "600"]) == 0
    assert main([*args, "guard-4"]) == 0
    assert main([*args, "guard-nasdaq-4"]) == 0
    assert requests == [120, 500, 600, 500, 500]


def test_nasdaq_guard_uses_full_prior_window_and_keeps_risk_estimates():
    day = pd.Timestamp("2026-01-30")
    spec = load_strategy_spec(ROOT, "guard-nasdaq-4")
    base = load_strategy_spec(ROOT, "guard-4")
    assert spec.strategy_hash != base.strategy_hash
    closes = prices("2024-01-02").loc[:day, list(spec.universe)].tail(311)
    daily = closes.pct_change().iloc[1:]
    symbol = "513100"
    daily.loc[daily.index[-60:], symbol] *= .6
    calm = pd.concat([closes.iloc[:1], (1 + daily).cumprod() * closes.iloc[0]])

    def targets(profile, panel):
        return compute_targets(profile, panel, empty_actions(), day)

    tilted = targets(spec, calm)
    regular = targets(base, calm)
    other = "518880"
    assert tilted.weights[symbol] / tilted.weights[other] == pytest.approx(
        regular.weights[symbol] / regular.weights[other] / .70
    )
    assert tilted.weights[spec.strategy.bond] == regular.weights[base.strategy.bond]
    assert tilted.volatility_annualized == regular.volatility_annualized
    assert targets(spec, calm.tail(310)).weights == targets(base, calm.tail(310)).weights

    daily.loc[daily.index[-60:], symbol] *= 5
    hot = pd.concat([closes.iloc[:1], (1 + daily).cumprod() * closes.iloc[0]])
    assert targets(spec, hot).weights == targets(base, hot).weights


def test_nasdaq_guard_requires_nasdaq_in_the_risk_sleeve(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    preset = tmp_path / "config/presets/guard-nasdaq-4.yaml"
    raw = preset.read_text(encoding="utf-8")
    for config in (raw.replace("513100", "159985"), raw.replace('bond: "511270"', 'bond: "513100"')):
        preset.write_text(config, encoding="utf-8")
        with pytest.raises(InvVolError, match="requires 513100 as a non-bond asset"):
            load_strategy_spec(tmp_path, preset.stem)


def test_guard_caps_bonds_on_first_volatility_shock():
    panel = prices().loc[:"2026-01-30"]
    day = panel.index[-1]
    returns = panel.pct_change().fillna(0)
    returns.iloc[-60:, 1:4] *= 4
    shocked = 10 * (1 + returns).cumprod()
    for preset in ("guard-4", "shrink-4", "tail-4"):
        spec = load_strategy_spec(ROOT, preset)
        weights = compute_targets(spec, shocked, empty_actions(), day).weights
        assert weights[spec.strategy.bond] == pytest.approx(.45)
        assert sum(weights.values()) == pytest.approx(1)


def test_regime_requires_simulation_and_uses_nav_through_signal_only():
    spec = load_strategy_spec(ROOT, "regime-4")
    day = pd.Timestamp("2026-01-30")
    with pytest.raises(InvVolError, match="backtest-only"):
        compute_targets(spec, prices(), empty_actions(), day)
    weights = {"bond": .3, "a": .2, "b": .2, "c": .2, "CASH": .1}
    nav = pd.Series([100, 100, 100, 99, 98, 95, 101], index=pd.date_range(end=day + pd.Timedelta(days=1), periods=7))
    assert regime_weights(weights, "bond", "normal", nav, 100, day)["bond"] == .45
    assert regime_weights(weights, "bond", "normal", nav, 100, nav.index[0])["bond"] == .25

    cfg = with_preset(load_backtest_config(ROOT / "config/backtest.yaml"), ROOT, "regime-4")
    cfg = replace(cfg, start=pd.Timestamp("2026-02-02"), end=pd.Timestamp("2026-05-29"))
    panel = prices()
    full = run_backtest(cfg, panel, panel, empty_actions(), "test")
    cut = pd.Timestamp("2026-04-15")
    prefix = panel.loc[:cut]
    short = run_backtest(replace(cfg, end=cut), prefix, prefix, empty_actions(), "test")
    assert not short.trades.empty
    pd.testing.assert_series_equal(full.equity.loc[:cut], short.equity)


def test_execution_gap_and_attribution():
    close = prices()
    base_cfg = load_backtest_config(ROOT / "config/backtest.yaml")
    cfg = replace(base_cfg,
                  start=pd.Timestamp("2026-02-02"), end=pd.Timestamp("2026-02-05"), end_latest=False,
                  schedule=replace(base_cfg.schedule, execute="next_open"))
    op = close.copy()
    op.loc[cfg.start, "511270"] *= .8
    actions = pd.DataFrame([dict(symbol="511270", ex_date=pd.Timestamp("2026-02-03"),
                                 type="cash_dividend", cash_per_share=.1, ratio=None)])
    normal = run_backtest(cfg, close, op, actions, "test")
    frozen = run_backtest(cfg, close, op, actions, "test", freeze_orders=True)
    late = run_backtest(cfg, close, op, actions, "test", execution_delay=1)
    assert normal.final_state["positions"]["511270"] > frozen.final_state["positions"]["511270"]
    assert late.trades.date.unique().tolist() == ["2026-02-03"]
    assert normal.final_state["dividends"] > 0 and late.final_state["dividends"] == 0
    for result in (normal, frozen, late):
        assert result.attribution.pnl.sum() == pytest.approx(result.equity.iloc[-1] - cfg.initial_cash)
        assert result.attribution.risk_share.sum() == pytest.approx(1)
        assert result.attribution.loc["CASH", "pnl"] == pytest.approx(
            result.final_state["cash_interest"], abs=.005)


def snapshot(root, date, change=1.):
    path = root / "data/snapshot/latest"
    path.mkdir(parents=True, exist_ok=True)
    close = prices().loc[:date]
    close.iloc[-1] *= change
    bars = close.rename_axis("date").stack().rename("close").reset_index()
    bars.columns = ["date", "symbol", "close"]
    bars["open"] = bars.close
    bars.to_csv(path / "bars.csv", index=False)
    empty_actions().to_csv(path / "actions.csv", index=False)
    hashes = {k: sha256_file(path / f"{k}.csv") for k in ("bars", "actions")}
    (path / "meta.json").write_text(json.dumps(dict(asof=date, snapshot_id=date, sha256=hashes)))
    return pd.Timestamp(date, tz="Asia/Shanghai") + pd.Timedelta(hours=16)


@pytest.mark.parametrize(
    "preset", ("balanced-5", "fusion-4", "guard-4", "guard-nasdaq-4", "shrink-4", "tail-4"),
)
def test_forward_freezes_then_executes_once(tmp_path, preset):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    first = snapshot(tmp_path, "2026-01-30")
    with pytest.raises(InvVolError, match="NOT_CLOSED"):
        observe(tmp_path, preset, first - pd.Timedelta(hours=2))
    mark = observe(tmp_path, preset, first)
    assert mark["targets"] and "equity" not in mark
    assert observe(tmp_path, preset, first) == mark
    second = snapshot(tmp_path, "2026-02-02")
    next_mark = observe(tmp_path, preset, second)
    assert next_mark["targets"] is None and next_mark["equity"] > 0
    assert next_mark["previous"]
    path = tmp_path / "out/forward" / preset / "2026-02-02"
    assert pd.read_csv(path / "trades.csv").signal_date.unique().tolist() == ["2026-01-30"]

    manifest = json.loads((tmp_path / "docs/forward-manifest.json").read_text(encoding="utf-8"))
    entries = [item for item in manifest["records"] if item["preset"] == preset]
    assert [item["date"] for item in entries] == ["2026-01-30", "2026-02-02"]
    for entry in entries:
        record_path = tmp_path / "out/forward" / preset / entry["date"] / "record.json"
        assert entry["record_hash"] == sha256_file(record_path)
    # Identical archived inputs are shared through the content-addressed store.
    objects = list((tmp_path / "out/forward/.objects").iterdir())
    assert len(objects) < 6

    manifest = json.loads((tmp_path / "docs/forward-manifest.json").read_text(encoding="utf-8"))
    entries = [item for item in manifest["records"] if item["preset"] == preset]
    assert [item["date"] for item in entries] == ["2026-01-30", "2026-02-02"]
    for entry in entries:
        record_path = tmp_path / "out/forward" / preset / entry["date"] / "record.json"
        assert entry["record_hash"] == sha256_file(record_path)
    # Identical archived inputs are shared through the content-addressed store.
    objects = list((tmp_path / "out/forward/.objects").iterdir())
    assert len(objects) < 6
    snapshot(tmp_path, "2026-02-02", 1.1)
    with pytest.raises(InvVolError, match="OBSERVATION_CONFLICT"):
        observe(tmp_path, preset, second)
    restarted = observe(tmp_path, preset, snapshot(tmp_path, "2026-03-02"))
    assert restarted["targets"] is None
    assert restarted["previous"] is None
    assert restarted["gap"]["after"] == "2026-02-02"
    assert restarted["gap"]["missed_signals"] == ["2026-02-27"]
    # Forward tracking continues on a fresh chain segment after a missed month.
    continued = observe(tmp_path, preset, snapshot(tmp_path, "2026-03-03"))
    assert continued["previous"] and continued["targets"] is None
    assert continued.get("gap") is None


def test_observe_updates_default_preset_observation_count(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    (tmp_path / "docs").mkdir()
    decision_path = tmp_path / "docs" / "default-preset.json"
    decision_path.write_text(
        json.dumps({
            "default_preset": "guard-4-515450",
            "evidence": {"prospective_observations": 0},
        }),
        encoding="utf-8",
    )
    observe(tmp_path, "guard-4-515450", snapshot(tmp_path, "2026-01-30"))
    decision = json.loads(decision_path.read_text(encoding="utf-8"))
    assert decision["evidence"]["prospective_observations"] == 1

    observe(tmp_path, "adaptive-4", snapshot(tmp_path, "2026-01-30"))
    decision = json.loads(decision_path.read_text(encoding="utf-8"))
    assert decision["evidence"]["prospective_observations"] == 1


def test_observe_resumes_after_missed_signal_and_rebuilds_equity(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    preset = "guard-4"
    observe(tmp_path, preset, snapshot(tmp_path, "2026-01-30"))
    restarted = observe(tmp_path, preset, snapshot(tmp_path, "2026-03-02"))
    assert restarted["gap"]["missed_signals"] == ["2026-02-27"]
    observe(tmp_path, preset, snapshot(tmp_path, "2026-03-31"))
    resumed = observe(tmp_path, preset, snapshot(tmp_path, "2026-04-01"))
    assert resumed["targets"] is None and resumed["equity"] > 0


def test_last_calendar_day_can_freeze_without_future_session(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    # Freeze a real calendar boundary with synthetic inputs.
    end = snapshot(tmp_path, "2026-12-31")
    assert observe(tmp_path, "adaptive-4", end)["targets"]


def test_observe_all_candidates_calls_every_preset(tmp_path, capsys, monkeypatch):
    import ivw.cli as cli_module

    calls = []

    def fake_observe(root, preset, now):
        calls.append(preset)
        return {"preset": preset}

    monkeypatch.setattr(cli_module, "observe", fake_observe)
    assert main(["--root", str(tmp_path), "observe", "--all-candidates"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert calls == list(CANDIDATES)
    assert set(payload["presets"]) == set(CANDIDATES)
