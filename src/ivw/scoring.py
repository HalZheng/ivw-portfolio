"""Fixed personal-investor rubrics. All returns and turnover are fractions."""

from math import ceil

import pandas as pd

TRADING_DAYS = 252

# v1: historical rubric kept for reproducing earlier studies (docs/SCORING.md).
# name: (points, zero-point anchor, full-point anchor)
RUBRIC = {
    "cagr": (35, 0, .12),
    "max_drawdown": (15, -.20, 0),
    "sharpe": (10, 0, 2),
    "longest_underwater": (10, 504, 0),
    "worst_year": (10, -.15, .05),
    "worst_three_year_cagr": (10, 0, .10),
    "positive_year_ratio": (5, .5, 1),
    "annual_turnover": (5, 2, 0),
}

# v4: current rubric replacing v2/v3. CAGR (40) and Sharpe (15) carry more
# weight; the rolling-window and recovery penalties are halved; tail risk keeps
# only ES1 instead of ES1 + ES5 + mean drawdown.
V4_RUBRIC = {
    "cagr": (40, 0, .15),
    "sharpe": (15, 0, 2),
    "max_drawdown": (15, -.20, 0),
    "es_1": (5, -.04, 0),
    "worst_year": (5, -.15, .05),
    "worst_three_year_cagr": (5, 0, .10),
    "longest_underwater": (5, 504, 0),
}
V4_SMOOTH_WEIGHT = 5  # annual_turnover and execution_drag each use a smooth curve


def _linear_points(values: dict, rubric: dict) -> dict:
    points = {}
    for key, (weight, low, high) in rubric.items():
        value = values.get(key)
        if value is not None:
            points[key] = weight * min(1.0, max(0.0, (value - low) / (high - low)))
    return points


def scorecard(equity: pd.Series, initial: float, metrics: dict) -> dict:
    """Legacy v1 scorecard. Include the entry day and unfinished drawdowns."""
    curve = pd.concat([pd.Series([initial]), equity], ignore_index=True)
    underwater = curve < curve.cummax()
    duration = underwater.groupby((~underwater).cumsum()).cumsum()
    year = curve.pct_change(TRADING_DAYS, fill_method=None).dropna()
    three = curve.pct_change(3 * TRADING_DAYS, fill_method=None).dropna()
    values = {
        **{k: metrics[k] for k in ("cagr", "max_drawdown", "sharpe", "annual_turnover")},
        "longest_underwater": int(duration.max()),
        "worst_year": float(year.min()) if not year.empty else None,
        "positive_year_ratio": float((year > 0).mean()) if not year.empty else None,
        "worst_three_year_cagr": float((1 + three.min()) ** (1 / 3) - 1) if not three.empty else None,
    }
    points = _linear_points(values, RUBRIC)
    return {
        "version": "v1",
        "total": round(sum(points.values()), 2) if len(points) == len(RUBRIC) else None,
        "points": {k: round(v, 2) for k, v in points.items()},
        "values": values,
    }


def scorecard_v4(equity: pd.Series, initial: float, metrics: dict, trades: int) -> dict:
    """Current scorecard: return/Sharpe/cost focus with lighter path penalties.

    Requires at least 756 daily returns for a total score (worst three-year CAGR
    needs the full rolling window). Entry-day P&L and unfinished drawdowns are
    included, matching v1's measurement conventions.
    """
    curve = pd.concat([pd.Series([initial]), equity], ignore_index=True)
    underwater = curve < curve.cummax()
    duration = underwater.groupby((~underwater).cumsum()).cumsum()
    year = curve.pct_change(TRADING_DAYS, fill_method=None).dropna()
    three = curve.pct_change(3 * TRADING_DAYS, fill_method=None).dropna()
    daily = equity / equity.shift(fill_value=initial) - 1
    # Same 10 bp extra cost plus CNY 5 per fill estimate on a CNY 100k account.
    drag = (
        metrics["annual_turnover"] * .001
        + trades * TRADING_DAYS / len(daily) * 5 / 100_000
    )
    values = {
        "cagr": metrics["cagr"],
        "sharpe": metrics["sharpe"],
        "max_drawdown": metrics["max_drawdown"],
        "es_1": float(daily.nsmallest(ceil(len(daily) * .01)).mean()) if len(daily) else None,
        "worst_year": float(year.min()) if not year.empty else None,
        "worst_three_year_cagr": float((1 + three.min()) ** (1 / 3) - 1) if not three.empty else None,
        "longest_underwater": int(duration.max()),
        "annual_turnover": metrics["annual_turnover"],
        "execution_drag": drag,
    }
    points = _linear_points(values, V4_RUBRIC)
    if values["annual_turnover"] is not None:
        points["annual_turnover"] = V4_SMOOTH_WEIGHT / (1 + values["annual_turnover"] ** 2)
    if values["execution_drag"] is not None:
        points["execution_drag"] = (
            V4_SMOOTH_WEIGHT / (1 + values["execution_drag"] / .005)
        )
    complete = len(points) == len(V4_RUBRIC) + 2
    return {
        "version": "v4",
        "total": round(sum(points.values()), 2) if complete else None,
        "points": {k: round(v, 2) for k, v in points.items()},
        "values": values,
    }
