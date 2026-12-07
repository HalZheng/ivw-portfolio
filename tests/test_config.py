"""Configuration loading and validation boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from helpers_repo import make_repo

from ivw.config import load_account, load_assets, load_system
from ivw.errors import InvVolError


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_load_system_defaults_and_missing(tmp_path):
    root = make_repo(tmp_path)
    system = load_system(root)
    assert system.db == "data/market.db"
    assert system.snapshot_dir == "data/snapshot/latest"
    assert system.history_start == "2020-01-01"
    assert system.strict_verify is False
    assert system.snapshot_sessions == 120

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(InvVolError) as error:
        load_system(empty)
    assert error.value.code == "CONFIG_MISSING"


def test_load_system_requires_panel_and_actions(tmp_path):
    root = make_repo(tmp_path)
    _write_yaml(root / "config" / "system.yaml", {"data": {"panel": "x.csv"}})
    with pytest.raises(InvVolError) as error:
        load_system(root)
    assert error.value.code == "CONFIG_INVALID"


def test_load_assets_and_invalid_mapping(tmp_path):
    root = make_repo(tmp_path)
    assets = load_assets(root)
    assert set(assets) == {"A", "B"}
    assert assets["A"].exchange == "SH"
    assert assets["A"].price_mode == "raw_plus_dividends"
    assert assets["A"].currency == "CNY"

    _write_yaml(root / "config" / "assets.yaml", {"assets": {"A": "not-a-mapping"}})
    with pytest.raises(InvVolError) as error:
        load_assets(root)
    assert error.value.code == "CONFIG_INVALID"


def test_asset_metadata_rejects_unsupported_modes(tmp_path):
    root = make_repo(tmp_path)
    assets_path = root / "config" / "assets.yaml"
    original = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    cases = [
        ({"exchange": "HK"}, "CONFIG_INVALID"),
        ({"price_mode": "qfq"}, "NOT_IMPLEMENTED"),
        ({"currency": "USD"}, "NOT_IMPLEMENTED"),
    ]
    for override, expected in cases:
        data = {"assets": {symbol: {**item, **override} for symbol, item in original["assets"].items()}}
        _write_yaml(assets_path, data)
        with pytest.raises(InvVolError) as error:
            load_assets(root)
        assert error.value.code == expected, override


def test_account_id_validation(tmp_path):
    root = make_repo(tmp_path)
    with pytest.raises(InvVolError) as error:
        load_account(root, "BAD_ID")
    assert error.value.code == "CONFIG_INVALID"


def test_universe_duplicates_and_unknown_asset(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    _write_yaml(preset_path, {**original, "universe": ["A", "A"]})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"

    _write_yaml(preset_path, {**original, "universe": ["A", "ZZZ"]})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "ASSET_UNKNOWN"


def test_universe_needs_two_assets(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    _write_yaml(preset_path, {**original, "universe": ["A"]})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"


def test_account_cannot_declare_its_own_universe(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    _write_yaml(account_path, {**original, "universe": ["A", "B"]})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"
    assert "config/presets/test.yaml" in error.value.message


def test_strategy_bounds(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    cases = [
        ({"lookback": 19}, "CONFIG_INVALID"),
        ({"max_weight": 0.4}, "CONFIG_INVALID"),
        ({"target_cash_weight": 1.0}, "CONFIG_INVALID"),
        ({"min_cash_ratio": 0.2}, "CONFIG_INVALID"),
        ({"execution_buffer": 0.06}, "CONFIG_INVALID"),
        ({"type": "other"}, "NOT_IMPLEMENTED"),
        ({"cap_basis": "total"}, "NOT_IMPLEMENTED"),
    ]
    for override, expected in cases:
        data = {**original, "strategy": {**original["strategy"], **override}}
        _write_yaml(preset_path, data)
        with pytest.raises(InvVolError) as error:
            load_account(root, "demo")
        assert error.value.code == expected, override


def test_schedule_bounds(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    _write_yaml(preset_path, {**original, "schedule": {**original["schedule"], "unit": "week"}})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"


def test_unimplemented_schedule_is_rejected_at_load(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    for override in ({"anchor": "nth"}, {"every": 2}):
        data = {**original, "schedule": {**original["schedule"], **override}}
        _write_yaml(preset_path, data)
        with pytest.raises(InvVolError) as error:
            load_account(root, "demo")
        assert error.value.code in {"CONFIG_INVALID", "NOT_IMPLEMENTED"}, override


def test_preset_deep_merge_with_account_override(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))
    _write_yaml(account_path, {**original, "strategy": {"lookback": 30}})
    account, _, _ = load_account(root, "demo")
    assert account.strategy.lookback == 30
    assert account.strategy.max_weight == pytest.approx(0.6)
    assert account.fees.bps == pytest.approx(5.0)


def test_account_data_source_default_and_validation(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    account, _, _ = load_account(root, "demo")
    assert account.data_source == "fixture"

    _write_yaml(account_path, {**original, "data_source": "snapshot"})
    account, _, _ = load_account(root, "demo")
    assert account.data_source == "snapshot"

    _write_yaml(account_path, {**original, "data_source": "broker"})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"
