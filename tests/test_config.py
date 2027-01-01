"""Configuration loading and validation boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from helpers_repo import make_repo

from ivw.config import load_account, load_assets, load_strategy_spec, load_system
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


def test_asset_metadata_rejects_unknown_keys(tmp_path):
    root = make_repo(tmp_path)
    path = root / "config" / "assets.yaml"
    original = yaml.safe_load(path.read_text(encoding="utf-8"))
    data = {"assets": {symbol: {**item, "lot": 100} for symbol, item in original["assets"].items()}}
    _write_yaml(path, data)
    with pytest.raises(InvVolError) as error:
        load_assets(root)
    assert error.value.code == "CONFIG_INVALID"
    assert "lot" in error.value.message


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
        ({"min_cash_ratio": 1.0}, "CONFIG_INVALID"),
        ({"min_cash_ratio": -0.1}, "CONFIG_INVALID"),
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


def test_account_cannot_override_public_strategy_parameters(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    public = [
        {"strategy": {"type": "inverse_vol"}},
        {"strategy": {"lookback": 30}},
        {"strategy": {"max_weight": 0.7}},
        {"strategy": {"cap_basis": "invested"}},
        {"schedule": {"anchor": "first"}},
    ]
    for override in public:
        _write_yaml(account_path, {**original, **override})
        with pytest.raises(InvVolError) as error:
            load_account(root, "demo")
        assert error.value.code == "CONFIG_INVALID", override
        assert "config/presets/test.yaml" in error.value.message, override


def test_account_can_override_personal_cash_constraints(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    account, _, _ = load_account(root, "demo")
    _write_yaml(
        account_path,
        {**original, "strategy": {"min_cash_ratio": 0.05, "execution_buffer": 0.004}},
    )
    personal, _, _ = load_account(root, "demo")

    assert personal.strategy.min_cash_ratio == pytest.approx(0.05)
    assert personal.strategy.execution_buffer == pytest.approx(0.004)
    assert personal.strategy.lookback == account.strategy.lookback
    assert personal.spec == account.spec
    assert personal.execution_hash != account.execution_hash


def test_account_can_override_target_cash_weight_as_variant(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    account, _, _ = load_account(root, "demo")
    _write_yaml(account_path, {**original, "strategy": {"target_cash_weight": 0.0}})
    variant, _, _ = load_account(root, "demo")

    assert variant.strategy.target_cash_weight == pytest.approx(0.0)
    assert variant.strategy.min_cash_ratio == pytest.approx(0.0)
    assert variant.spec.strategy.target_cash_weight == pytest.approx(0.0)
    assert variant.spec.strategy_hash != account.spec.strategy_hash
    assert variant.spec.preset == account.spec.preset
    assert variant.config_hash != account.config_hash

    _write_yaml(
        account_path,
        {**original, "strategy": {"target_cash_weight": 0.0, "min_cash_ratio": 0.05}},
    )
    floored, _, _ = load_account(root, "demo")
    assert floored.strategy.target_cash_weight == pytest.approx(0.0)
    assert floored.strategy.min_cash_ratio == pytest.approx(0.05)
    assert floored.spec.strategy.target_cash_weight == pytest.approx(0.0)
    assert floored.spec.strategy_hash == variant.spec.strategy_hash
    assert floored.execution_hash != variant.execution_hash


def test_account_target_cash_override_keeps_preset_floor_when_allowed(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    _write_yaml(account_path, {**original, "strategy": {"target_cash_weight": 0.20}})
    variant, _, _ = load_account(root, "demo")

    assert variant.strategy.target_cash_weight == pytest.approx(0.20)
    assert variant.strategy.min_cash_ratio == pytest.approx(0.10)
    assert variant.spec.strategy.target_cash_weight == pytest.approx(0.20)


def test_preset_floor_may_exceed_target_cash(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    _write_yaml(
        preset_path,
        {**original, "strategy": {**original["strategy"], "target_cash_weight": 0.05,
                                  "min_cash_ratio": 0.10}},
    )
    account, _, _ = load_account(root, "demo")
    assert account.strategy.target_cash_weight == pytest.approx(0.05)
    assert account.strategy.min_cash_ratio == pytest.approx(0.10)


def test_backtest_variant_caps_inherited_floor_at_new_target(tmp_path):
    root = make_repo(tmp_path)
    zero = load_strategy_spec(root, "test", target_cash_weight=0.0)
    assert zero.strategy.target_cash_weight == pytest.approx(0.0)
    assert zero.strategy.min_cash_ratio == pytest.approx(0.0)
    ten = load_strategy_spec(root, "test")
    assert ten.strategy.min_cash_ratio == pytest.approx(0.10)


def test_account_strategy_block_must_be_a_mapping(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    _write_yaml(account_path, {**original, "strategy": "lookback: 30"})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"


def test_account_rejects_unknown_keys(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    _write_yaml(account_path, {**original, "fee": {"bps": 8}})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"
    assert "fee" in error.value.message


def test_account_id_must_match_directory(tmp_path):
    root = make_repo(tmp_path)
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    _write_yaml(account_path, {**original, "id": "other"})
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"


def test_account_spec_equals_preset_spec(tmp_path):
    root = make_repo(tmp_path)
    account, _, _ = load_account(root, "demo")
    assert account.spec == load_strategy_spec(root, "test")
    assert account.spec.data_source == "fixture"


def test_strategy_source_is_read_from_the_preset(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    account_path = root / "accounts" / "demo" / "account.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    account_original = yaml.safe_load(account_path.read_text(encoding="utf-8"))

    _write_yaml(preset_path, {**original, "data_source": "snapshot"})
    spec = load_strategy_spec(root, "test")
    assert spec.data_source == "snapshot"

    account, _, _ = load_account(root, "demo")
    assert account.spec.data_source == "snapshot"
    assert account.data_source == "fixture"

    _write_yaml(
        account_path,
        {key: value for key, value in account_original.items() if key != "data_source"},
    )
    account, _, _ = load_account(root, "demo")
    assert account.data_source == "snapshot"

    _write_yaml(preset_path, {**original, "data_source": "broker"})
    with pytest.raises(InvVolError) as error:
        load_strategy_spec(root, "test")
    assert error.value.code == "CONFIG_INVALID"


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


def test_preset_rejects_unknown_keys_float_integers_and_mismatched_id(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))

    cases = [
        {**original, "bogus": 1},
        {**original, "strategy": {**original["strategy"], "max_weigth": 0.5}},
        {**original, "strategy": {**original["strategy"], "lookback": 20.9}},
        {**original, "preset_id": "other"},
        {**original, "alerts": {"drift": 2}},
        {**original, "alerts": {"other": 0.1}},
    ]
    for data in cases:
        _write_yaml(preset_path, data)
        with pytest.raises(InvVolError) as error:
            load_account(root, "demo")
        assert error.value.code == "CONFIG_INVALID", data


def test_malformed_yaml_is_reported_with_stable_error(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    preset_path.write_text("universe: [A, B\nstrategy: {\n", encoding="utf-8")
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"


def test_system_validates_source_fields_and_requires_bool_strict(tmp_path):
    root = make_repo(tmp_path)
    system_path = root / "config" / "system.yaml"
    original = yaml.safe_load(system_path.read_text(encoding="utf-8"))

    _write_yaml(system_path, {**original, "data": {**original["data"], "primary": "eastmoney"}})
    with pytest.raises(InvVolError) as error:
        load_system(root)
    assert error.value.code == "NOT_IMPLEMENTED"

    _write_yaml(system_path, {**original, "data": {**original["data"], "verify": "other"}})
    with pytest.raises(InvVolError) as error:
        load_system(root)
    assert error.value.code == "NOT_IMPLEMENTED"

    _write_yaml(system_path, {**original, "data": {**original["data"], "strict_verify": "yes"}})
    with pytest.raises(InvVolError) as error:
        load_system(root)
    assert error.value.code == "CONFIG_INVALID"

    _write_yaml(system_path, {**original, "data": {**original["data"], "strict_verify": True}})
    assert load_system(root).strict_verify is True


def test_max_order_pct_below_min_trade_is_rejected(tmp_path):
    root = make_repo(tmp_path)
    preset_path = root / "config" / "presets" / "test.yaml"
    original = yaml.safe_load(preset_path.read_text(encoding="utf-8"))
    data = {**original, "execution": {**original["execution"], "min_trade": 0.005, "max_order_pct": 0.001}}
    _write_yaml(preset_path, data)
    with pytest.raises(InvVolError) as error:
        load_account(root, "demo")
    assert error.value.code == "CONFIG_INVALID"
    assert "max_order_pct" in error.value.message


def test_all_builtin_presets_execute_at_next_session_close():
    from ivw.config import load_strategy_spec

    root = Path(__file__).resolve().parents[1]
    presets = sorted((root / "config" / "presets").glob("*.yaml"))
    assert len(presets) == 15
    for path in presets:
        spec = load_strategy_spec(root, path.stem)
        assert spec.schedule.execute == "next_close", path.stem


def test_bond_strategy_allows_next_close_but_rejects_same_day_close(tmp_path):
    root = make_repo(tmp_path)
    assets_path = root / "config" / "assets.yaml"
    assets = yaml.safe_load(assets_path.read_text(encoding="utf-8"))
    assets["assets"]["C"] = {"name": "C", "exchange": "SH"}
    _write_yaml(assets_path, assets)
    preset_path = root / "config" / "presets" / "bond-test.yaml"
    base = {
        "preset_id": "bond-test",
        "universe": ["A", "B", "C"],
        "strategy": {
            "type": "target_vol",
            "bond": "A",
            "target_vol": 0.06,
            "bond_step": 0.10,
            "lookback": 60,
            "max_weight": 0.50,
            "cap_basis": "invested",
            "target_cash_weight": 0.10,
        },
        "execution": {"lot": 100, "min_trade": 0.005},
        "fees": {"bps": 5, "min": 5},
    }
    for execute, ok in (("next_close", True), ("next_open", True), ("close", False)):
        _write_yaml(preset_path, {**base, "schedule": {"unit": "month", "anchor": "last", "execute": execute}})
        if ok:
            assert load_strategy_spec(root, "bond-test").schedule.execute == execute
        else:
            with pytest.raises(InvVolError) as error:
                load_strategy_spec(root, "bond-test")
            assert error.value.code == "CONFIG_INVALID"
