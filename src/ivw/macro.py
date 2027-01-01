"""Macro inputs for the equity-bond spread (ERP) overlay.

The strategy layer reads one committed daily input file:
``data/macro/cn_erp_inputs.csv`` with columns ``date,dividend_yield,cn10_yield,spread``
(percent).  ``scripts/update_macro_erp.py`` refreshes it from the public CSI and
Eastmoney endpoints.  Set ``IVW_ERP_INPUTS`` to override the path in tests or
research runs.
"""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from .calendar import anchor_session
from .errors import fail

DEFAULT_INPUT = Path("data/macro/cn_erp_inputs.csv")
ERP_MACRO_STALE_PREFIX = "ERP_MACRO_STALE"


def input_path() -> Path:
    return Path(os.environ.get("IVW_ERP_INPUTS", str(DEFAULT_INPUT)))


@lru_cache(maxsize=4)
def _load_spread(path: str, mtime_ns: int) -> pd.Series:
    frame = pd.read_csv(path, parse_dates=["date"])
    if not {"date", "spread"}.issubset(frame.columns):
        fail("DATA_INVALID", f"{path} must have date and spread columns")
    spread = pd.to_numeric(frame.set_index("date")["spread"], errors="coerce").dropna().sort_index()
    spread.index = pd.DatetimeIndex(spread.index).normalize()
    return spread[~spread.index.duplicated(keep="last")]


def load_spread() -> pd.Series:
    path = input_path()
    if not path.is_file():
        fail(
            "DATA_MISSING",
            f"missing ERP macro input {path}; refresh with `python scripts/update_macro_erp.py`",
        )
    return _load_spread(str(path), path.stat().st_mtime_ns)


def spread_asof() -> pd.Timestamp:
    """Last date covered by the committed ERP macro input."""
    spread = load_spread()
    if spread.empty:
        fail("DATA_INVALID", "ERP macro input has no rows")
    return pd.Timestamp(spread.index[-1])


def spread_fingerprint() -> str:
    """Content fingerprint of the spread series used to tie signals to their macro input.

    Formatting-only edits do not change it; any date or value change does, so a
    cached signal built from an older macro file is rebuilt after a refresh.
    """
    spread = load_spread()
    payload = "\n".join(
        f"{stamp.strftime('%Y-%m-%d')},{float(value):.10g}" for stamp, value in spread.items()
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def erp_macro_fingerprint(strategy_type: str) -> str | None:
    """Macro fingerprint for strategies that read the ERP input, else ``None``."""
    if strategy_type != "erp_guard":
        return None
    return spread_fingerprint()


def erp_macro_stale_warning(signal_date) -> str | None:
    """Warning text when the macro input ends before the signal date, else ``None``.

    Never raises for a merely stale file: the signal still computes from the
    latest available rows, but says so in ``warnings`` so a stale-macro target
    is not mistaken for a fresh one.  Refresh with ``scripts/update_macro_erp.py``.
    """
    last = spread_asof()
    stamp = pd.Timestamp(signal_date).normalize()
    if last >= stamp:
        return None
    return (
        f"{ERP_MACRO_STALE_PREFIX}: ERP macro input ends {last.date()}, before signal date "
        f"{stamp.date()}; refresh with `python scripts/update_macro_erp.py` and rebuild the signal"
    )


def _q_at(spread: pd.Series, stamp: pd.Timestamp, window: int) -> float:
    sub = spread.loc[:stamp]
    if len(sub) < window:
        return float("nan")
    values = sub.iloc[-window:].to_numpy(dtype=float)
    return float((values[:-1] < values[-1]).mean())


def erp_percentile_q(signal_date, window: int, smooth: int) -> float | None:
    """Smoothed percentile score q in [-1, 1] known at the monthly signal close.

    Mirrors ``research/macro/macro_core.erp_percentile_targets``: the current
    spread is ranked against the prior ``window - 1`` daily spreads up to the
    month-end signal, then averaged over the last ``smooth`` monthly signals.
    Returns None when history is insufficient (no overlay that month).
    """
    stamp = pd.Timestamp(signal_date).normalize()
    spread = load_spread()
    scores = []
    for k in range(max(1, int(smooth))):
        if k == 0:
            anchor = stamp
        else:
            month_start = stamp.replace(day=1) - pd.offsets.MonthBegin(k)
            anchor = anchor_session(month_start, "month", "last")
        rank = _q_at(spread, anchor, int(window))
        if not np.isfinite(rank):
            return None
        scores.append(2.0 * rank - 1.0)
    return float(np.mean(scores))
