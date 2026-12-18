"""Cross-check distributions and compare fixed ETF baskets. Run from repo root."""

import re
import urllib.request
from dataclasses import replace
from pathlib import Path

import pandas as pd
from compare_scores import load_prices

from ivw.backtest import load_backtest_config, run_backtest
from ivw.data import build_total_return
from ivw.errors import InvVolError
from ivw.scoring import RUBRIC
from ivw.strategy import weights_from_vol

FOLDER = Path("out/research")
BASE = ("511270", "515100", "518880", "513100")
CURRENT = {"original": BASE}
for i, alternatives in enumerate([["511010", "511260"], ["510880", "510300", "510500"],
                                  ["518800"], ["513500", "159920"]]):
    CURRENT["drop_" + BASE[i]] = BASE[:i] + BASE[i+1:]
    for code in alternatives:
        CURRENT["use_" + code] = BASE[:i] + (code,) + BASE[i+1:]
for code in ("513500", "159920", "510300"):
    CURRENT["add_" + code] = BASE + (code,)
CURRENT["split_us"] = BASE + ("513500",)
PROXIES = {f"{a}_{b}": ("511010", a, "518880", b)
           for a in ("510880", "510300") for b in ("513100", "513500")}
CURRENT.update(PROXIES)
for code in ("510880", "510300"):
    PROXIES["no_bond_" + code] = (code, "518880", "513100")
    PROXIES["split_us_" + code] = ("511010", code, "518880", "513100", "513500")
SPLITS = {"513100": ("2022-01-13", 5), "513500": ("2022-03-29", 2),
          "510500": ("2022-08-26", 1.1454), "518800": ("2026-04-14", .9423)}


def records(symbol, bars):
    """Independent Eastmoney records, with checks specific to these historical panels."""
    path = FOLDER / f"{symbol}.txt"
    if not path.exists():
        url = f"https://fundf10.eastmoney.com/fhsp_{symbol}.html"
        with urllib.request.urlopen(url, timeout=25) as response:
            html = response.read().decode("utf8")
        path.write_text(re.sub(r"\s+", " ", re.sub("<[^>]+>", " ", html)), encoding="utf8")
    text = path.read_text(encoding="utf8")
    if symbol not in text or "拆分详情" not in text or "除息日" not in text:
        raise ValueError(f"Check fund record format for {symbol}")
    start, end = bars.index[[0, -1]]
    events = []
    adjusted = bars.close_q.copy()
    splits = [(d, float(r)) for d, r in re.findall(r"(\d{4}-\d\d-\d\d) 份额[折分][算拆] 1:([\d.]+)", text)
              if start <= pd.Timestamp(d) <= end]
    if splits != ([SPLITS[symbol]] if symbol in SPLITS and end.year == 2026 else []):
        raise ValueError(f"Recheck split for {symbol}: {splits}")
    if symbol in SPLITS:
        date, ratio = SPLITS[symbol]
        # Even the earlier panel is adjusted for subsequent splits by the vendor.
        adjusted.loc[:date] *= ratio
    for date, ratio in splits:
        # The first raw quote on the new basis is AFTER the conversion date.
        effective = bars.index[bars.index > date][0]
        events.append(dict(symbol=symbol, type="split", ex_date=effective, ratio=ratio))
    changes = (adjusted - bars.close).diff()
    for date, amount in re.findall(r"(\d{4}-\d\d-\d\d) 每10份派现金([\d.]+)元", text):
        day = pd.Timestamp(date)
        if start <= day <= end:
            value = round(float(amount) / 10, 6)
            events.append(dict(symbol=symbol, type="cash_dividend", ex_date=day, cash_per_share=value))
            changes.loc[day] -= value
    # Check dividend dates against the price offset; pre-split quotes have rounding noise.
    if symbol in SPLITS:
        date, ratio = SPLITS[symbol]
        if changes.loc[:date].abs().max() > .0011 * max(1, ratio):
            raise ValueError(f"Unexplained pre-split adjustment in {symbol}")
        changes = changes.loc[changes.index > date].iloc[1:]
    if changes.abs().max() > .00101:
        raise ValueError(f"Unexplained adjustment in {symbol} on {changes.abs().idxmax()}")
    return events


def compare(early):
    baskets = PROXIES if early else CURRENT
    symbols = sorted(set().union(*baskets.values()))
    prices, fingerprint = load_prices(FOLDER, symbols, early=early)
    events = [event for s, bars in prices.items() for event in records(s, bars)]
    actions = pd.DataFrame(events, columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"])
    tag = "early" if early else "current"
    actions.to_csv(FOLDER / f"checked_{tag}.csv", index=False)
    op = pd.DataFrame({s: d.open for s, d in prices.items()})
    close = pd.DataFrame({s: d.close for s, d in prices.items()}).loc["2014-01-15":]
    missing = {(str(day.date()), s) for (day, s), gap in close.isna().stack().items() if gap}
    allowed = {("2020-08-14", "511270"), ("2021-10-13", "511270"),
               ("2022-01-13", "513100"), ("2022-03-29", "513500")}
    if missing != (set() if early else allowed):
        raise ValueError(f"Inspect coverage: {missing}")
    close = close.ffill(limit=1)
    total = build_total_return(close, actions)
    ret = total.pct_change()
    if ret.abs().max().max() > .16:
        raise ValueError("Check extreme daily returns")
    vol = ret.rolling(60).std()
    start, end = ("2015-01-05", "2020-12-31") if early else ("2021-01-04", "2026-11-30")
    ret.loc[start:end].corr().to_csv(FOLDER / f"correlation_{tag}.csv")
    config = load_backtest_config("config/backtest.yaml", apply_preset=False)
    rows = []
    for name, basket in baskets.items():
        cols = list(basket)
        selected = actions[actions.symbol.isin(cols)]
        for scenario, capital, slip, cap in [("normal", 1e6, 0, .5), ("stress", 1e5, 10, .5),
                                             ("cap40", 1e6, 0, .4), ("cap40_stress", 1e5, 10, .4)]:
            cfg = replace(config, universe=basket, start=pd.Timestamp(start), end=pd.Timestamp(end),
                          end_latest=False, initial_cash=capital, slippage_bps=slip,
                          strategy=replace(config.strategy, max_weight=cap))

            low_vol = []

            def targets(day, cols=cols, cap=cap, low_vol=low_vol, name=name):
                v = vol.loc[day, cols]
                if v.isna().any() or (v <= 0).any():
                    raise ValueError(f"Invalid risk window: {day}, {v}")
                if (v * 252**.5 < .005).any():
                    low_vol.append(str(day.date()))
                if name.startswith("split_us"):
                    weights = weights_from_vol(v.drop("513500"), cap, .1)
                    weights["513100"] /= 2
                    weights["513500"] = weights["513100"]
                    return weights
                return weights_from_vol(v, cap, .1)

            try:
                result = run_backtest(cfg, close, op.loc[close.index], selected, fingerprint,
                                      research_targets=targets)
            except InvVolError as exc:
                if exc.code != "CASH_FLOOR_BREACH":
                    raise
                print(name, scenario, exc)
                rows.append(dict(name=name, scenario=scenario, status=exc.code))
                continue
            card = result.metrics["scorecard"]
            pts = card["points"]
            # Shift 10 points between return and the depth/duration of drawdowns.
            delta = sum(w * pts[k] / RUBRIC[k][0] for k, w in
                        [("cagr", 10), ("max_drawdown", -5), ("longest_underwater", -5)])
            extended = card["total"] - pts["cagr"] + 35 * min(1, max(0, card["values"]["cagr"] / .18))
            n = len(result.equity)
            first = result.equity.iloc[n//2 - 1]
            us = result.weights.columns.intersection(["513100", "513500"])
            rows.append(dict(name=name, scenario=scenario, score=card["total"],
                             status="VOL_TOO_LOW " + ",".join(low_vol) if low_vol else "OK",
                             extended=round(extended, 2),
                             defensive=round(card["total"]-delta, 2), growth=round(card["total"]+delta, 2),
                             first=(first/capital)**(252/(n//2))-1,
                             second=(result.equity.iloc[-1]/first)**(252/(n-n//2))-1,
                             mean_us=result.weights[us].sum(axis=1).mean(),
                             **card["values"], basket=" ".join(basket), fingerprint=fingerprint))
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / f"baskets_{tag}.csv", index=False)
    print(tag, fingerprint, len(actions))
    valid = table[table.status == "OK"]
    print(valid.pivot(index="name", columns="scenario", values="score").sort_values("normal", ascending=False))
    print("Excluded:", table.loc[table.status != "OK", "name"].unique())


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    compare(True)
    compare(False)
