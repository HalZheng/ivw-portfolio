"""Default preset = guard-4-515450-erp (2026-12-29 revert to dividend-only ERP) with checked evidence."""

from __future__ import annotations

import json
from dataclasses import replace
import numpy as np
import pytest
from pathlib import Path

from ivw.backtest import load_backtest_config
from ivw.config import load_account, load_strategy_spec
from ivw.macro import erp_percentile_q, input_path, load_spread
from ivw.observe import CANDIDATES

ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def spec_schedule_execute(root: Path, preset: str) -> str:
    return load_strategy_spec(root, preset).schedule.execute


def test_default_is_erp_preset_and_matches_demo_config():
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]
    assert decision["schema_version"] == "2.5"
    assert decision["execution_basis"] == "next_close"
    assert spec_schedule_execute(ROOT, decision["default_preset"]) == "next_close"
    assert decision["default_preset"] == "guard-4-515450-erp"
    assert decision["role"] == "default"
    assert decision["default_preset"] in CANDIDATES

    preset_path = ROOT / "config" / "presets" / f"{decision['default_preset']}.yaml"
    assert preset_path.is_file()
    spec = load_strategy_spec(ROOT, decision["default_preset"])
    config = load_backtest_config(ROOT / "config" / "backtest.yaml")
    account = load_account(ROOT, "demo")[0]
    assert config.preset == decision["default_preset"] == account.preset
    assert spec.universe == config.universe == account.universe
    assert spec.universe == ("511270", "515450", "518880", "513100")
    assert spec.strategy.type == rule["overlay"] == "erp_guard"
    assert {
        "erp_window": spec.strategy.erp_window,
        "erp_smooth": spec.strategy.erp_smooth,
        "erp_lambda": spec.strategy.erp_lambda,
        "erp_scope": spec.strategy.erp_scope,
    } == rule["overlay_params"]
    assert spec.strategy.erp_scope == "dividend"

    # Identical to guard-4-515450 apart from the ERP overlay type.
    base = load_strategy_spec(ROOT, rule["base_preset"])
    assert spec.schedule == base.schedule
    assert spec.universe == base.universe
    assert replace(spec.strategy, type=base.strategy.type) == base.strategy
    assert spec.strategy_hash != base.strategy_hash


def test_all_risky_candidate_preset_is_separate_and_same_params():
    default = load_strategy_spec(ROOT, "guard-4-515450-erp")
    candidate = load_strategy_spec(ROOT, "guard-4-515450-erp-all")
    assert default.strategy.erp_scope == "dividend"
    assert candidate.strategy.erp_scope == "all_risky"
    assert candidate.strategy.type == "erp_guard"
    assert candidate.universe == default.universe
    assert replace(candidate.strategy, erp_scope="dividend") == default.strategy
    assert candidate.strategy_hash != default.strategy_hash


def test_default_evidence_matches_committed_results():
    decision = _load(ROOT / "docs" / "default-preset.json")
    ev = decision["evidence"]
    recorded = _load(ROOT / "docs" / "preset-results.json")["presets"]
    preset = decision["default_preset"]
    assert recorded[preset] == {
        "annual_pct": ev["main"]["default_annual_pct"],
        "max_drawdown_pct": ev["main"]["default_max_drawdown_pct"],
        "v4": ev["main"]["default_v4"],
    }
    assert recorded[decision["rule"]["base_preset"]] == {
        "annual_pct": ev["main"]["base_annual_pct"],
        "max_drawdown_pct": ev["main"]["base_max_drawdown_pct"],
        "v4": ev["main"]["base_v4"],
    }
    assert ev["main"]["default_v4"] > ev["main"]["base_v4"]
    early = ev["early_proxy"]
    assert early is not None
    assert early["default_v4"] > early["base_v4"]
    assert early["default_annual_pct"] > early["base_annual_pct"]
    yearly = ev["yearly_return_diff_pp"]
    assert sum(v > 0 for v in yearly.values()) > len(yearly) / 2

    candidate = ev["all_risky_candidate"]
    assert candidate["preset"] == "guard-4-515450-erp-all"
    assert recorded[candidate["preset"]] == {
        "annual_pct": candidate["main_annual_pct"],
        "max_drawdown_pct": candidate["main_max_drawdown_pct"],
        "v4": candidate["main_v4"],
    }
    assert candidate["external_passed"] is False
    assert all(v < 0 for v in (candidate["external_dv4_vs_guard4"]["us_ief"],
                               candidate["external_dv4_vs_guard4"]["cn_2005_2014"]))


def test_erp_macro_input_and_signal_are_present():
    path = input_path()
    assert path.is_file()
    spread = load_spread()
    assert len(spread) > 4000
    assert spread.index[-1] >= spread.index.max()
    q = erp_percentile_q(spread.index[-1], 1250, 4)
    assert q is not None and -1.0 <= q <= 1.0


def test_forward_manifest_matches_default_observation_count():
    decision = _load(ROOT / "docs" / "default-preset.json")
    manifest = _load(ROOT / "docs" / "forward-manifest.json")
    entries = [e for e in manifest.get("records", [])
               if e.get("preset") == decision["default_preset"]]
    assert decision["evidence"]["prospective_observations"] == len(entries)


def test_default_erp_overlay_tilts_only_dividend_against_bond():
    from ivw.strategy import _erp_overlay

    spec = load_strategy_spec(ROOT, "guard-4-515450-erp")
    weights = {"511270": 0.30, "515450": 0.22, "518880": 0.22, "513100": 0.16, "CASH": 0.10}
    day = load_spread().index[-1]
    q = erp_percentile_q(day, spec.strategy.erp_window, spec.strategy.erp_smooth)
    assert q is not None and q != 0
    out = _erp_overlay(weights, day, spec.strategy)
    assert sum(out.values()) == pytest.approx(1.0)
    assert out["CASH"] == pytest.approx(0.10)
    assert max(out[s] for s in ("511270", "515450", "518880", "513100")) <= 0.45 + 1e-9
    # 红利与债券的相对比例按 exp(2λq) 倾斜；黄金与纳指不施加乘数（彼此比例不变）
    assert (out["515450"] / out["511270"]) / (weights["515450"] / weights["511270"]) == pytest.approx(
        float(np.exp(2 * spec.strategy.erp_lambda * q))
    )
    assert (out["518880"] / out["513100"]) == pytest.approx(weights["518880"] / weights["513100"])


def test_candidate_erp_overlay_tilts_all_risky_assets_against_bond():
    from ivw.strategy import _erp_overlay

    spec = load_strategy_spec(ROOT, "guard-4-515450-erp-all")
    weights = {"511270": 0.30, "515450": 0.22, "518880": 0.22, "513100": 0.16, "CASH": 0.10}
    day = load_spread().index[-1]
    q = erp_percentile_q(day, spec.strategy.erp_window, spec.strategy.erp_smooth)
    assert q is not None and q != 0
    out = _erp_overlay(weights, day, spec.strategy)
    assert sum(out.values()) == pytest.approx(1.0)
    assert out["CASH"] == pytest.approx(0.10)
    assert max(out[s] for s in ("511270", "515450", "518880", "513100")) <= 0.45 + 1e-9
    for asset in ("515450", "518880", "513100"):
        ratio = (out[asset] / out["511270"]) / (weights[asset] / weights["511270"])
        assert ratio == pytest.approx(float(np.exp(2 * spec.strategy.erp_lambda * q)))
    assert (out["518880"] / out["513100"]) == pytest.approx(weights["518880"] / weights["513100"])


def test_erp_overlay_rejects_unknown_scope():
    from ivw.errors import InvVolError
    from ivw.strategy import _erp_overlay

    spec = load_strategy_spec(ROOT, "guard-4-515450-erp")
    weights = {"511270": 0.30, "515450": 0.22, "518880": 0.22, "513100": 0.16, "CASH": 0.10}
    day = load_spread().index[-1]
    bogus = replace(spec.strategy, erp_scope="bogus")
    with pytest.raises(InvVolError) as error:
        _erp_overlay(weights, day, bogus)
    assert error.value.code == "CONFIG_INVALID"
