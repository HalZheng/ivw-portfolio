"""Generate a deterministic demo panel for the skeleton.

Writes:
  panel.csv       close prices (wide)
  panel_open.csv  open prices (wide, synthetic gap around the previous close)
  actions.csv     empty corporate-action template
"""

from pathlib import Path

import exchange_calendars as xcals
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
SYMBOLS = ["511270", "512890", "518880", "513100", "515450"]
BASE = {"511270": 110.0, "512890": 1.60, "518880": 11.0, "513100": 3.80, "515450": 1.50}
ANNUAL_VOL = {"511270": 0.02, "512890": 0.15, "518880": 0.12, "513100": 0.22, "515450": 0.15}
GAP_VOL = 0.0015


def main() -> None:
    calendar = xcals.get_calendar("XSHG")
    sessions = calendar.sessions_in_range("2026-01-01", "2026-11-30")[-160:]
    close = pd.DataFrame(index=sessions)
    open_ = pd.DataFrame(index=sessions)
    for offset, symbol in enumerate(SYMBOLS):
        rng = np.random.default_rng(20261202 + offset)
        daily = ANNUAL_VOL[symbol] / np.sqrt(252.0)
        returns = rng.normal(0.0, daily, len(sessions))
        prices = BASE[symbol] * np.cumprod(1.0 + returns)
        close[symbol] = np.round(prices, 3)
        # Open = previous close plus a small deterministic gap; first session opens at its close.
        gaps = rng.normal(0.0, GAP_VOL, len(sessions))
        opens = np.empty(len(sessions))
        opens[0] = prices[0]
        opens[1:] = prices[:-1] * (1.0 + gaps[1:])
        open_[symbol] = np.round(opens, 3)
    close.index.name = "date"
    open_.index.name = "date"
    close.to_csv(HERE / "panel.csv", float_format="%.3f")
    open_.to_csv(HERE / "panel_open.csv", float_format="%.3f")
    pd.DataFrame(
        columns=[
            "symbol",
            "ex_date",
            "record_date",
            "pay_date",
            "type",
            "cash_per_share",
            "ratio",
            "source",
        ]
    ).to_csv(HERE / "actions.csv", index=False)
    print(f"wrote {len(close)} sessions to {HERE / 'panel.csv'} and panel_open.csv")
    print(f"first={close.index[0].date()} last={close.index[-1].date()}")


if __name__ == "__main__":
    main()
