"""Asset-swap study: dividend alternatives to 515100 and fifth-asset alternatives to 159985.

Run from the repository root after installing the project:

    python research/comparisons/compare_asset_swaps.py

The script reads cached Tencent raw/qfq bars in ``out/research/<symbol>.csv`` and
fetches any missing symbol once. It writes:

- ``swap_dividend.csv``: replacing 515100 with dividend / SOE-dividend / free-cash-flow ETFs
- ``swap_fifth.csv``: adding a fifth asset to the four-asset portfolio
- ``swap_reference.csv``: known swaps (Nasdaq -> S&P 500, local bond -> treasury)
- ``swap_corr.csv``: daily total-return correlations on the common window
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from compare_universes import BASE, FOLDER, records  # noqa: E402
from validate_research import window  # noqa: E402

from ivw.backtest import (  # noqa: E402
    _target_weights,
    load_backtest_config,
    run_backtest,
    with_preset,
)
from ivw.data import build_total_return  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402
from ivw.market import fetch_tencent, fetch_tencent_qfq  # noqa: E402

DATA_START, DATA_END = "2020-07-03", "2026-11-30"
BT_START, BT_END = "2021-01-04", "2026-11-30"

# code -> (short name, group)
DIVIDEND = {
    "515100": ("红利低波100ETF景顺", "基准"),
    "512890": ("红利低波ETF华泰柏瑞", "A股红利"),
    "515080": ("中证红利ETF招商", "A股红利"),
    "515180": ("红利ETF易方达", "A股红利"),
    "563020": ("红利低波ETF易方达", "A股红利"),
    "510880": ("红利ETF华泰柏瑞", "A股红利"),
    "513690": ("港股红利ETF博时", "港股红利"),
    "513530": ("港股通红利ETF华泰柏瑞", "港股红利"),
    "159691": ("港股红利ETF工银", "港股红利"),
    "513630": ("港股低波红利ETF摩根", "港股红利"),
    "159545": ("港股通红利低波ETF易方达", "港股红利"),
    "159569": ("港股红利低波ETF景顺", "港股红利"),
    "561580": ("央企红利ETF华泰柏瑞", "央企红利"),
    "159332": ("央企红利ETF富国", "央企红利"),
    "513910": ("港股通央企红利ETF华夏", "央企红利"),
    "520660": ("港股通央企红利ETF南方", "央企红利"),
    "159333": ("港股央企红利ETF万家", "央企红利"),
    "159201": ("自由现金流ETF华夏", "自由现金流"),
    "159222": ("自由现金流ETF易方达", "自由现金流"),
    "159232": ("自由现金流ETF南方", "自由现金流"),
    "159235": ("中证现金流ETF大成", "自由现金流"),
    "159236": ("自由现金流ETF工银", "自由现金流"),
}

FIFTH = {
    "159985": ("豆粕ETF华夏", "农产品"),
    "159981": ("能源化工ETF建信", "商品"),
    "159980": ("有色ETF大成", "商品"),
    "161226": ("国投白银LOF", "贵金属"),
    "160723": ("嘉实原油LOF", "原油"),
    "161129": ("原油LOF易方达", "原油"),
    "511090": ("30年国债ETF鹏扬", "超长债"),
    "511130": ("30年国债ETF博时", "超长债"),
    "511520": ("政金债ETF富国", "利率债"),
    "511360": ("短融ETF海富通", "短债"),
    "511380": ("可转债ETF博时", "转债"),
    "511010": ("国债ETF国泰", "国债"),
    "511260": ("十年国债ETF国泰", "国债"),
    "513500": ("标普500ETF博时", "海外股"),
    "513520": ("日经ETF华夏", "海外股"),
    "513030": ("德国ETF华安", "海外股"),
    "513080": ("法国ETF华安", "海外股"),
    "159920": ("恒生ETF华夏", "海外股"),
    "513180": ("恒生科技ETF华夏", "海外股"),
    "513690": ("港股红利ETF博时", "港股红利"),
    "513530": ("港股通红利ETF华泰柏瑞", "港股红利"),
}

# Known validated events for the original four assets and 513500.
RECORD_SYMBOLS = {"511270", "515100", "518880", "513100", "513500"}
# 512890 split 1:2, first new-basis quote 2021-10-25; no cash distributions after it.
MANUAL_SPLITS = {"512890": ("2021-10-25", 2.0)}
ALLOWED_GAPS = {
    "511270": {"2020-08-14", "2021-10-13"},
    "513100": {"2022-01-13"},
    "513500": {"2022-03-29"},
    "512890": {"2021-10-22"},
    "513030": {"2025-01-23"},
    "513080": {"2025-01-23"},
    "161226": {"2026-01-22", "2026-01-30"},
}

BARS: dict[str, pd.DataFrame] = {}
EVENTS: dict[str, list[dict]] = {}
_PANELS: dict[tuple[str, ...], tuple] = {}


def load_bars(symbol: str) -> pd.DataFrame:
    if symbol in BARS:
        return BARS[symbol]
    path = FOLDER / f"{symbol}.csv"
    if not path.exists():
        raw = fetch_tencent(symbol, DATA_START, DATA_END)
        adjusted = fetch_tencent_qfq(symbol, DATA_START, DATA_END)
        raw.merge(adjusted, on="date", suffixes=("", "_q")).to_csv(path, index=False)
    frame = pd.read_csv(path, index_col="date", parse_dates=["date"]).sort_index()
    frame = frame.loc[DATA_START:DATA_END]
    BARS[symbol] = frame
    return frame


def events_for(symbol: str, bars: pd.DataFrame) -> list[dict]:
    if symbol in EVENTS:
        return EVENTS[symbol]
    if symbol in RECORD_SYMBOLS:
        events = records(symbol, bars)
    elif symbol in MANUAL_SPLITS:
        date, ratio = MANUAL_SPLITS[symbol]
        events = [dict(symbol=symbol, type="split", ex_date=pd.Timestamp(date),
                       ratio=ratio, cash_per_share=None)]
    else:
        diff = (bars.close_q - bars.close).astype(float)
        step = diff.diff().fillna(0.0)
        paid = step[step > 0.0015]
        residual = step.copy()
        residual[paid.index] = 0.0
        if residual.abs().max() > 0.0011:
            raise ValueError(f"{symbol}: unexplained qfq adjustment {residual.abs().max():.4f}")
        events = [dict(symbol=symbol, type="cash_dividend", ex_date=day,
                       cash_per_share=round(float(value), 6), ratio=None)
                  for day, value in paid.items()]
    EVENTS[symbol] = events
    return events


def universe_panel(symbols: tuple[str, ...]):
    if symbols in _PANELS:
        return _PANELS[symbols]
    frames = {symbol: load_bars(symbol) for symbol in symbols}
    calendar = load_bars("518880").index
    first = max(frame.index[0] for frame in frames.values())
    calendar = calendar[calendar >= first]
    close = pd.DataFrame({s: frames[s].close.reindex(calendar) for s in symbols})
    opening = pd.DataFrame({s: frames[s].open.reindex(calendar) for s in symbols})
    for symbol in symbols:
        missing = close.index[close[symbol].isna()]
        bad = [str(day.date()) for day in missing if str(day.date()) not in ALLOWED_GAPS.get(symbol, set())]
        if bad:
            raise ValueError(f"{symbol}: unexpected missing quotes {bad[:8]}")
    close = close.ffill(limit=1)
    if close.isna().any().any():
        raise ValueError(f"gaps remain in {symbols}")
    rows = [event for symbol in symbols for event in events_for(symbol, frames[symbol])]
    actions = pd.DataFrame(rows, columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"])
    if not actions.empty:
        actions["ex_date"] = pd.to_datetime(actions["ex_date"])
    digest = hashlib.sha256(close.round(6).to_csv().encode() + actions.to_csv().encode()).hexdigest()[:16]
    _PANELS[symbols] = (close, opening, actions, digest)
    return _PANELS[symbols]


def make_config(preset, universe, bond=None, start=None, end=BT_END,
                initial_cash=1_000_000, slippage_bps=0):
    base = load_backtest_config("config/backtest.yaml", apply_preset=False)
    cfg = with_preset(base, Path("."), preset, execute="next_open")
    strategy = cfg.strategy
    if bond is not None:
        strategy = replace(strategy, bond=bond)
    return replace(cfg, universe=tuple(universe), strategy=strategy,
                   start=pd.Timestamp(start or BT_START), end=pd.Timestamp(end),
                   end_latest=False, initial_cash=initial_cash, slippage_bps=slippage_bps)


def first_signal(cfg, close, actions):
    index = close.index
    days = index[:-1][index[:-1].month != index[1:].month]
    for day in days:
        if day < cfg.start - pd.Timedelta(days=20):
            continue
        try:
            _target_weights(cfg, close, actions, day)
            return day
        except InvVolError as exc:
            if exc.code in {"INSUFFICIENT_HISTORY", "VOL_TOO_LOW"}:
                continue
            raise
    return None


def run(preset, universe, bond=None, start=None, end=BT_END, initial_cash=1_000_000,
        slippage_bps=0):
    close, opening, actions, digest = universe_panel(tuple(universe))
    cfg = make_config(preset, universe, bond=bond, start=start, end=end,
                      initial_cash=initial_cash, slippage_bps=slippage_bps)
    if start is None:
        day = first_signal(cfg, close, actions)
        if day is None:
            return None, None, (close, actions), "NO_SIGNAL"
        after = close.index[close.index > day]
        if len(after) == 0 or after[0] > cfg.end:
            return None, None, (close, actions), "NO_EXECUTION"
        cfg = replace(cfg, start=after[0])
    try:
        result = run_backtest(cfg, close, opening, actions, digest)
    except InvVolError as exc:
        return cfg, None, (close, actions), exc.code
    return cfg, result, (close, actions), "OK"


def stats(result, cfg, watch=()):
    metrics = result.metrics
    card2, card3 = metrics["scorecard_v4"], metrics["scorecard_v4"]
    values = card2["values"]
    daily = result.equity / result.equity.shift(fill_value=cfg.initial_cash) - 1
    row = dict(
        start=cfg.start.date(), end=cfg.end.date(), days=len(result.equity),
        v2=card2["total"], v3=card3["total"],
        cagr=100 * metrics["cagr"], mdd=100 * metrics["max_drawdown"],
        sharpe=metrics["sharpe"], turnover=100 * metrics["annual_turnover"],
        underwater=int(values["longest_underwater"]),
        worst_year=100 * values["worst_year"] if values["worst_year"] is not None else np.nan,
        worst3=100 * values["worst_three_year_cagr"] if values["worst_three_year_cagr"] is not None else np.nan,
        es1=100 * daily.nsmallest(int(np.ceil(len(daily) / 100))).mean(),
    )
    for symbol in watch:
        row[f"avg_{symbol}"] = 100 * result.weights[symbol].mean()
        row[f"max_{symbol}"] = 100 * result.weights[symbol].max()
    return row


def rolling_wins(result, base_result, cfg):
    if len(result.equity) < 756:
        return np.nan, 0
    stops = result.equity.index[755:][::-63]
    mine = [window(result, cfg, day) for day in stops]
    theirs = [window(base_result, cfg, day) for day in stops]
    return int(sum(a > b for a, b in zip(mine, theirs))), len(stops)


def total_returns(close, actions, symbols):
    sliced = close[list(symbols)]
    total = build_total_return(sliced, actions[actions.symbol.isin(symbols)])
    return total.pct_change().dropna()


def evaluate(preset, universe, code, name, group, *, bond=None, compare_meal=False):
    cfg, result, (close, actions), status = run(preset, universe, bond=bond)
    if result is None:
        return dict(preset=preset, code=code, name=name, group=group, status=status), None
    row = dict(preset=preset, code=code, name=name, group=group, status=status,
               **stats(result, cfg, watch=(code,)))
    base_cfg, base_result, _, base_status = run(preset, BASE, bond=bond, start=cfg.start)
    port = None
    if base_result is not None:
        base = stats(base_result, base_cfg)
        for key in ("v2", "v3", "cagr", "mdd", "sharpe", "turnover", "es1"):
            row[f"base_{key}"] = base[key]
        if row["v2"] is not None and base["v2"] is not None:
            row["dv2"] = row["v2"] - base["v2"]
        if row["v3"] is not None and base["v3"] is not None:
            row["dv3"] = row["v3"] - base["v3"]
        if result.equity.index.equals(base_result.equity.index):
            wins, total = rolling_wins(result, base_result, cfg)
            row["wins"], row["rolling"] = wins, total
        port = base_result.equity.pct_change()
    else:
        row["base_status"] = base_status
    if compare_meal and code != "159985":
        m_cfg, meal_result, _, _ = run(preset, (*BASE, "159985"), start=cfg.start)
        if meal_result is not None:
            meal = stats(meal_result, m_cfg, watch=("159985",))
            row["meal_v2"], row["meal_cagr"], row["meal_mdd"] = meal["v2"], meal["cagr"], meal["mdd"]
            if row["v2"] is not None and meal["v2"] is not None:
                row["dmeal_v2"] = row["v2"] - meal["v2"]
    if row["v2"] is not None:
        _, stress, _, _ = run(preset, universe, bond=bond, start=cfg.start,
                              initial_cash=100_000, slippage_bps=10)
        if stress is not None:
            row["stress_v2"] = stress.metrics["scorecard_v4"]["total"]
    rets = total_returns(close, actions, universe)
    base_close, _, base_actions, _ = universe_panel(BASE)
    base_rets = total_returns(base_close, base_actions, BASE).reindex(rets.index)
    for symbol, key in (("511270", "corr_bond"), ("515100", "corr_div"),
                        ("518880", "corr_gold"), ("513100", "corr_nasdaq")):
        row[key] = rets[code].corr(base_rets[symbol])
    if port is not None:
        aligned = port.reindex(rets.index).dropna()
        if len(aligned) > 20:
            row["corr_port"] = rets[code].reindex(aligned.index).corr(aligned)
    row["corr_equal4"] = rets[code].corr(base_rets.mean(axis=1))
    row["corr_mean"] = float(np.mean([row["corr_bond"], row["corr_div"],
                                      row["corr_gold"], row["corr_nasdaq"]]))
    return row, result


def dividend_study():
    rows = []
    for code, (name, group) in DIVIDEND.items():
        universe = ("511270", code, "518880", "513100")
        for preset in ("classic-4", "guard-4", "guard-nasdaq-4"):
            row, result = evaluate(preset, universe, code, name, group)
            rows.append(row)
            if result is None:
                print(f"{preset:15s} {code} {name:14s} FAILED {row['status']}")
                continue
            print(f"{preset:15s} {code} {name:14s} start {row['start']} days {row['days']:4d} "
                  f"v2 {row['v2']} dv2 {row.get('dv2', float('nan')):6.2f} "
                  f"cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f} to {row['turnover']:5.0f}")
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "swap_dividend.csv", index=False)
    return table


def reference_study():
    cases = {
        "基准": (BASE, None),
        "纳指→标普500 513500": (("511270", "515100", "518880", "513500"), None),
        "地方债→国债 511010": (("511010", "515100", "518880", "513100"), "511010"),
        "地方债→十年国债 511260": (("511260", "515100", "518880", "513100"), "511260"),
    }
    rows = []
    for name, (universe, bond) in cases.items():
        for preset in ("classic-4", "guard-4"):
            cfg, result, _, status = run(preset, universe, bond=bond)
            if result is None:
                rows.append(dict(preset=preset, name=name, status=status))
                print(f"{preset:15s} {name:24s} FAILED {status}")
                continue
            row = dict(preset=preset, name=name, status=status, **stats(result, cfg))
            if row["v2"] is not None:
                _, stress, _, _ = run(preset, universe, bond=bond, start=cfg.start,
                                      initial_cash=100_000, slippage_bps=10)
                if stress is not None:
                    row["stress_v2"] = stress.metrics["scorecard_v4"]["total"]
            rows.append(row)
            print(f"{preset:15s} {name:24s} start {row['start']} days {row['days']:4d} "
                  f"v2 {row['v2']} v3 {row['v3']} cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f}")
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "swap_reference.csv", index=False)
    return table


def fifth_study():
    rows = []
    for code, (name, group) in FIFTH.items():
        universe = (*BASE, code)
        for preset in ("classic-4", "defensive-5"):
            row, result = evaluate(preset, universe, code, name, group, compare_meal=True)
            rows.append(row)
            if result is None:
                print(f"{preset:12s} {code} {name:14s} FAILED {row['status']}")
                continue
            print(f"{preset:12s} {code} {name:14s} start {row['start']} days {row['days']:4d} "
                  f"v2 {row['v2']} dv2 {row.get('dv2', float('nan')):6.2f} "
                  f"dmeal {row.get('dmeal_v2', float('nan')):6.2f} "
                  f"cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f} corr {row['corr_mean']:+.2f}")
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "swap_fifth.csv", index=False)
    return table


def correlation_table():
    symbols = list(dict.fromkeys([*BASE, *DIVIDEND, *FIFTH]))
    for symbol in symbols:
        load_bars(symbol)
        events_for(symbol, BARS[symbol])
    calendar = load_bars("518880").index
    rows = []
    for symbol in symbols:
        if symbol in BASE:
            continue
        frame = load_bars(symbol)
        first = frame.index[0]
        needed = [*BASE, symbol]
        close = pd.DataFrame({s: load_bars(s).close.reindex(calendar) for s in needed})
        close = close.ffill(limit=1).loc[first:]
        if close.isna().any().any():
            bad = {s: int(close[s].isna().sum()) for s in needed if close[s].isna().any()}
            raise ValueError(f"{symbol}: gaps after {first.date()}: {bad}")
        actions = pd.DataFrame([e for s in needed for e in events_for(s, BARS[s])],
                               columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"])
        rets = total_returns(close, actions, tuple(needed))
        row = dict(code=symbol)
        if symbol in DIVIDEND:
            row["name"], row["group"] = DIVIDEND[symbol]
        else:
            row["name"], row["group"] = FIFTH[symbol]
        row["first"] = str(first.date())
        row["days"] = len(rets)
        for s in ("511270", "515100", "518880", "513100"):
            row[f"corr_{s}"] = rets[symbol].corr(rets[s])
        row["corr_equal4"] = rets[symbol].corr(rets[list(BASE)].mean(axis=1))
        rows.append(row)
    table = pd.DataFrame(rows)
    table.to_csv(FOLDER / "swap_corr.csv", index=False)
    return table


def annual_returns():
    rows = []
    for kind, table in (("dividend", DIVIDEND), ("fifth", FIFTH)):
        for code, (name, group) in table.items():
            universe = tuple(dict.fromkeys((*BASE, code)))
            close, _, actions, _ = universe_panel(universe)
            rets = total_returns(close, actions, universe)[code]
            annual = (1 + rets).groupby(rets.index.year).prod() - 1
            row = dict(kind=kind, code=code, name=name, group=group,
                       first=str(rets.index[0].date()), days=len(rets),
                       vol=100 * rets.std() * np.sqrt(252))
            for year, value in annual.items():
                row[str(year)] = 100 * value
            rows.append(row)
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "swap_annual.csv", index=False)
    return frame


def fifth_subperiods():
    long = ["159985", "159981", "159980", "161226", "160723", "161129",
            "511380", "513500", "513520", "513030", "159920", "513180"]
    rows = []
    for start in ("2023-02-01", "2024-07-01"):
        candidates = long if start == "2023-02-01" else [*long, "511090", "511130", "511520"]
        base_cfg, base_res, _, _ = run("defensive-5", BASE, start=start)
        base = stats(base_res, base_cfg) if base_res is not None else None
        for code in candidates:
            name, group = FIFTH[code]
            cfg, res, _, _ = run("defensive-5", (*BASE, code), start=start)
            if res is None:
                continue
            row = dict(window_start=start, code=code, name=name, group=group,
                       **stats(res, cfg, watch=(code,)))
            if base is not None:
                row["base_v2"] = base["v2"]
                row["base_cagr"] = base["cagr"]
                row["base_mdd"] = base["mdd"]
                if row["v2"] is not None and base["v2"] is not None:
                    row["dv2"] = row["v2"] - base["v2"]
            rows.append(row)
            print(f"{start} {code} {name:14s} v2 {row['v2']} dv2 {row.get('dv2', float('nan')):6.2f} "
                  f"cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f}")
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "swap_fifth_subperiod.csv", index=False)
    return frame


def guard_fifth():
    long = ["159985", "159981", "159980", "161226", "160723", "161129",
            "511380", "513500", "513520", "513030", "159920", "513180"]
    base_cfg, base_res, _, _ = run("guard-4", BASE)
    base = stats(base_res, base_cfg)
    rows = []
    for code in long:
        name, group = FIFTH[code]
        cfg, res, _, status = run("guard-4", (*BASE, code))
        if res is None:
            print(f"guard-4 {code} FAILED {status}")
            continue
        row = dict(code=code, name=name, group=group, **stats(res, cfg, watch=(code,)))
        row["base_v2"], row["base_v3"] = base["v2"], base["v3"]
        if row["v2"] is not None:
            row["dv2"] = row["v2"] - base["v2"]
        if row["v3"] is not None:
            row["dv3"] = row["v3"] - base["v3"]
        if res.equity.index.equals(base_res.equity.index):
            wins, total = rolling_wins(res, base_res, cfg)
            row["wins"], row["rolling"] = wins, total
        rows.append(row)
        print(f"guard-4 {code} {name:14s} v2 {row['v2']} dv2 {row.get('dv2', float('nan')):6.2f} "
              f"v3 {row['v3']} cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f}")
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "swap_guard_fifth.csv", index=False)
    return frame


def rolling_corr():
    codes = ["159985", "160723", "161129", "161226", "159980", "159981",
             "511090", "511130", "511520", "511260", "511380", "513500", "513520", "513030", "159920"]
    rows = []
    for code in codes:
        universe = tuple(dict.fromkeys((*BASE, code)))
        close, _, actions, _ = universe_panel(universe)
        rets = total_returns(close, actions, universe)
        row = dict(code=code, name=FIFTH[code][0])
        for symbol in BASE:
            rolling = rets[code].rolling(252).corr(rets[symbol]).dropna()
            row[f"rc_min_{symbol}"] = rolling.min()
            row[f"rc_max_{symbol}"] = rolling.max()
        rows.append(row)
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "swap_rolling_corr.csv", index=False)
    return frame


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode in ("all", "corr"):
        print("== correlation ==")
        print(correlation_table().round(3).to_string(index=False))
    if mode in ("all", "ref"):
        print("== reference ==")
        print(reference_study().round(2).to_string(index=False))
    if mode in ("all", "div"):
        print("== dividend ==")
        print(dividend_study().round(2).to_string(index=False))
    if mode in ("all", "fifth"):
        print("== fifth ==")
        print(fifth_study().round(2).to_string(index=False))
    if mode in ("all", "annual"):
        print("== annual ==")
        print(annual_returns().round(1).to_string(index=False))
    if mode in ("all", "sub"):
        print("== sub ==")
        print(fifth_subperiods().round(2).to_string(index=False))
    if mode in ("all", "guard"):
        print("== guard fifth ==")
        print(guard_fifth().round(2).to_string(index=False))
    if mode in ("all", "rc"):
        print("== rolling corr ==")
        print(rolling_corr().round(3).to_string(index=False))
