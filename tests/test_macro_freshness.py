"""ERP macro input freshness: stale warnings, macro_hash and cached-signal reuse."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ivw.config import load_strategy_spec
from ivw.macro import (
    ERP_MACRO_STALE_PREFIX,
    erp_macro_fingerprint,
    erp_macro_stale_warning,
    spread_asof,
    spread_fingerprint,
)
from ivw.signal import (
    build_signal,
    load_signal,
    signal_matches,
    signal_to_dict,
    verify_signal,
    write_signal,
)

ROOT = Path(__file__).resolve().parents[1]
ASOF = pd.Timestamp("2026-09-30")


def _spread_csv(path: Path, end: str, periods: int = 1400) -> Path:
    dates = pd.bdate_range(end=end, periods=periods)
    spread = np.round(2.5 + 0.6 * np.sin(np.arange(len(dates)) / 40.0), 6)
    pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "spread": spread}).to_csv(path, index=False)
    return path


def _panel(symbols: tuple[str, ...]) -> pd.DataFrame:
    index = pd.bdate_range("2024-01-02", ASOF)
    rng = np.random.default_rng(3)
    frames = {
        symbol: 100 * np.cumprod(1 + rng.normal(0.0002, 0.01, len(index))) for symbol in symbols
    }
    return pd.DataFrame(frames, index=index)


_ACTIONS_COLUMNS = [
    "symbol", "ex_date", "record_date", "pay_date", "type", "cash_per_share", "ratio", "source",
]


def test_stale_warning_compares_macro_end_with_signal_date(tmp_path, monkeypatch):
    path = _spread_csv(tmp_path / "spread.csv", end="2026-09-25")
    monkeypatch.setenv("IVW_ERP_INPUTS", str(path))

    assert spread_asof() == pd.Timestamp("2026-09-25")
    assert erp_macro_stale_warning("2026-09-25") is None
    warning = erp_macro_stale_warning("2026-09-30")
    assert warning is not None
    assert warning.startswith(ERP_MACRO_STALE_PREFIX)
    assert "2026-09-25" in warning and "2026-09-30" in warning
    assert "update_macro_erp.py" in warning


def test_spread_fingerprint_tracks_values_and_only_erp_strategies(tmp_path, monkeypatch):
    fresh = _spread_csv(tmp_path / "fresh.csv", end="2026-09-30")
    monkeypatch.setenv("IVW_ERP_INPUTS", str(fresh))
    first = spread_fingerprint()
    assert erp_macro_fingerprint("erp_guard") == first
    assert erp_macro_fingerprint("multi_cap") is None
    assert erp_macro_fingerprint("inverse_vol") is None

    frame = pd.read_csv(fresh)
    frame.loc[len(frame) - 1, "spread"] = float(frame.loc[len(frame) - 1, "spread"]) + 0.05
    frame.to_csv(fresh, index=False)
    from ivw.macro import _load_spread

    _load_spread.cache_clear()
    assert spread_fingerprint() != first


def test_signal_warns_on_stale_macro_and_ties_cache_to_macro_hash(tmp_path, monkeypatch):
    spec = load_strategy_spec(ROOT, "guard-4-515450-erp")
    panel = _panel(spec.universe)
    actions = pd.DataFrame(columns=_ACTIONS_COLUMNS)

    fresh = _spread_csv(tmp_path / "fresh.csv", end="2026-09-30")
    monkeypatch.setenv("IVW_ERP_INPUTS", str(fresh))
    good = build_signal(spec, panel, actions, ASOF, source="fixture", data_hash="d")
    assert not any(item.startswith(ERP_MACRO_STALE_PREFIX) for item in good.warnings)
    assert good.macro_hash == spread_fingerprint()
    assert good.macro_asof == ASOF
    verify_signal(good)

    directory = tmp_path / "signal"
    write_signal(directory, good)
    text = (directory / "signal.md").read_text(encoding="utf-8")
    assert "ERP 宏观输入最新：2026-09-30" in text
    payload = signal_to_dict(load_signal(directory))
    assert payload["macro_hash"] == good.macro_hash and payload["macro_asof"] == "2026-09-30"

    stale = _spread_csv(tmp_path / "stale.csv", end="2026-09-25")
    monkeypatch.setenv("IVW_ERP_INPUTS", str(stale))
    lagging = build_signal(spec, panel, actions, ASOF, source="fixture", data_hash="d")
    warnings = [item for item in lagging.warnings if item.startswith(ERP_MACRO_STALE_PREFIX)]
    assert len(warnings) == 1 and "2026-09-25" in warnings[0]
    assert lagging.macro_hash != good.macro_hash
    assert lagging.signal_hash != good.signal_hash

    # A cached artifact only matches the macro input it was built from.
    assert signal_matches(
        good, spec=spec, signal_day=ASOF, data_hash="d", source="fixture",
        macro_hash=good.macro_hash,
    )
    assert not signal_matches(
        good, spec=spec, signal_day=ASOF, data_hash="d", source="fixture",
        macro_hash=lagging.macro_hash,
    )
    assert not signal_matches(
        good, spec=spec, signal_day=ASOF, data_hash="d", source="fixture", macro_hash=None,
    )


def test_non_erp_signal_keeps_no_macro_fields(monkeypatch):
    spec = load_strategy_spec(ROOT, "guard-4-515450")
    panel = _panel(spec.universe)
    actions = pd.DataFrame(columns=_ACTIONS_COLUMNS)
    signal = build_signal(spec, panel, actions, ASOF, source="fixture", data_hash="d")
    assert signal.macro_hash is None and signal.macro_asof is None
    assert "macro_hash" not in signal_to_dict(signal)
    assert signal_matches(
        signal, spec=spec, signal_day=ASOF, data_hash="d", source="fixture", macro_hash=None,
    )


def test_default_erp_signal_overlay_needs_spread_window(monkeypatch, tmp_path):
    """Sanity: without enough spread history the overlay is skipped without error."""
    spec = load_strategy_spec(ROOT, "guard-4-515450-erp")
    short = _spread_csv(tmp_path / "short.csv", end="2026-09-30", periods=200)
    monkeypatch.setenv("IVW_ERP_INPUTS", str(short))
    panel = _panel(spec.universe)
    actions = pd.DataFrame(columns=_ACTIONS_COLUMNS)
    signal = build_signal(spec, panel, actions, ASOF, source="fixture", data_hash="d")
    assert signal.macro_hash is not None
    assert sum(signal.targets.values()) == pytest.approx(1.0, abs=1e-4)
