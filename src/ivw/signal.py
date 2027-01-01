"""Strategy signal layer.

A signal is the frozen output of one strategy on one signal date: target
weights, the reference prices used to reach them, and the fingerprints of the
strategy and market data behind them.  It never depends on any holdings, so
the same signal can be pushed to everyone and turned into per-account plans.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from .calendar import as_timestamp, effective_date
from .config import StrategySpec
from .errors import ACTIONS_MISSING_WARNING, SYNTHETIC_DATA_WARNING, fail
from .fsutil import atomic_write_text
from .macro import erp_macro_stale_warning, spread_asof, spread_fingerprint
from .strategy import compute_targets

SCHEMA_VERSION = "1.0"
# Bump when target weights can change without any config or market change
# (algorithm or scoring edits).  It is part of the signal payload so cached
# signals, plans and execution-day revalidation all invalidate together.
STRATEGY_ALGORITHM_VERSION = "3"


@dataclass(frozen=True)
class Signal:
    preset: str
    universe: tuple[str, ...]
    strategy_hash: str
    signal_date: pd.Timestamp
    effective_date: pd.Timestamp
    targets: dict[str, float]
    volatility_annualized: dict[str, float]
    prices: dict[str, float]
    source: str
    data_hash: str
    warnings: tuple[str, ...]
    signal_hash: str
    algorithm_version: str = STRATEGY_ALGORITHM_VERSION
    bond_cap: float | None = None
    bond_cap_replay_start: pd.Timestamp | None = None
    bond_cap_replay_months: int = 0
    macro_hash: str | None = None
    macro_asof: pd.Timestamp | None = None


def signal_key(spec: StrategySpec, source: str) -> str:
    return f"{spec.preset}-{spec.strategy_hash[:8]}-{source}"


def signal_root(root: str | Path, spec: StrategySpec, source: str) -> Path:
    return Path(root) / "out" / "signals" / signal_key(spec, source)


def signal_dir(
    root: str | Path,
    spec: StrategySpec,
    source: str,
    signal_date: pd.Timestamp,
) -> Path:
    return signal_root(root, spec, source) / signal_date.strftime("%Y-%m-%d")


def _hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _signal_payload(signal: Signal) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "algorithm_version": signal.algorithm_version,
        "preset": signal.preset,
        "universe": list(signal.universe),
        "strategy_hash": signal.strategy_hash,
        "signal_date": signal.signal_date.strftime("%Y-%m-%d"),
        "effective_date": signal.effective_date.strftime("%Y-%m-%d"),
        "targets": {symbol: round(value, 6) for symbol, value in signal.targets.items()},
        "volatility_annualized": {
            symbol: round(value, 6) for symbol, value in signal.volatility_annualized.items()
        },
        "prices": {symbol: round(value, 3) for symbol, value in signal.prices.items()},
        "source": signal.source,
        "data_hash": signal.data_hash,
        "warnings": list(signal.warnings),
    }
    if signal.bond_cap is not None:
        payload["bond_cap"] = round(signal.bond_cap, 6)
        payload["bond_cap_replay_start"] = (
            signal.bond_cap_replay_start.strftime("%Y-%m-%d")
            if signal.bond_cap_replay_start is not None else None
        )
        payload["bond_cap_replay_months"] = int(signal.bond_cap_replay_months)
    if signal.macro_hash is not None:
        payload["macro_hash"] = signal.macro_hash
    if signal.macro_asof is not None:
        payload["macro_asof"] = signal.macro_asof.strftime("%Y-%m-%d")
    return payload


def signal_matches(
    signal: Signal,
    *,
    spec: StrategySpec,
    signal_day: pd.Timestamp,
    data_hash: str,
    source: str,
    macro_hash: str | None,
) -> bool:
    """Whether a cached signal artifact still matches the inputs it was built from."""
    return (
        signal.preset == spec.preset
        and signal.strategy_hash == spec.strategy_hash
        and signal.source == source
        and signal.signal_date == signal_day
        and signal.effective_date == effective_date(spec.schedule, signal_day)
        and signal.data_hash == data_hash
        and signal.algorithm_version == STRATEGY_ALGORITHM_VERSION
        and signal.macro_hash == macro_hash
    )


def verify_signal(signal: Signal) -> None:
    """Recompute the content hash so an edited signal file is never trusted."""
    expected = _hash(_signal_payload(signal))
    if signal.signal_hash != expected:
        fail(
            "SIGNAL_INVALID",
            f"signal_hash mismatch: file says {signal.signal_hash}, content hashes to {expected}",
        )


def build_signal(
    spec: StrategySpec,
    panel: pd.DataFrame,
    actions: pd.DataFrame,
    as_of: pd.Timestamp,
    *,
    source: str,
    data_hash: str,
) -> Signal:
    target = compute_targets(spec, panel, actions, as_of)
    warnings: list[str] = []
    if source == "fixture":
        warnings.append(SYNTHETIC_DATA_WARNING)
    has_actions = (
        actions is not None
        and not actions.empty
        and "symbol" in actions.columns
        and actions["symbol"].astype(str).isin(set(spec.universe)).any()
    )
    if not has_actions:
        warnings.append(ACTIONS_MISSING_WARNING)
    macro_hash: str | None = None
    macro_asof: pd.Timestamp | None = None
    if spec.strategy.type == "erp_guard":
        macro_hash = spread_fingerprint()
        macro_asof = spread_asof()
        stale_warning = erp_macro_stale_warning(target.signal_date)
        if stale_warning:
            warnings.append(stale_warning)
    warnings = tuple(warnings)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "algorithm_version": STRATEGY_ALGORITHM_VERSION,
        "preset": spec.preset,
        "universe": list(spec.universe),
        "strategy_hash": spec.strategy_hash,
        "signal_date": target.signal_date.strftime("%Y-%m-%d"),
        "effective_date": target.effective_date.strftime("%Y-%m-%d"),
        "targets": {symbol: round(value, 6) for symbol, value in target.weights.items()},
        "volatility_annualized": {
            symbol: round(value, 6) for symbol, value in target.volatility_annualized.items()
        },
        "prices": {symbol: round(value, 3) for symbol, value in target.prices.items()},
        "source": source,
        "data_hash": data_hash,
        "warnings": list(warnings),
    }
    if target.bond_cap is not None:
        payload["bond_cap"] = round(target.bond_cap, 6)
        payload["bond_cap_replay_start"] = (
            target.bond_cap_replay_start.strftime("%Y-%m-%d")
            if target.bond_cap_replay_start is not None else None
        )
        payload["bond_cap_replay_months"] = int(target.bond_cap_replay_months)
    if macro_hash is not None:
        payload["macro_hash"] = macro_hash
    if macro_asof is not None:
        payload["macro_asof"] = macro_asof.strftime("%Y-%m-%d")
    return Signal(
        preset=spec.preset,
        universe=spec.universe,
        strategy_hash=spec.strategy_hash,
        signal_date=target.signal_date,
        effective_date=target.effective_date,
        targets={symbol: float(value) for symbol, value in payload["targets"].items()},
        volatility_annualized={
            symbol: float(value) for symbol, value in payload["volatility_annualized"].items()
        },
        prices={symbol: float(value) for symbol, value in payload["prices"].items()},
        source=source,
        data_hash=data_hash,
        warnings=warnings,
        signal_hash=_hash(payload),
        algorithm_version=STRATEGY_ALGORITHM_VERSION,
        bond_cap=target.bond_cap,
        bond_cap_replay_start=target.bond_cap_replay_start,
        bond_cap_replay_months=target.bond_cap_replay_months,
        macro_hash=macro_hash,
        macro_asof=macro_asof,
    )


def signal_to_dict(signal: Signal) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "preset": signal.preset,
        "universe": list(signal.universe),
        "strategy_hash": signal.strategy_hash,
        "signal_date": signal.signal_date.strftime("%Y-%m-%d"),
        "effective_date": signal.effective_date.strftime("%Y-%m-%d"),
        "targets": dict(signal.targets),
        "volatility_annualized": dict(signal.volatility_annualized),
        "prices": dict(signal.prices),
        "source": signal.source,
        "data_hash": signal.data_hash,
        "algorithm_version": signal.algorithm_version,
        "warnings": list(signal.warnings),
        "signal_hash": signal.signal_hash,
        "bond_cap": signal.bond_cap,
        "bond_cap_replay_start": (
            signal.bond_cap_replay_start.strftime("%Y-%m-%d")
            if signal.bond_cap_replay_start is not None else None
        ),
        "bond_cap_replay_months": signal.bond_cap_replay_months,
        **(
            {"macro_hash": signal.macro_hash, "macro_asof": signal.macro_asof.strftime("%Y-%m-%d")}
            if signal.macro_hash is not None and signal.macro_asof is not None else {}
        ),
    }


def signal_from_dict(raw: dict[str, Any]) -> Signal:
    if not isinstance(raw, dict) or "signal_hash" not in raw:
        fail("SIGNAL_INVALID", "signal file must be a JSON object with signal_hash")
    try:
        return Signal(
            preset=str(raw["preset"]),
            universe=tuple(str(item) for item in raw["universe"]),
            strategy_hash=str(raw["strategy_hash"]),
            signal_date=as_timestamp(raw["signal_date"]),
            effective_date=as_timestamp(raw["effective_date"]),
            targets={str(key): float(value) for key, value in raw["targets"].items()},
            volatility_annualized={
                str(key): float(value) for key, value in raw["volatility_annualized"].items()
            },
            prices={str(key): float(value) for key, value in raw["prices"].items()},
            source=str(raw["source"]),
            data_hash=str(raw["data_hash"]),
            warnings=tuple(str(item) for item in raw.get("warnings") or []),
            signal_hash=str(raw["signal_hash"]),
            algorithm_version=str(raw.get("algorithm_version") or ""),
            bond_cap=float(raw["bond_cap"]) if raw.get("bond_cap") is not None else None,
            bond_cap_replay_start=(
                as_timestamp(raw["bond_cap_replay_start"])
                if raw.get("bond_cap_replay_start") else None
            ),
            bond_cap_replay_months=int(raw.get("bond_cap_replay_months") or 0),
            macro_hash=str(raw["macro_hash"]) if raw.get("macro_hash") is not None else None,
            macro_asof=(
                as_timestamp(raw["macro_asof"]) if raw.get("macro_asof") else None
            ),
        )
    except (KeyError, TypeError, ValueError) as exc:
        fail("SIGNAL_INVALID", f"signal file is not readable: {exc}")


def write_signal(directory: str | Path, signal: Signal) -> Path:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        path / "signal.json",
        json.dumps(signal_to_dict(signal), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    rows = [
        {
            "symbol": symbol,
            "target_weight": weight,
            "price": signal.prices.get(symbol, ""),
            "volatility_annualized": signal.volatility_annualized.get(symbol, ""),
        }
        for symbol, weight in signal.targets.items()
    ]
    atomic_write_text(path / "targets.csv", pd.DataFrame(rows).to_csv(index=False))

    lines = [
        f"# {signal.signal_date.strftime('%Y-%m-%d')} 目标权重 · {signal.preset}",
        "",
        f"- 信号日：**{signal.signal_date.strftime('%Y-%m-%d')} 收盘**",
        f"- 执行日：**{signal.effective_date.strftime('%Y-%m-%d')}**"
        "（按预设 `schedule.execute` 成交；内置预设为执行日收盘）",
        f"- 数据源：{signal.source}｜data_hash：`{signal.data_hash}`",
        f"- strategy_hash：`{signal.strategy_hash}`｜signal_hash：`{signal.signal_hash}`",
    ]
    if signal.bond_cap is not None and signal.bond_cap_replay_start is not None:
        lines.append(
            f"- 债仓上限：{signal.bond_cap:.0%}（本次回放到 **"
            f"{signal.bond_cap_replay_start.strftime('%Y-%m-%d')}**，"
            f"共 {signal.bond_cap_replay_months} 个月度档位）"
        )
    if signal.macro_asof is not None and signal.macro_hash is not None:
        lines.append(
            f"- ERP 宏观输入最新：{signal.macro_asof.strftime('%Y-%m-%d')}"
            f"｜macro_hash：`{signal.macro_hash}`"
        )
    lines += [
        "",
        "## 目标权重",
        "",
        "| 代码 | 目标权重 | 参考价 | 年化波动率 |",
        "|---|---:|---:|---:|",
    ]
    for symbol, weight in signal.targets.items():
        price = signal.prices.get(symbol)
        volatility = signal.volatility_annualized.get(symbol)
        lines.append(
            f"| {symbol} | {weight:.2%} | "
            f"{'-' if price is None else f'{price:.3f}'} | "
            f"{'-' if volatility is None else f'{volatility:.2%}'} |"
        )
    if signal.warnings:
        lines.extend(["", "## 警告", ""])
        lines.extend(f"- {warning}" for warning in signal.warnings)
    lines.extend([
        "",
        "## 说明",
        "",
        "- 本信号不含任何持仓信息，同一策略的每个人收到相同的目标权重。",
        (
            "- 个人调仓计划请用 `ivw plan --account <id> --as-of "
            f"{signal.signal_date.strftime('%Y-%m-%d')}` 生成。"
        ),
    ])
    atomic_write_text(path / "signal.md", "\n".join(lines) + "\n")
    return path


def load_signal(directory: str | Path) -> Signal:
    path = Path(directory) / "signal.json"
    if not path.exists():
        fail("SIGNAL_MISSING", f"signal not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail("SIGNAL_INVALID", f"signal is not valid JSON: {exc}")
    return signal_from_dict(raw)
