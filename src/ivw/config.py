"""Configuration loading and validation."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import fail

ACCOUNT_ID = re.compile(r"^[a-z][a-z0-9-]{2,19}$")
UNITS = {"month", "quarter", "year"}
ANCHORS = {"first", "mid", "last"}
EXECUTIONS = {"next_open", "close"}
DATA_SOURCES = {"fixture", "snapshot", "db"}
DEFAULT_DATA_SOURCE = "fixture"
PRESET_ALIASES = {"c0-270": "classic-4", "diversified-5": "defensive-5"}
NASDAQ_ETF = "513100"
FUSION_STRATEGIES = {
    "bond_fusion", "multi_cap", "shrink_cap", "tail_guard", "nav_regime", "nasdaq_guard",
}
BOND_STRATEGIES = {"target_vol", *FUSION_STRATEGIES}

# Everything an account may write.  Anything else belongs to the strategy
# config, so that one preset always means one public signal.
ACCOUNT_KEYS = frozenset({
    "id",
    "label",
    "role",
    "preset",
    "data_source",
    "strategy",
    "execution",
    "fees",
    "alerts",
    "preferences",
})
# Personal cash constraints that live in the strategy block but never change
# target weights, so an account may override them.
PERSONAL_STRATEGY_KEYS = frozenset({"min_cash_ratio", "execution_buffer"})


@dataclass(frozen=True)
class Asset:
    symbol: str
    name: str
    exchange: str
    price_mode: str
    currency: str


@dataclass(frozen=True)
class StrategyConfig:
    type: str
    lookback: int
    max_weight: float
    cap_basis: str
    target_cash_weight: float
    min_cash_ratio: float
    execution_buffer: float
    bond: str = ""
    target_vol: float = 0.0
    bond_step: float = 0.0
    hot_cash_weight: float = 0.10


@dataclass(frozen=True)
class ScheduleConfig:
    every: int
    unit: str
    anchor: str
    execute: str
    custom_dates: tuple[str, ...]


@dataclass(frozen=True)
class ExecutionConfig:
    lot: int
    min_trade: float
    max_order_pct: float | None


@dataclass(frozen=True)
class FeesConfig:
    bps: float
    minimum: float


@dataclass(frozen=True)
class StrategySpec:
    """Strategy-layer identity: everything that determines target weights.

    A spec never depends on holdings, cash, fees or alerts, so two accounts
    sharing a spec receive the same signal.  ``data_source`` selects the market
    data the signal is computed from; it is not part of ``strategy_hash``
    because the data itself is fingerprinted separately as ``data_hash``.
    """

    preset: str
    universe: tuple[str, ...]
    strategy: StrategyConfig
    schedule: ScheduleConfig
    data_source: str
    strategy_hash: str


@dataclass(frozen=True)
class AccountConfig:
    """One account: the public spec it is bound to plus its personal settings.

    ``data_source`` is the personal valuation source used by ``report`` and by
    the drift reminder.  It never selects the market data of the signal, which
    comes from ``spec.data_source``.
    """

    id: str
    label: str
    role: str
    preset: str
    data_source: str
    universe: tuple[str, ...]
    strategy: StrategyConfig
    schedule: ScheduleConfig
    execution: ExecutionConfig
    fees: FeesConfig
    alerts: dict[str, Any]
    spec: StrategySpec
    config_hash: str
    execution_hash: str
    preferences: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class SystemConfig:
    panel: str
    actions: str
    db: str
    snapshot_dir: str
    seed_actions: str
    history_start: str
    timezone: str
    strict_verify: bool
    snapshot_sessions: int


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        fail(
            "CONFIG_MISSING",
            f"missing config file: {path}; run from the repository root or pass --root",
        )
    with path.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle) or {}
    if not isinstance(value, dict):
        fail("CONFIG_INVALID", f"{path} must contain a mapping")
    return value


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _data_source(value: Any) -> str:
    source = DEFAULT_DATA_SOURCE if value is None else str(value)
    _require(source in DATA_SOURCES, "CONFIG_INVALID", "data_source must be fixture/snapshot/db")
    return source


def _reject_public_overrides(account_raw: dict[str, Any], preset_name: str) -> None:
    """Reject account settings that would fork the public strategy.

    ``universe``, ``schedule`` and every strategy parameter except the two
    personal cash constraints belong to the strategy config.  An account that
    declares them is rejected instead of silently getting its own signal.
    """
    for key in ("universe", "schedule"):
        _require(
            key not in account_raw,
            "CONFIG_INVALID",
            f"{key} belongs to the strategy config; move it to config/presets/{preset_name}.yaml",
        )
    unknown = sorted(set(account_raw) - ACCOUNT_KEYS)
    _require(
        not unknown,
        "CONFIG_INVALID",
        "unknown account keys: "
        + ", ".join(unknown)
        + "; allowed: "
        + ", ".join(sorted(ACCOUNT_KEYS)),
    )


def _account_strategy_raw(
    preset_strategy: dict[str, Any],
    account_strategy: Any,
    preset_name: str,
) -> dict[str, Any]:
    """Preset strategy parameters overlaid with the personal cash constraints."""
    if account_strategy is None:
        return dict(preset_strategy)
    _require(
        isinstance(account_strategy, dict),
        "CONFIG_INVALID",
        "strategy in account.yaml must be a mapping",
    )
    raw = dict(preset_strategy)
    for key, value in account_strategy.items():
        _require(
            key in PERSONAL_STRATEGY_KEYS,
            "CONFIG_INVALID",
            f"strategy.{key} belongs to the strategy config; "
            f"move it to config/presets/{preset_name}.yaml",
        )
        raw[key] = value
    return raw


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        fail(code, message)


def _number(value: Any, code: str, name: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        fail(code, f"{name} must be a number")


def _integer(value: Any, code: str, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        fail(code, f"{name} must be an integer")


def _hash_payload(value: dict[str, Any]) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _hash_config(value: dict[str, Any]) -> str:
    cleaned = {key: item for key, item in value.items() if key != "label"}
    return _hash_payload(cleaned)


def _strategy_hash(
    preset: str,
    universe: tuple[str, ...],
    strategy: StrategyConfig,
    schedule: ScheduleConfig,
) -> str:
    """Fingerprint of the signal layer only.

    ``min_cash_ratio`` and ``execution_buffer`` stay out of this hash: they are
    personal execution constraints, not part of the target weights.
    """
    return _hash_payload({
        "preset": preset,
        "universe": list(universe),
        "strategy": {
            "type": strategy.type,
            "lookback": strategy.lookback,
            "max_weight": strategy.max_weight,
            "cap_basis": strategy.cap_basis,
            "target_cash_weight": strategy.target_cash_weight,
            **({"bond": strategy.bond, "target_vol": strategy.target_vol,
                 "bond_step": strategy.bond_step} if strategy.type in BOND_STRATEGIES else {}),
            **({"hot_cash_weight": strategy.hot_cash_weight}
               if strategy.type in FUSION_STRATEGIES and strategy.hot_cash_weight != .1 else {}),
        },
        "schedule": {
            "every": schedule.every,
            "unit": schedule.unit,
            "anchor": schedule.anchor,
            "execute": schedule.execute,
            "custom_dates": list(schedule.custom_dates),
        },
    })


def _execution_hash(
    strategy: StrategyConfig,
    execution: ExecutionConfig,
    fees: FeesConfig,
    alerts: dict[str, Any],
    preferences: dict,
) -> str:
    """Fingerprint of the personal execution layer."""
    return _hash_payload({
        "execution": {
            "lot": execution.lot,
            "min_trade": execution.min_trade,
            "max_order_pct": execution.max_order_pct,
        },
        "fees": {"bps": fees.bps, "min": fees.minimum},
        "min_cash_ratio": strategy.min_cash_ratio,
        "execution_buffer": strategy.execution_buffer,
        "alerts": alerts,
        **({"preferences": preferences} if preferences else {}),
    })


def load_system(root: Path) -> SystemConfig:
    raw = _load_yaml(root / "config" / "system.yaml")
    data = raw.get("data") or {}
    runtime = raw.get("runtime") or {}
    panel = data.get("panel")
    actions = data.get("actions")
    _require(isinstance(panel, str) and panel, "CONFIG_INVALID", "data.panel is required")
    _require(isinstance(actions, str) and actions, "CONFIG_INVALID", "data.actions is required")
    return SystemConfig(
        panel=str(panel),
        actions=str(actions),
        db=str(data.get("db", "data/market.db")),
        snapshot_dir=str(data.get("snapshot_dir", "data/snapshot/latest")),
        seed_actions=str(data.get("seed_actions", "data/seed/corporate_actions.csv")),
        history_start=str(data.get("history_start", "2020-01-01")),
        timezone=str(runtime.get("timezone", "Asia/Shanghai")),
        strict_verify=bool(data.get("strict_verify", False)),
        snapshot_sessions=_integer(data.get("snapshot_sessions", 120), "CONFIG_INVALID", "snapshot_sessions"),
    )


def load_assets(root: Path) -> dict[str, Asset]:
    raw = _load_yaml(root / "config" / "assets.yaml")
    entries = raw.get("assets")
    _require(isinstance(entries, dict) and entries, "CONFIG_INVALID", "assets must be a mapping")
    output: dict[str, Asset] = {}
    for symbol, item in entries.items():
        _require(isinstance(item, dict), "CONFIG_INVALID", f"asset {symbol} must be a mapping")
        exchange = str(item.get("exchange", "")).upper()
        price_mode = str(item.get("price_mode", "raw_plus_dividends"))
        currency = str(item.get("currency", "CNY")).upper()
        _require(exchange in {"SH", "SZ"}, "CONFIG_INVALID", f"{symbol}.exchange must be SH or SZ")
        _require(
            price_mode == "raw_plus_dividends",
            "NOT_IMPLEMENTED",
            f"{symbol}.price_mode only supports raw_plus_dividends",
        )
        _require(currency == "CNY", "NOT_IMPLEMENTED", f"{symbol}.currency only supports CNY")
        output[str(symbol)] = Asset(
            symbol=str(symbol),
            name=str(item.get("name", symbol)),
            exchange=exchange,
            price_mode=price_mode,
            currency=currency,
        )
    return output


def _universe(raw: Any, assets: dict[str, Asset]) -> tuple[str, ...]:
    _require(isinstance(raw, list) and len(raw) >= 2, "CONFIG_INVALID", "universe needs >=2 assets")
    symbols = tuple(str(item) for item in raw)
    _require(len(set(symbols)) == len(symbols), "CONFIG_INVALID", "universe has duplicates")
    for symbol in symbols:
        _require(symbol in assets, "ASSET_UNKNOWN", f"asset {symbol} missing from assets.yaml")
    return symbols


def _strategy_config(raw: dict[str, Any], universe_size: int) -> StrategyConfig:
    """Strategy layer plus the two cash constraints that live in the same block.

    ``min_cash_ratio`` and ``execution_buffer`` are personal execution
    parameters; they are excluded from the strategy hash.
    """
    strategy_type = str(raw.get("type", "inverse_vol"))
    _require(strategy_type == "inverse_vol" or strategy_type in BOND_STRATEGIES,
             "NOT_IMPLEMENTED", "unsupported strategy")
    lookback = _integer(raw.get("lookback", 60), "CONFIG_INVALID", "lookback")
    _require(20 <= lookback <= 500, "CONFIG_INVALID", "lookback must be 20..500")
    max_weight = _number(raw.get("max_weight", 0.50), "CONFIG_INVALID", "max_weight")
    _require(1.0 / universe_size <= max_weight <= 1.0, "CONFIG_INVALID", "max_weight below equal weight or above 1")
    cap_basis = str(raw.get("cap_basis", "invested"))
    _require(cap_basis == "invested", "NOT_IMPLEMENTED", "only cap_basis=invested is implemented")
    target_cash = _number(raw.get("target_cash_weight", 0.10), "CONFIG_INVALID", "target_cash_weight")
    _require(0 <= target_cash < 1, "CONFIG_INVALID", "target_cash_weight out of range")
    min_cash = _number(raw.get("min_cash_ratio", target_cash), "CONFIG_INVALID", "min_cash_ratio")
    _require(0 <= min_cash <= target_cash, "CONFIG_INVALID", "min_cash_ratio must be <= target_cash_weight")
    execution_buffer = _number(raw.get("execution_buffer", 0.002), "CONFIG_INVALID", "execution_buffer")
    _require(0 <= execution_buffer < 0.05, "CONFIG_INVALID", "execution_buffer out of range")
    bond = str(raw.get("bond", ""))
    target = _number(raw.get("target_vol", 0), "CONFIG_INVALID", "target_vol")
    step = _number(raw.get("bond_step", 0), "CONFIG_INVALID", "bond_step")
    hot_cash = _number(raw.get("hot_cash_weight", 0.10), "CONFIG_INVALID", "hot_cash_weight")
    _require(.10 <= hot_cash <= .55, "CONFIG_INVALID", "hot_cash_weight must be 0.10..0.55")
    if strategy_type not in FUSION_STRATEGIES:
        _require(hot_cash == .10, "CONFIG_INVALID",
                 "hot_cash_weight only applies to fusion strategies")
    if strategy_type in BOND_STRATEGIES:
        _require(universe_size >= 3 and max_weight == .5, "CONFIG_INVALID",
                 f"{strategy_type} needs at least three assets and max_weight=0.5")
        _require(0 < target <= 1 and 0 <= step <= .4, "CONFIG_INVALID", "invalid target_vol or bond_step")
    else:
        _require(not (bond or target or step), "CONFIG_INVALID",
                 "bond parameters require a bond strategy")
    if strategy_type in FUSION_STRATEGIES:
        _require(universe_size == 4 and lookback == 60, "CONFIG_INVALID",
                 f"{strategy_type} requires four assets and lookback=60")
        _require(strategy_type == "bond_fusion" or target_cash == .1, "CONFIG_INVALID",
                 f"{strategy_type} requires target_cash_weight=0.10")
    return StrategyConfig(
        bond=bond, target_vol=target, bond_step=step, hot_cash_weight=hot_cash,
        type=strategy_type,
        lookback=lookback,
        max_weight=max_weight,
        cap_basis=cap_basis,
        target_cash_weight=target_cash,
        min_cash_ratio=min_cash,
        execution_buffer=execution_buffer,
    )


def _schedule_config(raw: dict[str, Any]) -> ScheduleConfig:
    unit = str(raw.get("unit", "month"))
    anchor = str(raw.get("anchor", "last"))
    execute = str(raw.get("execute", "next_open"))
    every = _integer(raw.get("every", 1), "CONFIG_INVALID", "schedule.every")
    _require(unit in UNITS, "CONFIG_INVALID", "schedule.unit")
    _require(anchor in ANCHORS, "CONFIG_INVALID", "schedule.anchor")
    _require(execute in EXECUTIONS, "CONFIG_INVALID", "schedule.execute")
    _require(1 <= every <= 24, "CONFIG_INVALID", "schedule.every")
    _require(every == 1, "NOT_IMPLEMENTED", "only schedule.every=1 is implemented")
    custom_dates = raw.get("custom_dates") or []
    _require(isinstance(custom_dates, list), "CONFIG_INVALID", "custom_dates must be a list")
    return ScheduleConfig(
        every=every,
        unit=unit,
        anchor=anchor,
        execute=execute,
        custom_dates=tuple(str(item) for item in custom_dates),
    )


def _execution_config(raw: dict[str, Any]) -> ExecutionConfig:
    lot = _integer(raw.get("lot", 100), "CONFIG_INVALID", "lot")
    _require(lot > 0, "CONFIG_INVALID", "lot must be positive")
    min_trade = _number(raw.get("min_trade", 0.005), "CONFIG_INVALID", "min_trade")
    _require(0 <= min_trade < 0.1, "CONFIG_INVALID", "min_trade out of range")
    max_order = raw.get("max_order_pct")
    if max_order is not None:
        max_order = _number(max_order, "CONFIG_INVALID", "max_order_pct")
        _require(0 < max_order <= 1, "CONFIG_INVALID", "max_order_pct out of range")
    return ExecutionConfig(lot=lot, min_trade=min_trade, max_order_pct=max_order)


def _fees_config(raw: dict[str, Any]) -> FeesConfig:
    fees_bps = _number(raw.get("bps", 5), "CONFIG_INVALID", "fees.bps")
    fees_min = _number(raw.get("min", 5), "CONFIG_INVALID", "fees.min")
    _require(0 <= fees_bps <= 100, "CONFIG_INVALID", "fees.bps out of range")
    _require(fees_min >= 0, "CONFIG_INVALID", "fees.min must be >=0")
    return FeesConfig(bps=fees_bps, minimum=fees_min)


def _strategy_spec(
    preset_name: str,
    universe: tuple[str, ...],
    strategy: StrategyConfig,
    schedule: ScheduleConfig,
    data_source: str,
) -> StrategySpec:
    if strategy.type in BOND_STRATEGIES:
        _require(strategy.bond in universe, "CONFIG_INVALID", "bond must be in universe")
        _require(schedule.unit == "month" and schedule.anchor == "last" and not schedule.custom_dates
                 and schedule.every == 1 and schedule.execute == "next_open",
                 "CONFIG_INVALID", f"{strategy.type} requires monthly last / next_open")
    if strategy.type == "nasdaq_guard":
        _require(NASDAQ_ETF in universe and strategy.bond != NASDAQ_ETF, "CONFIG_INVALID",
                 f"nasdaq_guard requires {NASDAQ_ETF} as a non-bond asset")
    return StrategySpec(
        preset=preset_name,
        universe=universe,
        strategy=strategy,
        schedule=schedule,
        data_source=data_source,
        strategy_hash=_strategy_hash(preset_name, universe, strategy, schedule),
    )


def _load_preset(root: Path, preset_name: str) -> dict:
    _require(bool(preset_name) and Path(preset_name).name == preset_name and preset_name not in {".", ".."},
             "CONFIG_INVALID", "preset must be a file stem")
    # Retain the requested ID in hashes and ledgers. Never shadow a local preset.
    folder = root / "config" / "presets"
    path = folder / f"{preset_name}.yaml"
    if not path.exists() and preset_name in PRESET_ALIASES:
        path = folder / f"{PRESET_ALIASES[preset_name]}.yaml"
    return _load_yaml(path)


def load_strategy_spec(root: Path, preset_name: str) -> StrategySpec:
    """Load the signal layer from one strategy config, without any account."""
    preset = _load_preset(root, preset_name)
    assets = load_assets(root)
    symbols = _universe(preset.get("universe"), assets)
    strategy = _strategy_config(preset.get("strategy") or {}, len(symbols))
    schedule = _schedule_config(preset.get("schedule") or {})
    return _strategy_spec(
        preset_name,
        symbols,
        strategy,
        schedule,
        _data_source(preset.get("data_source")),
    )


def load_account(root: Path, account_id: str) -> tuple[AccountConfig, SystemConfig, dict[str, Asset]]:
    """Load one account: the public spec of its preset plus personal settings.

    The public layer is read from the preset alone, so every account bound to
    the same preset gets the same ``StrategySpec`` and therefore the same
    signal; only the personal execution layer can differ.
    """
    _require(
        bool(ACCOUNT_ID.match(account_id)),
        "CONFIG_INVALID",
        "account id must match ^[a-z][a-z0-9-]{2,19}$: "
        "3-20 lowercase letters, digits or hyphens, starting with a letter",
    )
    account_raw = _load_yaml(root / "accounts" / account_id / "account.yaml")
    preset_name = str(account_raw.get("preset", ""))
    _require(bool(preset_name), "CONFIG_INVALID", "preset is required")
    _reject_public_overrides(account_raw, preset_name)
    declared_id = account_raw.get("id")
    _require(
        declared_id is None or str(declared_id) == account_id,
        "CONFIG_INVALID",
        f"account id must match its directory name: {account_id}",
    )

    preset = _load_preset(root, preset_name)
    assets = load_assets(root)
    system = load_system(root)

    preset_strategy = preset.get("strategy") or {}
    _require(preset_strategy.get("type") != "nav_regime", "CONFIG_INVALID",
             "nav_regime is backtest-only: requires simulated account NAV")
    universe = _universe(preset.get("universe"), assets)
    schedule = _schedule_config(preset.get("schedule") or {})
    spec = _strategy_spec(
        preset_name,
        universe,
        _strategy_config(preset_strategy, len(universe)),
        schedule,
        _data_source(preset.get("data_source")),
    )

    strategy = _strategy_config(
        _account_strategy_raw(preset_strategy, account_raw.get("strategy"), preset_name),
        len(universe),
    )
    personal = _deep_merge(preset, account_raw)
    execution = _execution_config(personal.get("execution") or {})
    fees = _fees_config(personal.get("fees") or {})
    alerts = dict(personal.get("alerts") or {})
    raw_preferences = account_raw.get("preferences", {})
    _require(isinstance(raw_preferences, dict), "CONFIG_INVALID", "preferences must be a mapping")
    preferences = {}
    for asset, choices in raw_preferences.items():
        _require(str(asset) in universe and isinstance(choices, dict)
                 and set(choices) <= {"buy", "sell"}
                 and all(re.fullmatch(r"[A-Za-z0-9._-]{1,32}", str(v)) for v in choices.values()),
                 "CONFIG_INVALID", f"invalid buy/sell preferences for {asset}")
        preferences[str(asset)] = {k: str(v) for k, v in choices.items()}

    config = AccountConfig(
        id=account_id,
        label=str(personal.get("label", account_id)),
        role=str(personal.get("role", "primary")),
        preset=preset_name,
        data_source=_data_source(account_raw.get("data_source", preset.get("data_source"))),
        universe=universe,
        strategy=strategy,
        schedule=schedule,
        execution=execution,
        fees=fees,
        alerts=alerts,
        spec=spec,
        config_hash=_hash_config(personal),
        preferences=preferences,
        execution_hash=_execution_hash(strategy, execution, fees, alerts, preferences),
    )
    return config, system, assets
