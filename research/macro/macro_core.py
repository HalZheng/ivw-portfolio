"""Real-yield and equity-bond-spread overlays for the guard-4 strategy (first pass).

Data (all cached under out/research/):
- US 10Y real yield: US Treasury daily real yield curve -> _ust_real_yield.csv
- China / US nominal yields: Eastmoney RPTA_WEB_TREASURYYIELD -> _em_treasury_yield.csv
- CSI dividend yield proxy: CSI 000922 (price) vs H00922 (total return) -> _csi_*.csv
- SPY dividend yield proxy: Yahoo SPY adjclose vs close -> _y_SPY.json

Signals are evaluated at monthly target dates using only information available at
that date: yields are taken from the last observation *strictly before* the
signal date; dividend yields use the signal-date close.
"""
from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for _p in ("src", "research/comparisons", "research/validation", "examples", "research/dollar"):
    if str(ROOT / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / _p))

import dxy_core as D  # noqa: E402
from ivw.strategy import cap_row  # noqa: E402

OUT = ROOT / "out" / "research"

# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------


@lru_cache(maxsize=None)
def load_real_yield() -> pd.Series:
    df = pd.read_csv(OUT / "_ust_real_yield.csv", parse_dates=["Date"]).set_index("Date")
    s = pd.to_numeric(df["10 YR"], errors="coerce").dropna().sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s.rename("us_real10")


@lru_cache(maxsize=None)
def load_treasury() -> pd.DataFrame:
    df = pd.read_csv(OUT / "_em_treasury_yield.csv", parse_dates=["date"]).set_index("date")
    df = df.rename(columns={
        "EMM00588704": "cn2", "EMM00166462": "cn5", "EMM00166466": "cn10",
        "EMM00166469": "cn30", "EMM01276014": "cn_10_2",
        "EMG00001306": "us2", "EMG00001308": "us5", "EMG00001310": "us10",
        "EMG00001312": "us30", "EMG01339436": "us_10_2",
    })
    cols = ["cn2", "cn5", "cn10", "cn30", "cn_10_2", "us2", "us5", "us10", "us30", "us_10_2"]
    out = df[[c for c in cols if c in df.columns]].apply(pd.to_numeric, errors="coerce")
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def _csi_close(code: str) -> pd.Series:
    df = pd.read_csv(OUT / f"_csi_{code}.csv", parse_dates=["tradeDate"]).set_index("tradeDate")
    s = pd.to_numeric(df["close"], errors="coerce").dropna().sort_index()
    return s[~s.index.duplicated(keep="last")]


def _trailing_yield(price: pd.Series, total: pd.Series, window: int = 252,
                    min_periods: int = 200) -> pd.Series:
    """Trailing dividend yield (%) from total-return vs price-return daily series."""
    idx = price.index.intersection(total.index)
    rp = price.loc[idx].pct_change(fill_method=None)
    rt = total.loc[idx].pct_change(fill_method=None)
    div_ret = (1 + rt) / (1 + rp) - 1
    return (div_ret.rolling(window, min_periods=min_periods).sum() * 100).rename("div_yield")


@lru_cache(maxsize=None)
def load_cn_dividend_yield() -> pd.Series:
    """CSI Dividend Index (000922) trailing dividend yield proxy, daily, in %."""
    return _trailing_yield(_csi_close("000922"), _csi_close("H00922")).dropna()


def _load_yahoo_ohlc(symbol: str) -> pd.DataFrame:
    d = json.loads((OUT / f"_y_{symbol}.json").read_text(encoding="utf8"))["chart"]["result"][0]
    ts = pd.to_datetime(d["timestamp"], unit="s", utc=True)
    ts = ts.tz_convert("America/New_York").tz_localize(None).normalize()
    q = d["indicators"]["quote"][0]
    adj = d["indicators"]["adjclose"][0]["adjclose"]
    frame = pd.DataFrame({"close": q["close"], "adj": adj}, index=ts).dropna()
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    return frame


@lru_cache(maxsize=None)
def load_us_dividend_yield() -> pd.Series:
    """SPY trailing dividend yield proxy from Yahoo adjclose vs close, daily, in %."""
    spy = _load_yahoo_ohlc("SPY")
    div = (1 + spy["adj"].pct_change()) / (1 + spy["close"].pct_change()) - 1
    return (div.rolling(252, min_periods=200).sum() * 100).dropna().rename("spy_yield")


@lru_cache(maxsize=None)
def equity_bond_spread(market: str) -> pd.Series:
    """Dividend yield minus prior-day 10Y government yield (percentage points), daily."""
    tre = load_treasury()
    if market == "cn":
        dy = load_cn_dividend_yield()
        y = tre["cn10"].dropna().reindex(dy.index, method="ffill").shift(1)
        sp = (dy - y).dropna()
    elif market == "us":
        dy = load_us_dividend_yield()
        spy_idx = _load_yahoo_ohlc("SPY").index
        y = tre["us10"].dropna().reindex(spy_idx, method="ffill").shift(1)
        sp = (dy - y.reindex(dy.index)).dropna()
    else:
        raise ValueError(market)
    return sp.rename(f"erp_{market}")


# ---------------------------------------------------------------------------
# Signals
# ---------------------------------------------------------------------------

def _asof_leq(series: pd.Series, dates) -> pd.Series:
    idx = pd.DatetimeIndex(dates)
    raw = series.index.searchsorted(idx, side="right") - 1
    pos = np.clip(raw, 0, len(series) - 1)
    out = pd.Series(series.to_numpy()[pos], index=idx, dtype=float)
    out[raw < 0] = np.nan
    return out


def _asof_lt(series: pd.Series, dates) -> pd.Series:
    idx = pd.DatetimeIndex(dates)
    pos = series.index.searchsorted(idx, side="left") - 1
    out = pd.Series(np.nan, index=idx, dtype=float)
    ok = pos >= 0
    if ok.any():
        out.iloc[ok] = series.to_numpy()[pos[ok]]
    return out


def real_yield_signal(dates, m: int = 60) -> pd.Series:
    """z-score of the m-session change in US 10Y real yield, known before ``dates``."""
    ry = load_real_yield()
    chg = ry.diff()
    z = (ry - ry.shift(m)) / (chg.rolling(m).std() * np.sqrt(m))
    return _asof_lt(z.dropna(), dates)


def erp_signal(dates, market: str = "cn", window: int = 500) -> pd.Series:
    """Rolling z-score of dividend yield minus 10Y yield, known at ``dates`` close."""
    sp = equity_bond_spread(market)
    z = (sp - sp.rolling(window).mean()) / sp.rolling(window).std()
    return _asof_leq(z.dropna(), dates)


# ---------------------------------------------------------------------------
# Overlays
# ---------------------------------------------------------------------------

def _bond_and_growth(ctx):
    cols = list(ctx["symbols"])
    bond = cols[0]
    growth = [c for c in cols if c in ("513100", "QQQ")]
    gold = [c for c in cols if c in ("518880", "GLD", "GOLD")]
    return cols, bond, growth, gold


def ry_tilt_targets(ctx, targets: pd.DataFrame, *, m: int = 60, lam: float = 0.2,
                    mode: str = "gold_growth", sign: int = 1, cap: float = 0.45) -> pd.DataFrame:
    """Tilt on US 10Y real-yield momentum.

    sign=+1: real yields rising (z>0) -> underweight affected assets by exp(-lam*z).
    mode='gold_growth': affected = gold + growth equity, reallocate within non-bond risky.
    mode='risk_vs_bond': affected = all non-bond risky assets, shift between risky and bond.
    """
    cols, bond, growth, gold = _bond_and_growth(ctx)
    risky = [c for c in cols if c != bond]
    affected = sorted(set(growth + gold)) if mode == "gold_growth" else risky
    affected = [c for c in risky if c in affected]
    z = real_yield_signal(targets.index, m)
    out = targets.copy()
    for d in targets.index:
        zv = z.loc[d]
        if not np.isfinite(zv):
            continue
        row = targets.loc[d].astype(float)
        mult = pd.Series(1.0, index=cols)
        mult[affected] = np.exp(-sign * lam * float(zv))
        if mode == "gold_growth":
            budget = row[risky].sum()
            if budget <= 0:
                continue
            raw = row[risky] * mult[risky]
            b = raw.sum()
            if b <= 0:
                continue
            out.loc[d, risky] = cap_row(raw / b, cap / budget) * budget
        else:
            invested = row[cols].sum()
            raw = row[cols] * mult
            b = raw.sum()
            if b <= 0:
                continue
            out.loc[d, cols] = cap_row(raw / b, cap / invested) * invested
    return out


def erp_tilt_targets(ctx, targets: pd.DataFrame, *, market: str, window: int = 500,
                     lam: float = 0.2, sign: int = 1, cap: float = 0.45) -> pd.DataFrame:
    """Shift between dividend/equity asset and bond using the equity-bond spread z-score.

    sign=+1: high spread (equities cheap vs bonds) -> overweight dividend, underweight bond.
    The remaining risky assets (gold, growth equity) are untouched before renorm.
    """
    cols, bond, growth, gold = _bond_and_growth(ctx)
    div = [c for c in cols if c not in (bond,) and c not in growth and c not in gold]
    if len(div) != 1:
        raise ValueError(f"cannot identify dividend asset: {cols}")
    div = div[0]
    s = erp_signal(targets.index, market, window)
    out = targets.copy()
    for d in targets.index:
        sv = s.loc[d]
        if not np.isfinite(sv):
            continue
        row = targets.loc[d].astype(float)
        mult = pd.Series(1.0, index=cols)
        mult[div] = np.exp(sign * lam * float(sv))
        mult[bond] = np.exp(-sign * lam * float(sv))
        invested = row[cols].sum()
        raw = row[cols] * mult
        b = raw.sum()
        if b <= 0:
            continue
        out.loc[d, cols] = cap_row(raw / b, cap / invested) * invested
    return out


# ---------------------------------------------------------------------------
# Second-pass additions: CPI/China real yield, level signal, percentiles
# ---------------------------------------------------------------------------

@lru_cache(maxsize=None)
def load_cpi() -> pd.Series:
    """China CPI YoY (%), indexed by effective release date (month-end + 9 days)."""
    df = pd.read_csv(OUT / "_em_cpi.csv", parse_dates=["date"]).set_index("date")
    y = pd.to_numeric(df["NATIONAL_SAME"], errors="coerce").dropna().sort_index()
    y = y[~y.index.duplicated(keep="last")]
    eff = (y.index + pd.offsets.MonthEnd(0)) + pd.Timedelta(days=9)
    return pd.Series(y.to_numpy(), index=pd.DatetimeIndex(eff), name="cn_cpi_yoy").sort_index()


@lru_cache(maxsize=None)
def load_cn_real_yield() -> pd.Series:
    """China 10Y government yield (prior day) minus latest available CPI YoY (pp)."""
    tre = load_treasury()
    y = tre["cn10"].dropna().sort_index()
    cpi = load_cpi()
    cpi_daily = cpi.reindex(y.index, method="ffill")
    real = (y.shift(1) - cpi_daily).dropna()
    return real[~real.index.duplicated(keep="last")].rename("cn_real10")


def _z_change(series: pd.Series, m: int) -> pd.Series:
    chg = series.diff()
    return ((series - series.shift(m)) / (chg.rolling(m).std() * np.sqrt(m))).dropna()


def _z_level(series: pd.Series, window: int) -> pd.Series:
    return ((series - series.rolling(window).mean()) / series.rolling(window).std()).dropna()


def real_yield_level_signal(dates, window: int = 750) -> pd.Series:
    """z-score of the US 10Y real-yield level vs its rolling window, known before dates."""
    return _asof_lt(_z_level(load_real_yield(), window), dates)


def cn_real_yield_signal(dates, m: int = 120, kind: str = "change") -> pd.Series:
    """China real yield (10Y - CPI YoY) momentum or level z, known before dates."""
    s = load_cn_real_yield()
    z = _z_change(s, m) if kind == "change" else _z_level(s, m)
    return _asof_lt(z, dates)


def ry_defense_targets(ctx, targets: pd.DataFrame, *, m: int = 60, z_thr: float = 1.0,
                       mode: str = "defense", k: float = 0.5, cap: float = 0.45,
                       cash: float = 0.10) -> pd.DataFrame:
    """Use a US real-yield shock (z_m > z_thr) as a risk-budget trigger.

    mode='defense': full guard-style bond defense on trigger.
    mode='derisk': scale all risky weights by exp(-k*(z - z_thr)), freed to bond/cash.
    """
    cols, bond, growth, gold = _bond_and_growth(ctx)
    risky = [c for c in cols if c != bond]
    z = real_yield_signal(targets.index, m)
    out = targets.copy()
    for d in targets.index:
        zv = z.loc[d]
        if not np.isfinite(zv) or zv <= z_thr:
            continue
        row = targets.loc[d].astype(float)
        if mode == "defense":
            w_bond = min(cap, 1.0 - cash)
            budget = max(0.0, 1.0 - cash - w_bond)
            base = row[risky]
            tot = base.sum()
            new = row.copy()
            new[bond] = w_bond
            new[risky] = base / tot * budget if tot > 0 else budget / len(risky)
            new["CASH"] = cash
            out.loc[d, out.columns] = new
        else:
            scale = np.exp(-k * (float(zv) - z_thr))
            freed = row[risky].sum() * (1 - scale)
            row[risky] = row[risky] * scale
            room = max(0.0, cap - row[bond])
            add = min(freed, room)
            row[bond] += add
            row["CASH"] += freed - add
            out.loc[d, out.columns] = row
    return out


def ry_level_targets(ctx, targets: pd.DataFrame, *, window: int = 750, lam: float = 0.2,
                     mode: str = "gold_growth", sign: int = 1, cap: float = 0.45) -> pd.DataFrame:
    """Tilt on the z-score of the US real-yield *level* (not momentum)."""
    cols, bond, growth, gold = _bond_and_growth(ctx)
    risky = [c for c in cols if c != bond]
    affected = sorted(set(growth + gold)) if mode == "gold_growth" else risky
    affected = [c for c in risky if c in affected]
    z = real_yield_level_signal(targets.index, window)
    out = targets.copy()
    for d in targets.index:
        zv = z.loc[d]
        if not np.isfinite(zv):
            continue
        row = targets.loc[d].astype(float)
        mult = pd.Series(1.0, index=cols)
        mult[affected] = np.exp(-sign * lam * float(zv))
        if mode == "gold_growth":
            budget = row[risky].sum()
            if budget <= 0:
                continue
            raw = row[risky] * mult[risky]
            b = raw.sum()
            if b <= 0:
                continue
            out.loc[d, risky] = cap_row(raw / b, cap / budget) * budget
        else:
            invested = row[cols].sum()
            raw = row[cols] * mult
            b = raw.sum()
            if b <= 0:
                continue
            out.loc[d, cols] = cap_row(raw / b, cap / invested) * invested
    return out


@lru_cache(maxsize=None)
def _erp_percentile(market: str, window: int, min_periods: int) -> pd.Series:
    sp = equity_bond_spread(market)
    return sp.rolling(window, min_periods=min_periods).apply(
        lambda a: float((a[:-1] < a[-1]).mean()), raw=True).dropna()


def erp_percentile_signal(dates, market: str, window: int = 750,
                          min_periods: int | None = None) -> pd.Series:
    """Rolling percentile rank of the equity-bond spread, known at dates close."""
    mp = int(min_periods) if min_periods else int(window)
    return _asof_leq(_erp_percentile(market, int(window), mp), dates)


@lru_cache(maxsize=None)
def _cn_ep_percentile(window: int, min_periods: int) -> pd.Series:
    df = pd.read_csv(OUT / "_csi_000922_full.csv", parse_dates=["tradeDate"]).set_index("tradeDate")
    pe = pd.to_numeric(df["peg"], errors="coerce").dropna()
    pe = pe[~pe.index.duplicated(keep="last")].sort_index()
    ep = 100.0 / pe
    tre = load_treasury()
    y = tre["cn10"].reindex(ep.index, method="ffill").shift(1)
    sp = (ep - y).dropna()
    return sp.rolling(window, min_periods=min_periods).apply(
        lambda a: float((a[:-1] < a[-1]).mean()), raw=True).dropna()


def cn_ep_percentile_signal(dates, window: int = 1000, min_periods: int | None = None) -> pd.Series:
    """Rolling percentile rank of CSI Dividend earnings-yield minus 10Y yield (from 2011-06)."""
    mp = int(min_periods) if min_periods else int(window)
    return _asof_leq(_cn_ep_percentile(int(window), mp), dates)


def _erp_targets_from_signal(ctx, targets, q: pd.Series, *, lam: float, sign: int,
                             cap: float = 0.45) -> pd.DataFrame:
    cols, bond, growth, gold = _bond_and_growth(ctx)
    div = [c for c in cols if c not in (bond,) and c not in growth and c not in gold]
    if len(div) != 1:
        raise ValueError("cannot identify dividend asset")
    div = div[0]
    out = targets.copy()
    for d in targets.index:
        sv = q.loc[d]
        if not np.isfinite(sv):
            continue
        row = targets.loc[d].astype(float)
        mult = pd.Series(1.0, index=cols)
        mult[div] = np.exp(sign * lam * float(sv))
        mult[bond] = np.exp(-sign * lam * float(sv))
        invested = row[cols].sum()
        raw = row[cols] * mult
        b = raw.sum()
        if b <= 0:
            continue
        out.loc[d, cols] = cap_row(raw / b, cap / invested) * invested
    return out


def _process_q(q: pd.Series, smooth: int = 1, band: float = 0.0) -> pd.Series:
    if smooth and smooth > 1:
        q = q.rolling(int(smooth)).mean()
    if band and band > 0:
        q = np.sign(q) * np.maximum(q.abs() - band, 0.0) / (1.0 - band)
    return q


def erp_percentile_targets(ctx, targets: pd.DataFrame, *, market: str, window: int = 750,
                           lam: float = 0.2, sign: int = 1, cap: float = 0.45,
                           min_periods: int | None = None, smooth: int = 1,
                           band: float = 0.0) -> pd.DataFrame:
    """Rank-based (instead of z-score) dividend-vs-bond tilt; q = 2*rank - 1 in [-1,1]."""
    q = erp_percentile_signal(targets.index, market, window, min_periods) * 2 - 1
    q = _process_q(q, smooth, band)
    return _erp_targets_from_signal(ctx, targets, q, lam=lam, sign=sign, cap=cap)


def erp_percentile_trend_targets(ctx, targets: pd.DataFrame, *, market: str, window: int = 1000,
                                  lam: float = 0.2, sign: int = 1, min_periods: int | None = None,
                                  smooth: int = 1, band: float = 0.0, trend_ma: int = 200,
                                  trend_mode: str = "long", cap: float = 0.45) -> pd.DataFrame:
    """Percentile ERP tilt gated by the dividend asset's own trend (price vs MA).

    trend_mode='long': suppress only the overweight-dividend leg when price is below MA;
    'both': suppress any ERP tilt when price is below MA.
    """
    cols, bond, growth, gold = _bond_and_growth(ctx)
    div = [c for c in cols if c not in (bond,) and c not in growth and c not in gold]
    if len(div) != 1:
        raise ValueError("cannot identify dividend asset")
    div = div[0]
    q = erp_percentile_signal(targets.index, market, window, min_periods) * 2 - 1
    q = _process_q(q, smooth, band)
    px = ctx["total"][div]
    ma = px.rolling(int(trend_ma)).mean()
    above = (px > ma).reindex(targets.index)
    q_eff = q.copy()
    if trend_mode == "long":
        q_eff = q_eff.mask((~above.fillna(False)) & (q_eff > 0), 0.0)
    elif trend_mode == "both":
        q_eff = q_eff.mask(~above.fillna(False), 0.0)
    else:
        raise ValueError(trend_mode)
    return _erp_targets_from_signal(ctx, targets, q_eff, lam=lam, sign=sign, cap=cap)


def cn_ep_percentile_targets(ctx, targets: pd.DataFrame, *, window: int = 1000,
                             lam: float = 0.2, sign: int = 1, cap: float = 0.45,
                             min_periods: int | None = None, smooth: int = 1,
                             band: float = 0.0) -> pd.DataFrame:
    """Same tilt using earnings yield (E/P from CSI PE) minus 10Y yield percentile."""
    q = cn_ep_percentile_signal(targets.index, window, min_periods) * 2 - 1
    q = _process_q(q, smooth, band)
    return _erp_targets_from_signal(ctx, targets, q, lam=lam, sign=sign, cap=cap)


def erp_extreme_targets(ctx, targets: pd.DataFrame, *, market: str, window: int = 750,
                        hi: float = 0.85, lo: float = 0.15, delta: float = 0.05,
                        cap: float = 0.45) -> pd.DataFrame:
    """Only act at extreme spread percentiles: shift delta between bond and dividend."""
    cols, bond, growth, gold = _bond_and_growth(ctx)
    div = [c for c in cols if c not in (bond,) and c not in growth and c not in gold]
    if len(div) != 1:
        raise ValueError("cannot identify dividend asset")
    div = div[0]
    rank = erp_percentile_signal(targets.index, market, window)
    out = targets.copy()
    for d in targets.index:
        rk = rank.loc[d]
        if not np.isfinite(rk):
            continue
        row = targets.loc[d].astype(float)
        if rk >= hi:
            amt = min(delta, cap - row[div], row[bond])
            if amt > 0:
                row[div] += amt
                row[bond] -= amt
        elif rk <= lo:
            amt = min(delta, cap - row[bond], row[div])
            if amt > 0:
                row[bond] += amt
                row[div] -= amt
        else:
            continue
        out.loc[d, cols] = row[cols]
    return out


def cn_ry_targets(ctx, targets: pd.DataFrame, *, m: int = 120, kind: str = "change",
                  lam: float = 0.2, mode: str = "risk_vs_bond", sign: int = 1,
                  cap: float = 0.45) -> pd.DataFrame:
    """Tilt on China real yield (10Y CGB - CPI YoY) change/level z.

    sign=+1: real yield rising (tightening) -> underweight risk equity / dividend leg.
    mode='risk_vs_bond': all non-bond risky assets scaled, bond unchanged.
    mode='div_vs_bond': dividend multiplied by exp(-sign*lam*z), bond by exp(+sign*lam*z).
    """
    cols, bond, growth, gold = _bond_and_growth(ctx)
    risky = [c for c in cols if c != bond]
    div = [c for c in cols if c not in (bond,) and c not in growth and c not in gold]
    if len(div) != 1:
        raise ValueError("cannot identify dividend asset")
    div = div[0]
    z = cn_real_yield_signal(targets.index, m, kind)
    out = targets.copy()
    for d in targets.index:
        zv = z.loc[d]
        if not np.isfinite(zv):
            continue
        row = targets.loc[d].astype(float)
        invested = row[cols].sum()
        mult = pd.Series(1.0, index=cols)
        if mode == "risk_vs_bond":
            mult[risky] = np.exp(-sign * lam * float(zv))
        else:
            mult[div] = np.exp(-sign * lam * float(zv))
            mult[bond] = np.exp(+sign * lam * float(zv))
        raw = row[cols] * mult
        b = raw.sum()
        if b <= 0:
            continue
        out.loc[d, cols] = cap_row(raw / b, cap / invested) * invested
    return out


def check_targets(tg: pd.DataFrame, tol: float = 1e-6) -> None:
    sums = tg.sum(axis=1)
    if (sums - 1.0).abs().max() > tol:
        raise ValueError(f"target sum deviates: {(sums - 1).abs().max():.2e}")
    assets = [c for c in tg.columns if c != "CASH"]
    if tg.isna().any().any() or (tg < -1e-9).any().any() or (tg[assets] > 0.45 + 1e-6).any().any():
        raise ValueError("target out of bounds")


def summarize_row(m: dict) -> dict:
    keep = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")
    return {k: float(m[k]) for k in keep}
