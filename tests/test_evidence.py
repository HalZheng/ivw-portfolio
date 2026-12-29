"""重叠窗口证据工具（有效独立窗口、HAC CI、月度收益差）的单元测试。"""

from __future__ import annotations

import math

import pandas as pd

from ivw.evidence import (
    effective_windows,
    mean_ci,
    monthly_returns,
    paired_monthly_difference,
)


def test_effective_windows_folds_rolling_overlap():
    # 12 个 756 日窗口、每 63 日步进一次：1 + 11*63/756 ≈ 1.92 个独立窗口
    assert abs(effective_windows(12, 63, 756) - (1 + 11 * 63 / 756)) < 1e-9
    assert effective_windows(1, 63, 756) == 1.0
    assert effective_windows(0, 63, 756) == 0.0


def test_mean_ci_hac_widens_for_autocorrelated_series():
    independent = [1.0, -1.0] * 30
    smooth = [math.sin(i / 3.0) for i in range(60)]
    plain = mean_ci(smooth, lag=0)
    hac = mean_ci(smooth, lag=6)
    assert plain["ci"] == plain["hac_ci"]
    assert hac["hac_se"] > hac["se"] * 1.5
    assert (hac["hac_ci"][1] - hac["hac_ci"][0]) > (hac["ci"][1] - hac["ci"][0])
    # 独立交替序列在 lag 0 下标准误应约为 sqrt(var)/sqrt(n)
    result = mean_ci(independent, lag=0)
    assert result["n"] == 60 and result["mean"] == 0.0


def test_mean_ci_small_samples():
    assert mean_ci([], 0)["mean"] is None
    single = mean_ci([0.5], 3)
    assert single["mean"] == 0.5 and single["ci"] is None
    two = mean_ci([1.0, 2.0], 4)
    assert two["lag"] == 1  # lag 被 n-1 截断


def test_monthly_pair_difference_aligns_and_compounds():
    index = pd.bdate_range("2024-01-01", "2024-06-28")
    lhs = pd.Series([1.0, 1.02, 1.04, 1.04, 1.06, 1.08], index=index[[0, 20, 40, 60, 80, 100]])
    # 重新索引成完整日频、前值填充，保证月度重采样可用
    lhs = lhs.reindex(index).ffill()
    rhs = pd.Series(1.0, index=index)
    assert len(monthly_returns(lhs)) >= 4
    diff = paired_monthly_difference(lhs, rhs)
    assert diff.index.is_monotonic_increasing
    assert (diff >= 0).all() and diff.sum() > 0
