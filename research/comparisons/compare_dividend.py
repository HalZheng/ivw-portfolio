"""Dividend-category study: expanded ETF swaps, sleeves, satellites and rotation.

Run from the repository root after installing the project:

    python research/comparisons/compare_dividend.py

Reads cached Tencent raw/qfq bars in ``out/research/<symbol>.csv`` and fetches
missing symbols once. Writes:

- ``dividend_guard4.csv``: every dividend candidate vs the 515100 guard-4 base
- ``dividend_cross_preset.csv``: full-history candidates across guard presets
- ``dividend_annual.csv`` / ``dividend_corr.csv``: yearly returns and correlations
- ``dividend_sleeve.csv``: dividend-sleeve blends, HK satellites and rotations

Not included: 562060 (S&P A-share dividend opportunity, 2023-12 listing and a
1:2 split in 2025-08), 501059 (SOE-dividend enhanced LOF, missing quotes).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare_asset_swaps as m  # noqa: E402
from ivw.backtest import run_backtest  # noqa: E402
from ivw.data import build_total_return  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402

FOLDER = Path("out/research")
PRESET = "guard-4"

# code -> (short name, group)
CANDIDATES = {
    "515100": ("红利低波100ETF景顺", "A股低波红利"),
    "512890": ("红利低波ETF华泰柏瑞", "A股低波红利"),
    "515450": ("标普A股大盘红利低波50ETF南方", "A股低波红利"),
    "510880": ("上证红利ETF华泰柏瑞", "A股纯红利"),
    "515080": ("中证红利ETF招商", "A股纯红利"),
    "515180": ("中证红利ETF易方达", "A股纯红利"),
    "159905": ("深证红利ETF工银", "A股深市红利"),
    "563020": ("红利低波ETF易方达", "A股低波红利"),
    "563180": ("高股息ETF银华", "A股高股息策略"),
    "159758": ("红利质量ETF华夏", "红利质量"),
    "159209": ("红利质量ETF招商", "红利质量"),
    "515460": ("红利质量ETF南方", "红利质量"),
    "561580": ("央企红利ETF华泰柏瑞", "央企红利"),
    "159332": ("央企红利ETF富国", "央企红利"),
    "159336": ("诚通央企红利ETF融通", "央企红利"),
    "560700": ("央企股东回报ETF广发", "央企股东回报"),
    "560070": ("央企股东回报ETF汇添富", "央企股东回报"),
    "510720": ("上证国有企业红利ETF国泰", "国企红利"),
    "513690": ("港股红利ETF博时", "港股红利"),
    "513530": ("港股通红利ETF华泰柏瑞", "港股红利"),
    "159691": ("港股红利ETF工银", "港股红利"),
    "513630": ("港股低波红利ETF摩根", "港股低波红利"),
    "159545": ("港股通红利低波ETF易方达", "港股低波红利"),
    "159569": ("港股红利低波ETF景顺", "港股低波红利"),
    "513910": ("港股通央企红利ETF华夏", "港股央企红利"),
    "520660": ("港股通央企红利ETF南方", "港股央企红利"),
    "520990": ("国新港股通央企红利ETF景顺长城", "港股央企红利"),
    "159333": ("港股央企红利ETF万家", "港股央企红利"),
    "513920": ("恒生港股通中国央企红利ETF华安", "港股央企红利"),
    "159118": ("标普港股通低波红利ETF华夏", "港股低波红利"),
}

CROSS_CODES = (
    "515100", "512890", "515450", "510880", "515080", "515180", "159905",
    "159758", "513690", "513530", "560700", "560070", "561580", "513920",
)
CROSS_PRESETS = ("classic-4", "guard-4", "guard-nasdaq-4", "guard-cash-4")

ANNUAL_CODES = ("515100", "512890", "515450", "510880", "515080", "515180", "159905")
CORR_CODES = ANNUAL_CODES


def annual_from_equity(result, cfg):
    equity = result.equity
    returns = equity.pct_change()
    returns.iloc[0] = equity.iloc[0] / cfg.initial_cash - 1
    annual = (1 + returns).groupby(returns.index.year).prod() - 1
    return {int(year): round(100 * value, 2) for year, value in annual.items()}


def base_returns():
    close, _, actions, _ = m.universe_panel(m.BASE)
    return m.total_returns(close, actions, m.BASE)


def guard4_study():
    base_rets = base_returns()
    base_cache = {}
    rows = []
    for code, (name, group) in CANDIDATES.items():
        universe = ("511270", code, "518880", "513100")
        cfg, result, (close, actions), status = m.run(PRESET, universe)
        if result is None:
            print(f"{code} {name} FAILED {status}")
            rows.append(dict(code=code, name=name, group=group, status=status))
            continue
        row = dict(code=code, name=name, group=group, status=status,
                   **m.stats(result, cfg, watch=(code,)))
        start_key = str(cfg.start.date())
        if start_key not in base_cache:
            base_cache[start_key] = m.run(PRESET, m.BASE, start=cfg.start)[:2]
        bcfg, bres = base_cache[start_key]
        if bres is not None:
            base = m.stats(bres, bcfg)
            for key in ("v2", "v3", "cagr", "mdd", "sharpe", "turnover", "es1"):
                row[f"base_{key}"] = base[key]
            if row["v2"] is not None and base["v2"] is not None:
                row["dv2"] = row["v2"] - base["v2"]
            if row["v3"] is not None and base["v3"] is not None:
                row["dv3"] = row["v3"] - base["v3"]
            if result.equity.index.equals(bres.equity.index):
                row["wins"], row["rolling"] = m.rolling_wins(result, bres, cfg)
        if row["v2"] is not None:
            _, stress, _, _ = m.run(PRESET, universe, start=cfg.start,
                                    initial_cash=100_000, slippage_bps=10)
            if stress is not None:
                row["stress_v2"] = stress.metrics["scorecard_v4"]["total"]
        rets = m.total_returns(close, actions, universe)[code].reindex(base_rets.index).dropna()
        row["avg_weight"] = 100 * result.weights[code].mean()
        row["corr_bond"] = rets.corr(base_rets["511270"])
        row["corr_div"] = rets.corr(base_rets["515100"])
        row["corr_gold"] = rets.corr(base_rets["518880"])
        row["corr_nasdaq"] = rets.corr(base_rets["513100"])
        row["corr_equal4"] = rets.corr(base_rets[list(m.BASE)].mean(axis=1))
        rows.append(row)
        print(f"{code} {name:16s} {row['start']} d{row['days']:4d} "
              f"v2 {row['v2']} dv2 {row.get('dv2', float('nan')):6.2f} "
              f"v3 {row['v3']} dv3 {row.get('dv3', float('nan')):6.2f} "
              f"cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f} "
              f"to {row['turnover']:5.0f} stress {row.get('stress_v2')} "
              f"wins {row.get('wins')}/{row.get('rolling')}")
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "dividend_guard4.csv", index=False)
    return frame


def cross_preset_study():
    cache = {}
    rows = []
    for preset in CROSS_PRESETS:
        for code in CROSS_CODES:
            name, group = CANDIDATES[code]
            universe = ("511270", code, "518880", "513100")
            cfg, result, _, status = m.run(preset, universe)
            if result is None:
                print(f"{preset:15s} {code} FAILED {status}")
                continue
            row = dict(preset=preset, code=code, name=name, group=group,
                       **m.stats(result, cfg))
            start_key = (preset, str(cfg.start.date()))
            if start_key not in cache:
                cache[start_key] = m.run(preset, m.BASE, start=cfg.start)[:2]
            bcfg, bres = cache[start_key]
            if bres is not None:
                base = m.stats(bres, bcfg)
                row["base_v2"], row["base_v3"] = base["v2"], base["v3"]
                if row["v2"] is not None and base["v2"] is not None:
                    row["dv2"] = row["v2"] - base["v2"]
                if row["v3"] is not None and base["v3"] is not None:
                    row["dv3"] = row["v3"] - base["v3"]
                if result.equity.index.equals(bres.equity.index):
                    row["wins"], row["rolling"] = m.rolling_wins(result, bres, cfg)
            rows.append(row)
            print(f"{preset:15s} {code} v2 {row['v2']} dv2 {row.get('dv2', float('nan')):6.2f} "
                  f"v3 {row['v3']} dv3 {row.get('dv3', float('nan')):6.2f} "
                  f"cagr {row['cagr']:6.2f} mdd {row['mdd']:6.2f} to {row['turnover']:5.0f}")
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "dividend_cross_preset.csv", index=False)
    return frame


def annual_and_corr():
    rows = []
    for code in ANNUAL_CODES:
        name = CANDIDATES[code][0]
        universe = ("511270", code, "518880", "513100")
        cfg, result, (close, actions), _ = m.run(PRESET, universe)
        if result is None:
            continue
        row = dict(code=code, name=name, kind="portfolio")
        row.update(annual_from_equity(result, cfg))
        rows.append(row)
        rets = m.total_returns(close, actions, universe)[code]
        ann = (1 + rets).groupby(rets.index.year).prod() - 1
        asset = dict(code=code, name=name, kind="asset")
        asset.update({int(year): round(100 * value, 2) for year, value in ann.items()})
        rows.append(asset)
    annual = pd.DataFrame(rows)
    annual.to_csv(FOLDER / "dividend_annual.csv", index=False)
    print("\n== annual ==")
    print(annual.to_string(index=False))

    calendar = m.load_bars("518880").index
    close = pd.DataFrame({s: m.load_bars(s).close.reindex(calendar) for s in CORR_CODES})
    close = close.ffill(limit=1).loc["2021-01-04":]
    actions = pd.DataFrame(
        [e for s in CORR_CODES for e in m.events_for(s, m.load_bars(s))],
        columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"])
    rets = m.total_returns(close, actions, CORR_CODES)
    corr = rets.corr()
    corr.to_csv(FOLDER / "dividend_corr.csv")
    print("\n== corr ==")
    print(corr.round(3).to_string())


def sleeve_rets(close, actions, sleeve):
    total = build_total_return(close[list(sleeve)], actions[actions.symbol.isin(sleeve)])
    return total.pct_change(), total


def make_targets(preset, shadow_primary, sleeve, start, mode, param):
    universe = tuple(dict.fromkeys(("511270", *sleeve, "518880", "513100")))
    close, opening, actions, digest = m.universe_panel(universe)
    shadow = ("511270", shadow_primary, "518880", "513100")
    shadow_cfg = m.make_config(preset, shadow, start=start)
    rets, total = sleeve_rets(close, actions, sleeve)
    if mode == "fixed":
        fractions = dict(param)
    elif mode == "momentum":
        lookback, top = param
    elif mode in ("invvol", "minvol"):
        lookback = param
    else:
        raise ValueError(mode)

    def targets(day):
        w = dict(m._target_weights(shadow_cfg, close, actions, day))
        div_w = float(w.pop(shadow_primary))
        if mode == "fixed":
            parts = fractions
        elif mode == "invvol":
            hist = rets.loc[:day].tail(lookback)
            if len(hist) < lookback or hist[list(sleeve)].isna().any().any():
                raise InvVolError("INSUFFICIENT_HISTORY", "sleeve vol warmup")
            vol = hist[list(sleeve)].std()
            if (vol <= 0).any():
                raise InvVolError("VOL_TOO_LOW", "sleeve vol")
            inv = 1.0 / vol
            parts = (inv / inv.sum()).to_dict()
        elif mode == "minvol":
            hist = rets.loc[:day].tail(lookback)
            if len(hist) < lookback or hist[list(sleeve)].isna().any().any():
                raise InvVolError("INSUFFICIENT_HISTORY", "sleeve vol warmup")
            best = hist[list(sleeve)].std().idxmin()
            parts = {s: (1.0 if s == best else 0.0) for s in sleeve}
        else:
            hist = total.loc[:day, list(sleeve)]
            if len(hist) < lookback + 1 or hist.iloc[-(lookback + 1):].isna().any().any():
                raise InvVolError("INSUFFICIENT_HISTORY", "sleeve momentum warmup")
            score = hist.iloc[-1] / hist.iloc[-(lookback + 1)] - 1
            chosen = list(score.sort_values(ascending=False).index[:top])
            parts = {s: (1.0 / len(chosen) if s in chosen else 0.0) for s in sleeve}
        out = {s: 0.0 for s in universe}
        out.update(w)
        for symbol, fraction in parts.items():
            out[symbol] = div_w * float(fraction)
        return out

    return universe, close, opening, actions, digest, targets


def sleeve_study():
    cases = [
        ("512890+515450 50/50", "512890", ("512890", "515450"), "2021-01-04", "fixed",
         {"512890": .5, "515450": .5}),
        ("512890+515450 70/30", "512890", ("512890", "515450"), "2021-01-04", "fixed",
         {"512890": .7, "515450": .3}),
        ("512890+515450 invvol60", "512890", ("512890", "515450"), "2021-01-04", "invvol", 60),
        ("512890+515100 50/50", "512890", ("512890", "515100"), "2021-01-04", "fixed",
         {"512890": .5, "515100": .5}),
        ("515100+515450 50/50", "515100", ("515100", "515450"), "2021-01-04", "fixed",
         {"515100": .5, "515450": .5}),
        ("512890+515450+515100 equal", "512890", ("512890", "515450", "515100"), "2021-01-04",
         "fixed", {"512890": 1 / 3, "515450": 1 / 3, "515100": 1 / 3}),
        ("A3 mom120 top1", "512890", ("512890", "515450", "515100"), "2021-01-04", "momentum",
         (120, 1)),
        ("A3 mom60 top1", "512890", ("512890", "515450", "515100"), "2021-01-04", "momentum",
         (60, 1)),
        ("A3 minvol60", "512890", ("512890", "515450", "515100"), "2021-01-04", "minvol", 60),
        ("A3 invvol60", "512890", ("512890", "515450", "515100"), "2021-01-04", "invvol", 60),
        ("512890/515450 mom120 top1", "512890", ("512890", "515450"), "2021-01-04",
         "momentum", (120, 1)),
        ("512890+513690 80/20", "512890", ("512890", "513690"), "2021-12-01", "fixed",
         {"512890": .8, "513690": .2}),
        ("512890+513690 70/30", "512890", ("512890", "513690"), "2021-12-01", "fixed",
         {"512890": .7, "513690": .3}),
        ("515450+513690 80/20", "515450", ("515450", "513690"), "2021-12-01", "fixed",
         {"515450": .8, "513690": .2}),
        ("512890+513530 80/20", "512890", ("512890", "513530"), "2022-11-01", "fixed",
         {"512890": .8, "513530": .2}),
        ("512890+513530 70/30", "512890", ("512890", "513530"), "2022-11-01", "fixed",
         {"512890": .7, "513530": .3}),
        ("515450+513530 80/20", "515450", ("515450", "513530"), "2022-11-01", "fixed",
         {"515450": .8, "513530": .2}),
        ("A/HK mom120 512890/513690", "512890", ("512890", "513690"), "2021-12-01",
         "momentum", (120, 1)),
        ("512890+560700 80/20", "512890", ("512890", "560700"), "2024-01-02", "fixed",
         {"512890": .8, "560700": .2}),
        ("512890+560700 70/30", "512890", ("512890", "560700"), "2024-01-02", "fixed",
         {"512890": .7, "560700": .3}),
        ("512890+561580 80/20", "512890", ("512890", "561580"), "2023-12-01", "fixed",
         {"512890": .8, "561580": .2}),
        ("512890+513920 80/20", "512890", ("512890", "513920"), "2024-08-01", "fixed",
         {"512890": .8, "513920": .2}),
        ("515450+513920 80/20", "515450", ("515450", "513920"), "2024-08-01", "fixed",
         {"515450": .8, "513920": .2}),
        ("512890+159209 80/20", "512890", ("512890", "159209"), "2026-02-02", "fixed",
         {"512890": .8, "159209": .2}),
    ]
    cache = {}
    rows = []
    for label, primary, sleeve, start, mode, param in cases:
        universe, close, opening, actions, digest, targets = make_targets(
            PRESET, primary, sleeve, start, mode, param)
        cfg = m.make_config(PRESET, universe, start=start)
        try:
            result = run_backtest(cfg, close, opening, actions, digest, research_targets=targets)
        except InvVolError as exc:
            print(f"{label:38s} FAILED {exc.code}")
            continue
        row = dict(case=label, primary=primary, sleeve=" ".join(sleeve), mode=mode,
                   param=str(param), **m.stats(result, cfg, watch=tuple(sleeve)))
        for symbol in sleeve:
            row[f"avg_{symbol}"] = 100 * result.weights[symbol].mean()
        key = (start, primary)
        if key not in cache:
            cache[key] = m.run(PRESET, ("511270", primary, "518880", "513100"), start=start)[:2]
        bcfg, bres = cache[key]
        if bres is not None:
            base = m.stats(bres, bcfg)
            for field in ("v2", "v3", "cagr", "mdd", "sharpe", "turnover", "es1"):
                row[f"base_{field}"] = base[field]
            if row["v2"] is not None and base["v2"] is not None:
                row["dv2"] = row["v2"] - base["v2"]
            if row["v3"] is not None and base["v3"] is not None:
                row["dv3"] = row["v3"] - base["v3"]
            if result.equity.index.equals(bres.equity.index):
                row["wins"], row["rolling"] = m.rolling_wins(result, bres, cfg)
        if row["v2"] is not None:
            stress_cfg = m.make_config(PRESET, universe, start=start,
                                       initial_cash=100_000, slippage_bps=10)
            try:
                stress = run_backtest(stress_cfg, close, opening, actions, digest,
                                      research_targets=targets)
                row["stress_v2"] = stress.metrics["scorecard_v4"]["total"]
            except InvVolError as exc:
                print(f"{label:38s} stress FAILED {exc.code}")
        rows.append(row)
        print(f"{label:38s} {row['start']} d{row['days']:4d} v2 {row['v2']} "
              f"dv2 {row.get('dv2', float('nan')):6.2f} v3 {row['v3']} "
              f"dv3 {row.get('dv3', float('nan')):6.2f} cagr {row['cagr']:6.2f} "
              f"mdd {row['mdd']:6.2f} to {row['turnover']:5.0f} "
              f"stress {row.get('stress_v2')} wins {row.get('wins')}/{row.get('rolling')}")
    frame = pd.DataFrame(rows)
    frame.to_csv(FOLDER / "dividend_sleeve.csv", index=False)
    return frame


if __name__ == "__main__":
    FOLDER.mkdir(parents=True, exist_ok=True)
    print("== guard-4 expanded candidates ==")
    guard4_study()
    print("\n== cross preset ==")
    cross_preset_study()
    print("\n== annual / corr ==")
    annual_and_corr()
    print("\n== dividend sleeve ==")
    sleeve_study()
