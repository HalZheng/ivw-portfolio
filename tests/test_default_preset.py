"""Default preset = guard-4-515450-erp (2026-12-28 user decision) with checked evidence."""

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


def test_default_is_erp_preset_and_matches_demo_config():
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]
    assert decision["schema_version"] == "2.3"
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
    } == rule["overlay_params"]

    # Identical to guard-4-515450 apart from the ERP overlay type.
    base = load_strategy_spec(ROOT, rule["base_preset"])
    assert spec.schedule == base.schedule
    assert spec.universe == base.universe
    assert replace(spec.strategy, type=base.strategy.type) == base.strategy
    assert spec.strategy_hash != base.strategy_hash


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


def test_erp_overlay_moves_all_risky_assets_against_bond_without_breaking_budget():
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
    for asset in ("515450", "518880", "513100"):
        ratio = (out[asset] / out["511270"]) / (weights[asset] / weights["511270"])
        assert ratio == pytest.approx(float(np.exp(2 * spec.strategy.erp_lambda * q)))
    assert (out["518880"] / out["513100"]) == pytest.approx(weights["518880"] / weights["513100"])
