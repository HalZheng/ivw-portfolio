"""Compare the four public presets on the same checked sample, never on live holdings."""

from dataclasses import replace
from pathlib import Path

import pandas as pd
from compare_defense import BASE, FOLDER, market_sample

from ivw.backtest import run_backtest, with_preset
from ivw.data import MarketData
from ivw.errors import InvVolError
from ivw.strategy import portfolio_targets

SYMBOLS = [*BASE, "159985"]
# Cumulative scenario changes during an interval without rebalancing, not forecasts.
SHOCKS = {
    "equity_crash": [.03, -.30, .05, -.40, -.10],
    "rates": [-.12, -.15, -.20, -.25, .05],
    "joint_selloff": [-.08, -.25, -.20, -.35, -.30],
    "commodity_reversal": [0, -.05, -.25, -.05, -.40],
    "qdii_discount": [0, 0, 0, -.15, 0],
}
SCENARIOS = [
    ("open", 0, 0, False), ("late1", 1, 0, False), ("late2", 2, 0, False), ("late3", 3, 0, False),
    ("late5", 5, 0, False), ("slip10", 0, 10, False), ("slip50", 0, 50, False),
    ("late2_slip20", 2, 20, False), ("frozen", 0, 0, True),
    ("frozen_late1_slip10", 1, 10, True),
]


def main():
    FOLDER.mkdir(parents=True, exist_ok=True)
    config, close, op, actions, total, _, _, days, fingerprint = market_sample(SYMBOLS, False)
    executions, stress, attribution = [], [], []
    for preset in ["c0-270", "adaptive-4", "diversified-5", "balanced-5"]:
        cfg = with_preset(config, Path("."), preset, execute="next_open")
        cols = list(cfg.universe)
        events = actions[actions.symbol.isin(cols)]
        market = MarketData(close[cols], events, total[cols])
        signals = {d: portfolio_targets(market, cols, d, cfg.strategy)[0] for d in days}
        for name, delay, slip, frozen in SCENARIOS:
            row = dict(preset=preset, scenario=name, fingerprint=fingerprint)
            try:
                result = run_backtest(replace(cfg, slippage_bps=slip), close, op, events,
                                      fingerprint, research_targets=signals.__getitem__,
                                      execution_delay=delay, freeze_orders=frozen)
            except InvVolError as exc:
                if name == "open" or exc.code not in ("CASH_FLOOR_BREACH", "SPLIT_REVIEW", "DATA_MISSING"):
                    raise
                executions.append(dict(**row, status=exc.code, reason=exc.message))
                continue
            card = result.metrics["scorecard_v4"]
            executions.append(dict(**row, status="OK", score=card["total"], **card["values"]))
            if name != "open":
                continue
            attribution.append(result.attribution.reset_index().assign(preset=preset))
            for shock, changes in SHOCKS.items():
                loss = result.weights[cols] @ pd.Series(changes, index=SYMBOLS)[cols]
                stress.append(dict(preset=preset, scenario=shock, worst=loss.min(),
                                   median=loss.median(), date=loss.idxmin()))
    for key, frame in [("execution", pd.DataFrame(executions)), ("shock", pd.DataFrame(stress)),
                       ("contribution", pd.concat(attribution))]:
        frame.to_csv(FOLDER / f"candidates_{key}.csv", index=False)
        print(frame.round(5).to_string(index=False))


if __name__ == "__main__":
    main()
