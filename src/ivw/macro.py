"""Macro inputs for the equity-bond spread (ERP) overlay.

The strategy layer reads one committed daily input file:
``data/macro/cn_erp_inputs.csv`` with columns ``date,dividend_yield,cn10_yield,spread``
(percent).  ``scripts/update_macro_erp.py`` refreshes it from the public CSI and
Eastmoney endpoints.  Set ``IVW_ERP_INPUTS`` to override the path in tests or
research runs.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from .calendar import anchor_session
from .errors import fail

DEFAULT_INPUT = Path("data/macro/cn_erp_inputs.csv")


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
