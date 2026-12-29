"""重叠窗口的证据强度：有效独立窗口数与均值差异的置信区间。

滚动 3 年评分窗口（756 个交易日）每 63 个交易日步进一次，相邻窗口重叠约 92%；
把 N 个胜场当成 N 次独立验证会高估证据。本模块只做算术，不改策略、不读数据文件：

- :func:`effective_windows` —— 按窗口长度与步长折算有效独立窗口数；
- :func:`mean_ci` —— 均值与朴素 / HAC（Bartlett 核）95% 置信区间；
- :func:`paired_monthly_difference` —— 两条净值曲线的月度收益差序列。
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
import pandas as pd

Z95 = 1.959963984540054


def effective_windows(n_windows: int, step: int, window_len: int) -> float:
    """N 个按 ``step`` 步进、长度 ``window_len`` 的重叠窗口折算成的独立窗口数。"""
    if n_windows <= 1:
        return float(max(n_windows, 0))
    return 1.0 + (n_windows - 1) * float(step) / float(window_len)


def mean_ci(values: Sequence[float], lag: int = 0) -> dict[str, Any]:
    """均值、朴素 95%CI 与 HAC(Bartlett) 95%CI。``lag=0`` 时两者相同。"""
    arr = np.asarray([float(v) for v in values], dtype=float)
    n = int(arr.size)
    if n == 0:
        return {"n": 0, "mean": None, "se": None, "ci": None, "hac_se": None, "hac_ci": None,
                "lag": max(0, int(lag))}
    mean = float(arr.mean())
    if n < 2:
        return {"n": n, "mean": mean, "se": None, "ci": None, "hac_se": None, "hac_ci": None,
                "lag": max(0, int(lag))}
    centered = arr - mean
    gamma0 = float(np.dot(centered, centered) / n)
    eff_lag = min(max(0, int(lag)), n - 1)
    var_hac = gamma0
    for k in range(1, eff_lag + 1):
        gamma = float(np.dot(centered[k:], centered[:-k]) / n)
        var_hac += 2.0 * (1.0 - k / (eff_lag + 1.0)) * gamma
    dof = max(n - 1, 1)
    naive_se = math.sqrt(max(gamma0, 0.0) / dof)
    hac_se = math.sqrt(max(var_hac, 0.0) / dof)
    return {
        "n": n,
        "mean": mean,
        "se": naive_se,
        "ci": (mean - Z95 * naive_se, mean + Z95 * naive_se),
        "hac_se": hac_se,
        "hac_ci": (mean - Z95 * hac_se, mean + Z95 * hac_se),
        "lag": eff_lag,
    }


def monthly_returns(equity: pd.Series) -> pd.Series:
    """把净值曲线（日频）压成自然月收益序列（首月不完整，丢弃）。"""
    month_end = equity.resample("ME").last().dropna()
    return month_end.pct_change().dropna()


def paired_monthly_difference(lhs: pd.Series, rhs: pd.Series) -> pd.Series:
    """两条净值曲线的月度收益差（``lhs - rhs``，单位：小数）。"""
    left = monthly_returns(lhs)
    right = monthly_returns(rhs)
    index = left.index.intersection(right.index)
    return (left.loc[index] - right.loc[index]).sort_index()
