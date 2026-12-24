"""Reproduce docs/SCORING.md from the repository root. Exploratory Tencent data only."""

import hashlib
from dataclasses import replace
from pathlib import Path

import pandas as pd

from ivw.backtest import load_backtest_config, run_backtest
from ivw.data import build_total_return
from ivw.market import fetch_tencent, fetch_tencent_qfq
from ivw.strategy import weights_from_vol


def load_prices(folder, symbols, *, early=False):
    data = {}
    digest = hashlib.sha256()
    for symbol in symbols:
        path = folder / f"{'early' if early else ''}{symbol}.csv"
        if not path.exists():
            args = (symbol, "2014-01-01", "2020-12-31") if early else (symbol, "2020-07-03", "2026-11-30")
            raw = fetch_tencent(*args)
            adjusted = fetch_tencent_qfq(*args)
            raw.merge(adjusted, on="date", suffixes=("", "_q")).to_csv(path, index=False)
        digest.update(path.read_bytes())
        data[symbol] = pd.read_csv(path, index_col="date", parse_dates=["date"])
    return data, digest.hexdigest()[:16]


def sample(folder, symbols):
    data, fingerprint = load_prices(folder, symbols)
    op = pd.DataFrame({s: d.open for s, d in data.items()})
    close = pd.DataFrame({s: d.close for s, d in data.items()})
    gaps = {(str(day.date()), s) for day, s in close.isna().stack().loc[lambda x: x].index}
    if gaps != {("2020-08-14", "511270"), ("2021-10-13", "511270"), ("2022-01-13", "513100")}:
        raise ValueError("Historical coverage changed; review missing days before comparing")
    close = close.ffill(limit=1)
    # This particular sample uses additive adjustments except for a 5:1 split.
    events = [dict(symbol="513100", ex_date=pd.Timestamp("2022-01-14"), type="split", ratio=5)]
    for s in ("511270", "515100", "518880"):
        changes = (data[s].close_q - data[s].close).diff().round(3).dropna()
        if (changes < 0).any() or (changes > 0).sum() != {"511270": 22, "515100": 2, "518880": 0}[s]:
            raise ValueError(f"Recheck {s} adjustments before comparing")
        for day, amount in changes[changes > 0].items():
            events.append(dict(symbol=s, ex_date=day, type="cash_dividend", cash_per_share=amount))
    return close, op, pd.DataFrame(events), fingerprint


def main():
    folder = Path("out/research")
    folder.mkdir(parents=True, exist_ok=True)
    config = load_backtest_config("config/backtest.yaml", apply_preset=False)
    close, op, actions, fingerprint = sample(folder, config.universe)
    total = build_total_return(close, actions)
    returns = total.pct_change()
    print("Exploratory: inferred distributions, 3 carried closes. Data:", fingerprint)
    rows = []
    for capital, slip in [(1_000_000, 0), (100_000, 10)]:
        cfg = replace(config, start=pd.Timestamp("2021-01-04"), end=pd.Timestamp("2026-11-30"),
                      end_latest=False, initial_cash=capital, slippage_bps=slip)
        for mode in ("base", "cap40", "equal", "sqrt", "trend", "momentum"):
            def targets(day, mode=mode):
                v = returns.loc[:day].tail(60).std()
                prices = total.loc[:day].tail(121)
                if mode == "sqrt":
                    v = v ** .5
                elif mode == "trend":
                    v[prices.iloc[-1] < prices.tail(120).mean()] *= 2
                elif mode == "momentum":
                    v /= 1 + .15 * ((prices.iloc[-1] / prices.iloc[0]).rank() - 2.5)
                elif mode == "equal":
                    v[:] = 1
                return weights_from_vol(v, .4 if mode == "cap40" else .5, .1)

            result = run_backtest(cfg, close, op, actions, fingerprint, research_targets=targets)
            card = result.metrics["scorecard"]
            rows.append(dict(capital=capital, mode=mode, score=card["total"], **card["values"],
                             data_hash=fingerprint, cash_yield=cfg.cash_yield, slip=slip))
    table = pd.DataFrame(rows).sort_values(["capital", "score"], ascending=False)
    print(table.round(5).to_string(index=False))
    table.to_csv(folder / "scores.csv", index=False)


if __name__ == "__main__":
    main()
