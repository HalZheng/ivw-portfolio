"""Configuration loading and validation."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from .errors import fail

ACCOUNT_ID = re.compile(r"^[a-z][a-z0-9-]{2,19}$")
UNITS = {"month", "quarter", "year"}
ANCHORS = {"first", "mid", "last"}
EXECUTIONS = {"next_open", "next_close", "close"}
DATA_SOURCES = {"fixture", "snapshot", "db"}
DEFAULT_DATA_SOURCE = "fixture"
PRESET_ALIASES = {"c0-270": "classic-4", "diversified-5": "defensive-5"}
NASDAQ_ETF = "513100"
GOLD_ETF = "518880"
FUSION_STRATEGIES = {
    "bond_fusion", "multi_cap", "shrink_cap", "tail_guard", "nav_regime", "nasdaq_guard",
    "erp_guard",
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
    "notify",
})
ASSET_KEYS = frozenset({"name", "exchange", "price_mode", "currency"})
NOTIFY_CHANNELS = {"serverchan", "feishu"}
FEISHU_RECEIVE_ID_TYPES = {"open_id", "user_id", "union_id", "email", "chat_id"}
NOTIFY_KEYS = {
    "serverchan": frozenset({"channel", "key_env", "failure_alert"}),
    "feishu": frozenset({
        "channel", "webhook_env", "secret_env",
        "app_id_env", "app_secret_env", "receive_id_env", "receive_id_type",
        "failure_alert",
    }),
}
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Personal cash constraints that live in the strategy block but never change
# target weights, so an account may override them.  ``min_cash_ratio`` is the
# execution-layer adjustment pool floor; it is independent of the strategy's
# ``target_cash_weight``.
PERSONAL_STRATEGY_KEYS = frozenset({"min_cash_ratio", "execution_buffer"})
# An account may explicitly choose its normal cash allocation.  This changes
# target weights, so it derives a separate StrategySpec/strategy_hash and
# therefore its own signal rather than sharing the preset's public signal.
ACCOUNT_STRATEGY_KEYS = PERSONAL_STRATEGY_KEYS | {"target_cash_weight"}
PRESET_KEYS = frozenset({
    "preset_id", "universe", "data_source", "strategy", "schedule",
    "execution", "fees", "alerts",
})
STRATEGY_KEYS = frozenset({
    "type", "lookback", "max_weight", "cap_basis", "bond", "target_vol", "bond_step",
    "hot_cash_weight", "target_cash_weight", "min_cash_ratio", "execution_buffer",
    "cap_seed_date", "cap_seed_value", "cap_legacy_seed_date",
    "erp_window", "erp_smooth", "erp_lambda", "erp_scope",
})
ERP_SCOPES = {"dividend", "all_risky"}
SCHEDULE_KEYS = frozenset({"every", "unit", "anchor", "execute", "custom_dates"})
EXECUTION_KEYS = frozenset({"lot", "min_trade", "max_order_pct"})
FEES_KEYS = frozenset({"bps", "min"})
ALERT_KEYS = frozenset({"drift"})
SYSTEM_KEYS = frozenset({"schema_version", "data", "runtime"})
SYSTEM_DATA_KEYS = frozenset({
    "panel", "actions", "db", "snapshot_dir", "seed_actions", "history_start",
    "primary", "verify", "strict_verify", "snapshot_sessions",
})
SYSTEM_RUNTIME_KEYS = frozenset({"timezone"})
PRIMARY_SOURCES = {"tencent"}
VERIFY_SOURCES = {"eastmoney"}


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
    cap_seed_date: str = "2020-12-31"
    cap_seed_value: float = 0.30
    cap_legacy_seed_date: str = ""
    erp_window: int = 1250
    erp_smooth: int = 4
    erp_lambda: float = 0.30
    erp_scope: str = "dividend"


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
class NotifyConfig:
    """Account-level push destination.  Only environment variable names live
    in config; SendKeys, webhook URLs, app secrets and signing secrets stay in
    the environment and never enter the repository, logs or plans."""

    channel: str
    key_env: str = ""
    webhook_env: str = ""
    secret_env: str = ""
    app_id_env: str = ""
    app_secret_env: str = ""
    receive_id_env: str = ""
    receive_id_type: str = "chat_id"
    failure_alert: "NotifyConfig | None" = None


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
    notify: NotifyConfig | None = None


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
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = yaml.safe_load(handle) or {}
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        fail("CONFIG_INVALID", f"cannot read config file {path}: {exc}")
    if not isinstance(value, dict):
        fail("CONFIG_INVALID", f"{path} must contain a mapping")
    return value


def _validate_keys(raw: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(str(key) for key in set(raw) - allowed)
    if unknown:
        fail(
            "CONFIG_INVALID",
            f"unknown keys for {where}: {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(allowed))}",
        )


def _mapping(value: Any, name: str, *, required: bool = False) -> dict[str, Any]:
    if value is None and not required:
        return {}
    if not isinstance(value, dict):
        fail("CONFIG_INVALID", f"{name} must be a mapping")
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
    """Reject account settings that belong to the strategy config.

    An account may override personal cash constraints and explicitly set
    ``target_cash_weight`` (which derives a separate variant spec and signal);
    everything else in the strategy config stays public.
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


def _with_target_cash_weight(strategy_raw: dict[str, Any], target_cash: Any) -> dict[str, Any]:
    """Overlay target cash and cap an inherited explicit cash floor at it.

    This is only used when the caller did not set its own floor.  An account
    that sets both ``target_cash_weight`` and ``min_cash_ratio`` keeps its own
    floor, even when it is above the target.
    """
    raw = dict(strategy_raw)
    raw["target_cash_weight"] = target_cash
    if raw.get("min_cash_ratio") is not None:
        try:
            raw["min_cash_ratio"] = min(float(raw["min_cash_ratio"]), float(target_cash))
        except (TypeError, ValueError):
            pass
    return raw


def _account_strategy_raw(
    preset_strategy: dict[str, Any],
    account_strategy: Any,
    preset_name: str,
) -> dict[str, Any]:
    """Preset strategy parameters overlaid with account cash settings.

    Overriding ``target_cash_weight`` changes the signal layer: callers derive
    a distinct :class:`StrategySpec` so the variant never masquerades as the
    preset's public signal.  When the account does not set its own
    ``min_cash_ratio``, an inherited explicit floor above the new target is
    capped at the new target; an explicit account floor is kept as written.
    """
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
            key in ACCOUNT_STRATEGY_KEYS,
            "CONFIG_INVALID",
            f"strategy.{key} belongs to the strategy config; "
            f"move it to config/presets/{preset_name}.yaml",
        )
        raw[key] = value
    if "target_cash_weight" in account_strategy and "min_cash_ratio" not in account_strategy:
        raw = _with_target_cash_weight(raw, account_strategy["target_cash_weight"])
    return raw


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        fail(code, message)


def _number(value: Any, code: str, name: str) -> float:
    if isinstance(value, bool):
        fail(code, f"{name} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        fail(code, f"{name} must be a number")
    if not math.isfinite(number):
        fail(code, f"{name} must be finite")
    return number


def _integer(value: Any, code: str, name: str) -> int:
    if isinstance(value, bool):
        fail(code, f"{name} must be an integer")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        fail(code, f"{name} must be an integer")
    if not math.isfinite(number) or not number.is_integer():
        fail(code, f"{name} must be an integer")
    return int(number)


def _hash_payload(value: dict[str, Any]) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _iso_date(value: Any, name: str) -> str:
    text = str(value)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        fail("CONFIG_INVALID", f"{name} must be YYYY-MM-DD")


def _hash_config(value: dict[str, Any]) -> str:
    # Notification delivery is personal plumbing, not part of a plan's identity:
    # adding or switching a push channel must not invalidate existing plans.
    cleaned = {
        key: item for key, item in value.items()
        if key not in {"label", "notify"}
    }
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
    default_legacy = "2014-12-31" if strategy.type in FUSION_STRATEGIES else ""
    cap_fields: dict[str, Any] = {}
    if strategy.type in BOND_STRATEGIES:
        if strategy.cap_seed_date != "2020-12-31":
            cap_fields["cap_seed_date"] = strategy.cap_seed_date
        if abs(strategy.cap_seed_value - .30) > 1e-12:
            cap_fields["cap_seed_value"] = strategy.cap_seed_value
        if strategy.cap_legacy_seed_date != default_legacy:
            cap_fields["cap_legacy_seed_date"] = strategy.cap_legacy_seed_date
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
                 "bond_step": strategy.bond_step, **cap_fields} if strategy.type in BOND_STRATEGIES else {}),
            **({"hot_cash_weight": strategy.hot_cash_weight}
               if strategy.type in FUSION_STRATEGIES and strategy.hot_cash_weight != .1 else {}),
            **({"erp_window": strategy.erp_window, "erp_smooth": strategy.erp_smooth,
                "erp_lambda": strategy.erp_lambda, "erp_scope": strategy.erp_scope}
               if strategy.type == "erp_guard" else {}),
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
    _validate_keys(raw, SYSTEM_KEYS, "system.yaml")
    data = _mapping(raw.get("data"), "data", required=True)
    runtime = _mapping(raw.get("runtime"), "runtime")
    _validate_keys(data, SYSTEM_DATA_KEYS, "system.yaml data")
    _validate_keys(runtime, SYSTEM_RUNTIME_KEYS, "system.yaml runtime")
    panel = data.get("panel")
    actions = data.get("actions")
    _require(isinstance(panel, str) and panel, "CONFIG_INVALID", "data.panel is required")
    _require(isinstance(actions, str) and actions, "CONFIG_INVALID", "data.actions is required")
    primary = str(data.get("primary", "tencent"))
    verify = str(data.get("verify", "eastmoney"))
    _require(primary in PRIMARY_SOURCES, "NOT_IMPLEMENTED",
             "data.primary currently only supports tencent")
    _require(verify in VERIFY_SOURCES, "NOT_IMPLEMENTED",
             "data.verify currently only supports eastmoney")
    strict_verify = data.get("strict_verify", False)
    _require(isinstance(strict_verify, bool), "CONFIG_INVALID",
             "data.strict_verify must be true or false")
    sessions = _integer(data.get("snapshot_sessions", 120), "CONFIG_INVALID", "snapshot_sessions")
    _require(sessions > 0, "CONFIG_INVALID", "snapshot_sessions must be positive")
    timezone = str(runtime.get("timezone", "Asia/Shanghai"))
    _require(
        timezone == "Asia/Shanghai",
        "CONFIG_INVALID",
        "runtime.timezone must be Asia/Shanghai (the XSHG trading calendar timezone)",
    )
    return SystemConfig(
        panel=str(panel),
        actions=str(actions),
        db=str(data.get("db", "data/market.db")),
        snapshot_dir=str(data.get("snapshot_dir", "data/snapshot/latest")),
        seed_actions=str(data.get("seed_actions", "data/actions/seed.csv")),
        history_start=str(data.get("history_start", "2020-01-01")),
        timezone=timezone,
        strict_verify=strict_verify,
        snapshot_sessions=sessions,
    )


def load_assets(root: Path) -> dict[str, Asset]:
    raw = _load_yaml(root / "config" / "assets.yaml")
    entries = raw.get("assets")
    _require(isinstance(entries, dict) and entries, "CONFIG_INVALID", "assets must be a mapping")
    output: dict[str, Asset] = {}
    for symbol, item in entries.items():
        _require(isinstance(item, dict), "CONFIG_INVALID", f"asset {symbol} must be a mapping")
        unknown = sorted(set(item) - ASSET_KEYS)
        _require(
            not unknown,
            "CONFIG_INVALID",
            f"unknown keys for asset {symbol}: {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(ASSET_KEYS))}",
        )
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
    if not isinstance(raw, dict):
        fail("CONFIG_INVALID", "strategy must be a mapping")
    _validate_keys(raw, STRATEGY_KEYS, "strategy")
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
    _require(0 <= min_cash < 1, "CONFIG_INVALID", "min_cash_ratio out of range")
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
    erp_keys = {"erp_window", "erp_smooth", "erp_lambda", "erp_scope"}
    if strategy_type == "erp_guard":
        erp_window = _integer(raw.get("erp_window", 1250), "CONFIG_INVALID", "erp_window")
        erp_smooth = _integer(raw.get("erp_smooth", 4), "CONFIG_INVALID", "erp_smooth")
        erp_lambda = _number(raw.get("erp_lambda", 0.30), "CONFIG_INVALID", "erp_lambda")
        erp_scope = str(raw.get("erp_scope", "dividend"))
        _require(500 <= erp_window <= 2500, "CONFIG_INVALID", "erp_window must be 500..2500")
        _require(1 <= erp_smooth <= 24, "CONFIG_INVALID", "erp_smooth must be 1..24")
        _require(0 < erp_lambda <= 1.0, "CONFIG_INVALID", "erp_lambda must be in (0, 1]")
        _require(erp_scope in ERP_SCOPES, "CONFIG_INVALID",
                 f"erp_scope must be one of {sorted(ERP_SCOPES)}")
    else:
        _require(not (erp_keys & set(raw)), "CONFIG_INVALID",
                 "ERP parameters only apply to erp_guard")
        erp_window, erp_smooth, erp_lambda, erp_scope = 1250, 4, 0.30, "dividend"
    cap_seed_date = "2020-12-31"
    cap_seed_value = 0.30
    cap_legacy_seed_date = ""
    if strategy_type in BOND_STRATEGIES:
        _require(universe_size >= 3 and max_weight == .5, "CONFIG_INVALID",
                 f"{strategy_type} needs at least three assets and max_weight=0.5")
        _require(0 < target <= 1 and 0 <= step <= .4, "CONFIG_INVALID", "invalid target_vol or bond_step")
        cap_seed_date = _iso_date(raw.get("cap_seed_date", cap_seed_date), "cap_seed_date")
        cap_seed_value = _number(raw.get("cap_seed_value", cap_seed_value), "CONFIG_INVALID",
                                 "cap_seed_value")
        _require(0 <= cap_seed_value <= 1, "CONFIG_INVALID", "cap_seed_value must be in [0, 1]")
        legacy_default = "2014-12-31" if strategy_type in FUSION_STRATEGIES else ""
        legacy_raw = raw.get("cap_legacy_seed_date", legacy_default)
        cap_legacy_seed_date = (
            _iso_date(legacy_raw, "cap_legacy_seed_date") if legacy_raw else ""
        )
    else:
        _require(not (bond or target or step), "CONFIG_INVALID",
                 "bond parameters require a bond strategy")
        _require(not ({"cap_seed_date", "cap_seed_value", "cap_legacy_seed_date"} & set(raw)),
                 "CONFIG_INVALID", "cap seed parameters require a bond strategy")
    if strategy_type in FUSION_STRATEGIES:
        _require(universe_size == 4 and lookback == 60, "CONFIG_INVALID",
                 f"{strategy_type} requires four assets and lookback=60")
        if strategy_type != "bond_fusion":
            _require(hot_cash >= target_cash, "CONFIG_INVALID",
                     "hot_cash_weight must be >= target_cash_weight")
    return StrategyConfig(
        bond=bond, target_vol=target, bond_step=step, hot_cash_weight=hot_cash,
        cap_seed_date=cap_seed_date, cap_seed_value=cap_seed_value,
        cap_legacy_seed_date=cap_legacy_seed_date,
        erp_window=erp_window, erp_smooth=erp_smooth, erp_lambda=erp_lambda,
        erp_scope=erp_scope,
        type=strategy_type,
        lookback=lookback,
        max_weight=max_weight,
        cap_basis=cap_basis,
        target_cash_weight=target_cash,
        min_cash_ratio=min_cash,
        execution_buffer=execution_buffer,
    )


def _schedule_config(raw: dict[str, Any]) -> ScheduleConfig:
    if not isinstance(raw, dict):
        fail("CONFIG_INVALID", "schedule must be a mapping")
    _validate_keys(raw, SCHEDULE_KEYS, "schedule")
    unit = str(raw.get("unit", "month"))
    anchor = str(raw.get("anchor", "last"))
    execute = str(raw.get("execute", "next_close"))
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
    if not isinstance(raw, dict):
        fail("CONFIG_INVALID", "execution must be a mapping")
    _validate_keys(raw, EXECUTION_KEYS, "execution")
    lot = _integer(raw.get("lot", 100), "CONFIG_INVALID", "lot")
    _require(lot > 0, "CONFIG_INVALID", "lot must be positive")
    min_trade = _number(raw.get("min_trade", 0.005), "CONFIG_INVALID", "min_trade")
    _require(0 <= min_trade < 0.1, "CONFIG_INVALID", "min_trade out of range")
    max_order = raw.get("max_order_pct")
    if max_order is not None:
        max_order = _number(max_order, "CONFIG_INVALID", "max_order_pct")
        _require(0 < max_order <= 1, "CONFIG_INVALID", "max_order_pct out of range")
        _require(
            max_order >= min_trade,
            "CONFIG_INVALID",
            "max_order_pct must be >= min_trade (otherwise capped orders fall below the minimum trade)",
        )
    return ExecutionConfig(lot=lot, min_trade=min_trade, max_order_pct=max_order)


def _fees_config(raw: dict[str, Any]) -> FeesConfig:
    if not isinstance(raw, dict):
        fail("CONFIG_INVALID", "fees must be a mapping")
    _validate_keys(raw, FEES_KEYS, "fees")
    fees_bps = _number(raw.get("bps", 5), "CONFIG_INVALID", "fees.bps")
    fees_min = _number(raw.get("min", 5), "CONFIG_INVALID", "fees.min")
    _require(0 <= fees_bps <= 100, "CONFIG_INVALID", "fees.bps out of range")
    _require(fees_min >= 0, "CONFIG_INVALID", "fees.min must be >=0")
    return FeesConfig(bps=fees_bps, minimum=fees_min)


def _alerts_config(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        fail("CONFIG_INVALID", "alerts must be a mapping")
    _validate_keys(raw, ALERT_KEYS, "alerts")
    alerts = dict(raw)
    if "drift" in alerts:
        drift = _number(alerts["drift"], "CONFIG_INVALID", "alerts.drift")
        _require(0 < drift < 1, "CONFIG_INVALID", "alerts.drift must be between 0 and 1")
        alerts["drift"] = drift
    return alerts


def _env_name(value: Any, field: str) -> str:
    _require(
        isinstance(value, str) and bool(ENV_NAME.fullmatch(value)),
        "CONFIG_INVALID",
        f"notify.{field} must be an environment variable name "
        "(for example IVW_NOTIFY_KEY), never the secret itself",
    )
    return value


def _notify_config(raw: Any, *, allow_failure_alert: bool = True) -> NotifyConfig | None:
    if raw is None:
        return None
    _require(isinstance(raw, dict), "CONFIG_INVALID", "notify must be a mapping")
    channel = str(raw.get("channel", ""))
    _require(
        channel in NOTIFY_CHANNELS,
        "CONFIG_INVALID",
        "notify.channel must be one of: " + ", ".join(sorted(NOTIFY_CHANNELS)),
    )
    allowed = set(NOTIFY_KEYS[channel])
    if not allow_failure_alert:
        allowed.discard("failure_alert")
    unknown = sorted(set(raw) - allowed)
    _require(
        not unknown,
        "CONFIG_INVALID",
        f"unknown notify keys for {channel}: {', '.join(unknown)}; "
        "allowed: " + ", ".join(sorted(allowed)),
    )
    failure_alert = (
        _notify_config(raw["failure_alert"], allow_failure_alert=False)
        if "failure_alert" in raw else None
    )
    if channel == "serverchan":
        return NotifyConfig(
            channel=channel, key_env=_env_name(raw.get("key_env"), "key_env"),
            failure_alert=failure_alert,
        )
    app_fields = ("app_id_env", "app_secret_env", "receive_id_env")
    has_webhook = "webhook_env" in raw
    has_app = any(field in raw for field in app_fields)
    _require(
        has_webhook or has_app,
        "CONFIG_INVALID",
        "feishu notify needs webhook_env, or app_id_env + app_secret_env + receive_id_env",
    )
    _require(
        not (has_webhook and has_app),
        "CONFIG_INVALID",
        "feishu notify supports either webhook mode or app mode, not both",
    )
    if has_webhook:
        _require(
            not any(field in raw for field in (*app_fields, "receive_id_type")),
            "CONFIG_INVALID",
            "feishu webhook mode only accepts webhook_env and optional secret_env",
        )
        secret_env = raw.get("secret_env")
        return NotifyConfig(
            channel=channel,
            webhook_env=_env_name(raw.get("webhook_env"), "webhook_env"),
            secret_env=_env_name(secret_env, "secret_env") if secret_env is not None else "",
            failure_alert=failure_alert,
        )
    _require(
        "secret_env" not in raw,
        "CONFIG_INVALID",
        "secret_env is only for feishu webhook mode; app mode uses app_secret_env",
    )
    for name in app_fields:
        _require(
            name in raw,
            "CONFIG_INVALID",
            "feishu app mode requires app_id_env, app_secret_env and receive_id_env",
        )
    receive_id_type = str(raw.get("receive_id_type", "chat_id"))
    _require(
        receive_id_type in FEISHU_RECEIVE_ID_TYPES,
        "CONFIG_INVALID",
        "notify.receive_id_type must be one of: " + ", ".join(sorted(FEISHU_RECEIVE_ID_TYPES)),
    )
    return NotifyConfig(
        channel=channel,
        app_id_env=_env_name(raw.get("app_id_env"), "app_id_env"),
        app_secret_env=_env_name(raw.get("app_secret_env"), "app_secret_env"),
        receive_id_env=_env_name(raw.get("receive_id_env"), "receive_id_env"),
        receive_id_type=receive_id_type,
        failure_alert=failure_alert,
    )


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
                 and schedule.every == 1 and schedule.execute in {"next_open", "next_close"},
                 "CONFIG_INVALID",
                 f"{strategy.type} requires monthly last / next_open or next_close")
    if strategy.type == "nasdaq_guard":
        _require(NASDAQ_ETF in universe and strategy.bond != NASDAQ_ETF, "CONFIG_INVALID",
                 f"nasdaq_guard requires {NASDAQ_ETF} as a non-bond asset")
    if strategy.type == "erp_guard":
        _require(NASDAQ_ETF in universe and GOLD_ETF in universe
                 and strategy.bond not in {NASDAQ_ETF, GOLD_ETF}, "CONFIG_INVALID",
                 f"erp_guard requires {NASDAQ_ETF} and {GOLD_ETF} as non-bond assets")
        if strategy.erp_scope == "dividend":
            dividend_assets = [
                symbol for symbol in universe
                if symbol not in {strategy.bond, NASDAQ_ETF, GOLD_ETF}
            ]
            _require(len(dividend_assets) == 1, "CONFIG_INVALID",
                     "erp_scope=dividend needs exactly one dividend asset")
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
    raw = _load_yaml(path)
    _require(
        "notify" not in raw,
        "CONFIG_INVALID",
        "notify belongs to accounts/<id>/account.yaml; never put receiver addresses or keys in a shared preset",
    )
    _validate_keys(raw, PRESET_KEYS, f"preset {preset_name}")
    declared = raw.get("preset_id")
    _require(
        declared is None or str(declared) == path.stem,
        "CONFIG_INVALID",
        f"preset_id {declared!r} does not match preset file {path.stem}",
    )
    _mapping(raw.get("strategy"), "strategy")
    _mapping(raw.get("schedule"), "schedule")
    _mapping(raw.get("execution"), "execution")
    _mapping(raw.get("fees"), "fees")
    _mapping(raw.get("alerts"), "alerts")
    _validate_keys(raw.get("strategy") or {}, STRATEGY_KEYS, "strategy")
    _validate_keys(raw.get("schedule") or {}, SCHEDULE_KEYS, "schedule")
    _validate_keys(raw.get("execution") or {}, EXECUTION_KEYS, "execution")
    _validate_keys(raw.get("fees") or {}, FEES_KEYS, "fees")
    _validate_keys(raw.get("alerts") or {}, ALERT_KEYS, "alerts")
    return raw


def load_strategy_spec(
    root: Path,
    preset_name: str,
    *,
    target_cash_weight: float | None = None,
) -> StrategySpec:
    """Load the signal layer from one strategy config, without any account.

    ``target_cash_weight`` optionally derives a research/backtest variant with
    a distinct ``strategy_hash``; omitted, it returns the preset unchanged.
    """
    preset = _load_preset(root, preset_name)
    assets = load_assets(root)
    symbols = _universe(preset.get("universe"), assets)
    strategy_raw = preset.get("strategy") or {}
    if target_cash_weight is not None:
        strategy_raw = _with_target_cash_weight(strategy_raw, target_cash_weight)
    strategy = _strategy_config(strategy_raw, len(symbols))
    schedule = _schedule_config(preset.get("schedule") or {})
    return _strategy_spec(
        preset_name,
        symbols,
        strategy,
        schedule,
        _data_source(preset.get("data_source")),
    )


def load_account(root: Path, account_id: str) -> tuple[AccountConfig, SystemConfig, dict[str, Asset]]:
    """Load one account: its preset-derived spec plus personal settings.

    Accounts bound to the same preset share the preset's ``StrategySpec`` and
    signal unless they explicitly override ``strategy.target_cash_weight``;
    that override derives a variant spec with its own ``strategy_hash`` and
    signal.  Personal execution fields never change the spec or signal.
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
    preset_cfg = _strategy_config(preset_strategy, len(universe))
    strategy = _strategy_config(
        _account_strategy_raw(preset_strategy, account_raw.get("strategy"), preset_name),
        len(universe),
    )
    # Personal execution fields never enter the spec identity; target cash does
    # because an account override derives a distinct signal variant.
    spec_strategy = replace(
        strategy,
        min_cash_ratio=preset_cfg.min_cash_ratio,
        execution_buffer=preset_cfg.execution_buffer,
    )
    spec = _strategy_spec(
        preset_name,
        universe,
        spec_strategy,
        schedule,
        _data_source(preset.get("data_source")),
    )
    personal = _deep_merge(preset, account_raw)
    execution = _execution_config(
        personal["execution"] if personal.get("execution") is not None else {}
    )
    fees = _fees_config(personal["fees"] if personal.get("fees") is not None else {})
    alerts = _alerts_config(personal.get("alerts"))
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
        notify=_notify_config(account_raw.get("notify")),
    )
    return config, system, assets
