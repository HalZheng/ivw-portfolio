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

from .calendar import as_timestamp
from .config import StrategySpec
from .errors import SYNTHETIC_DATA_WARNING, fail
from .strategy import compute_targets

SCHEMA_VERSION = "1.0"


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
    warnings = (SYNTHETIC_DATA_WARNING,) if source == "fixture" else ()
    payload = {
        "schema_version": SCHEMA_VERSION,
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
        "warnings": list(signal.warnings),
        "signal_hash": signal.signal_hash,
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
        )
    except (KeyError, TypeError, ValueError) as exc:
        fail("SIGNAL_INVALID", f"signal file is not readable: {exc}")


def write_signal(directory: str | Path, signal: Signal) -> Path:
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    (path / "signal.json").write_text(
        json.dumps(signal_to_dict(signal), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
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
    pd.DataFrame(rows).to_csv(path / "targets.csv", index=False)

    lines = [
        f"# {signal.signal_date.strftime('%Y-%m-%d')} 目标权重 · {signal.preset}",
        "",
        f"- 信号日：**{signal.signal_date.strftime('%Y-%m-%d')} 收盘**",
        f"- 执行日：**{signal.effective_date.strftime('%Y-%m-%d')} 开盘**",
        f"- 数据源：{signal.source}｜data_hash：`{signal.data_hash}`",
        f"- strategy_hash：`{signal.strategy_hash}`｜signal_hash：`{signal.signal_hash}`",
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
    (path / "signal.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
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
