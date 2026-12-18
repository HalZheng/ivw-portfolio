"""Fixed personal-investor rubric. All returns and turnover are fractions."""

from math import ceil

import pandas as pd

TRADING_DAYS = 252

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

# V3 retains the v2 anchors for shared risk/return measures. CAGR, turnover
# and cost sensitivity use smooth curves in rate() rather than linear anchors.
V3_LINEAR = {
    "max_drawdown": RUBRIC["max_drawdown"],
    "sharpe": RUBRIC["sharpe"],
    "worst_year": RUBRIC["worst_year"],
    "worst_three_year_cagr": RUBRIC["worst_three_year_cagr"],
    "longest_underwater": (5, 504, 0),
    "mean_drawdown": (5, -.05, 0),
    "es_1": (5, -.04, 0),
    "es_5": (5, -.02, 0),
}


def return_points(cagr: float) -> float:
    """v2: diminishing marginal utility, with a smooth tail above 20%."""
    if cagr <= .10:
        return max(0., 250 * cagr)
    if cagr <= .12:
        return 25 + 200 * (cagr - .10)
    if cagr <= .15:
        return 29 + 100 * (cagr - .12)
    if cagr <= .20:
        return 32 + 40 * (cagr - .15)
    return 35 - 1 / (1 + 40 * (cagr - .20))


def scorecard(equity: pd.Series, initial: float, metrics: dict) -> dict:
    """Include the entry day and unfinished drawdowns; require all windows to score."""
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
    return rate(values, "v1")


def scorecard_v3(equity: pd.Series, initial: float, values: dict, trades: int) -> dict:
    """Use the same starting capital and rolling windows as v2, including day one."""
    daily = equity / equity.shift(fill_value=initial) - 1
    drawdown = equity / equity.cummax().clip(lower=initial) - 1
    # Additional 10 bp per traded yuan and CNY 5 per fill on a CNY 100k account.
    drag = values["annual_turnover"] * .001 + trades * TRADING_DAYS / len(daily) * 5 / 100_000
    return rate({
        **{k: v for k, v in values.items() if k != "positive_year_ratio"},
        "mean_drawdown": float(drawdown.mean()),
        "es_1": float(daily.nsmallest(ceil(len(daily) * .01)).mean()),
        "es_5": float(daily.nsmallest(ceil(len(daily) * .05)).mean()),
        "execution_drag": drag,
    }, "v3")


def rate(values: dict, version: str) -> dict:
    if version not in ("v1", "v2", "v3"):
        raise ValueError(f"Unknown rubric: {version}")
    points = {}
    rubric = V3_LINEAR if version == "v3" else RUBRIC
    for key, (weight, low, high) in rubric.items():
        value = values[key]
        if value is not None:
            points[key] = weight * min(1, max(0, (value - low) / (high - low)))
    complete = len(points) == len(rubric)
    if version == "v3":
        points["cagr"] = return_points(values["cagr"]) * 25 / 35
        points["annual_turnover"] = 5 / (1 + values["annual_turnover"] ** 2)
        points["execution_drag"] = 5 / (1 + values["execution_drag"] / .005)
    elif version == "v2":
        points["cagr"] = return_points(values["cagr"])
    return {
        "version": version,
        "total": round(sum(points.values()), 2) if complete else None,
        "points": {k: round(v, 2) for k, v in points.items()},
        "values": values,
    }
