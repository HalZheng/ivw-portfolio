"""DXY (美元指数) overlay research: data access, signals and weight overlays.

All overlays act on monthly target-weight frames (index = signal date, columns =
the four assets + CASH) produced by the existing guard-4 rule. The DXY close
used for a decision on date d is the last DXY close *strictly before* d, so the
signal is available before the China (or US) close on d. No look-ahead.

Run from the repository root with ``PYTHONPATH=src`` (see run_*.py).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
for _p in ("src", "research/comparisons", "research/validation", "examples"):
    if str(ROOT / _p) not in sys.path:
        sys.path.insert(0, str(ROOT / _p))

from ivw.strategy import cap_row  # noqa: E402

OUT = ROOT / "out" / "research"


def load_dxy() -> pd.Series:
    """Daily ICE US Dollar Index close (Yahoo DX-Y.NYB), indexed by UTC date."""
    path = OUT / "_y_DXY.json"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} missing; fetch Yahoo chart DX-Y.NYB JSON into out/research/_y_DXY.json"
        )
    data = json.loads(path.read_text(encoding="utf8"))["chart"]["result"][0]
    # Yahoo timestamps for DX-Y.NYB are 05:00 UTC (00:00 ET) of the session date.
    ts = pd.to_datetime(data["timestamp"], unit="s", utc=True).tz_localize(None).normalize()
    close = pd.Series(data["indicators"]["quote"][0]["close"], index=ts, dtype=float)
    close = close.dropna()
    close = close[~close.index.duplicated(keep="last")].sort_index()
    close.name = "DXY"
    return close


DXY = load_dxy()


def _asof_strictly_before(dates) -> pd.Series:
    """Last DXY close with date < each date (known before that date's close)."""
    idx = pd.DatetimeIndex(dates)
    pos = DXY.index.searchsorted(idx, side="left") - 1
    pos = np.clip(pos, 0, len(DXY) - 1)
    return pd.Series(DXY.to_numpy()[pos], index=idx)


def dxy_momentum(dates, window: int) -> pd.Series:
    """Volatility-normalised DXY return over ``window`` DXY sessions, sampled at dates."""
    ret = DXY.pct_change()
    mom = (DXY / DXY.shift(window) - 1.0) / (ret.rolling(window).std() * np.sqrt(window))
    idx = pd.DatetimeIndex(dates)
    pos = DXY.index.searchsorted(idx, side="left") - 1
    pos = np.clip(pos, 0, len(DXY) - 1)
    out = pd.Series(mom.to_numpy()[pos], index=idx)
    # Momentum undefined before enough DXY history -> no tilt.
    return out.where(pos >= window)


def dxy_vol_z(dates, window: int = 20, ref: int = 250) -> pd.Series:
    """Standardised realised DXY volatility (window sessions vs prior ref sessions)."""
    ret = DXY.pct_change()
    vol = ret.rolling(window).std()
    z = (vol - vol.rolling(ref).mean()) / vol.rolling(ref).std()
    idx = pd.DatetimeIndex(dates)
    pos = DXY.index.searchsorted(idx, side="left") - 1
    pos = np.clip(pos, 0, len(DXY) - 1)
    return pd.Series(z.to_numpy()[pos], index=idx).where(pos >= ref + window)


def asset_corr_beta(ctx: dict, signal_dates, window: int):
    """Rolling correlation and beta of daily asset total returns to DXY.

    DXY is aligned on the asset calendar using the last close strictly before
    each asset date, so the series is known before that day's close.
    """
    total = ctx["total"]
    idx = total.index
    dx = _asof_strictly_before(idx)
    dx_ret = dx.pct_change()
    ret = total.pct_change()
    corr = pd.DataFrame(
        {s: ret[s].rolling(window).corr(dx_ret) for s in ctx["symbols"]}
    ).reindex(signal_dates)
    beta = pd.DataFrame(
        {
            s: ret[s].rolling(window).cov(dx_ret) / dx_ret.rolling(window).var()
            for s in ctx["symbols"]
        }
    ).reindex(signal_dates)
    return corr, beta


# ---------------------------------------------------------------------------
# China panels (existing research samples)
# ---------------------------------------------------------------------------

def make_china_ctx(symbols, early: bool = False) -> dict:
    from compare_defense import market_sample

    cfg, close, op, actions, total, ret, vol, days, fp = market_sample(list(symbols), early)
    return dict(early=early, symbols=tuple(symbols), cfg=cfg, close=close, op=op, actions=actions,
                total=total, ret=ret, vol=vol, days=list(days), fp=fp)


def china_targets(ctx: dict, preset: str) -> pd.DataFrame:
    from _lab import targets_for

    return targets_for(ctx, preset)


def evaluate_china(ctx: dict, targets: pd.DataFrame, preset: str) -> dict:
    from _gc_robust import full_metrics
    from _lab import config_for, run

    cfg = config_for(ctx, preset)
    res = run(ctx, targets, preset=preset)
    return full_metrics(res, cfg)


# ---------------------------------------------------------------------------
# Overlays
# ---------------------------------------------------------------------------

def _risky_cols(ctx) -> tuple[list[str], str]:
    cols = list(ctx["symbols"])
    return cols, cols[0]


def _tilt_one(row: pd.Series, mult: pd.Series, *, cols, risky, bond, scope, cap) -> pd.Series:
    if scope == "risky":
        budget = row[risky].sum()
        if budget <= 0:
            return row
        raw = row[risky] * mult[risky]
        if raw.sum() <= 0:
            return row
        norm = cap_row(raw / raw.sum(), cap / budget) * budget
        out = row.copy()
        out[risky] = norm
        return out
    # scope == "all": bond has no tilt (corr ~ 0), renormalise to the original invested budget
    m = mult.copy()
    m[bond] = 1.0
    raw = row[cols] * m[cols]
    budget = raw.sum()
    invested = row[cols].sum()
    if budget <= 0:
        return row
    out = row.copy()
    out[cols] = cap_row(raw / budget, cap / invested) * invested
    return out


def tilt_targets(ctx, targets: pd.DataFrame, *, corr_window=120, mom_window=60, lam=0.2,
                 kind="corr", scope="risky", cap=0.45) -> pd.DataFrame:
    """Multiplier exp(lam * signal_i * z_DXY) on risky weights.

    signal_i = rolling correlation (kind='corr') or beta (kind='beta') of the
    asset with DXY; z_DXY = normalised DXY momentum. When DXY is strong
    (z > 0), assets negatively correlated with DXY are trimmed, assets
    positively correlated are added. Missing signal -> no change.
    """
    cols, bond = _risky_cols(ctx)
    risky = [c for c in cols if c != bond]
    corr, beta = asset_corr_beta(ctx, targets.index, corr_window)
    z = dxy_momentum(targets.index, mom_window)
    signal = corr if kind == "corr" else beta
    score = signal.mul(z, axis=0)
    mult = np.exp(lam * score)
    out = targets.copy()
    for d in targets.index:
        mm = mult.loc[d]
        if mm.isna().any() or not np.isfinite(z.loc[d]):
            continue
        out.loc[d, cols] = _tilt_one(targets.loc[d].astype(float), mm, cols=cols, risky=risky,
                                     bond=bond, scope=scope, cap=cap)
    return out


def corr_penalty_targets(ctx, targets: pd.DataFrame, *, corr_window=60, gamma=0.25,
                         scope="risky", cap=0.45) -> pd.DataFrame:
    """Static correlation-penalty overlay using DXY as a risk factor.

    multiplier_i = exp(-gamma * corr_i(DXY)).  With gamma > 0 assets whose
    returns are more positively correlated with DXY get more weight; with the
    empirically negative correlations of gold/QDII, a positive gamma *favours*
    negative-DXY assets (gold), a negative gamma trims them.  The sign is
    exposed as ``gamma`` so both readings can be tested; no DXY direction bet.
    """
    cols, bond = _risky_cols(ctx)
    risky = [c for c in cols if c != bond]
    corr, _ = asset_corr_beta(ctx, targets.index, corr_window)
    mult = np.exp(-gamma * corr)
    out = targets.copy()
    for d in targets.index:
        mm = mult.loc[d]
        if mm.isna().any():
            continue
        row = targets.loc[d].astype(float)
        if scope == "risky":
            budget = row[risky].sum()
            if budget <= 0:
                continue
            raw = row[risky] * mm[risky]
            b = raw.sum()
            if b <= 0:
                continue
            out.loc[d, risky] = cap_row(raw / b, cap / budget) * budget
        else:
            m = mm.copy()
            m[bond] = 1.0
            raw = row[cols] * m[cols]
            b = raw.sum()
            inv = row[cols].sum()
            if b <= 0:
                continue
            out.loc[d, cols] = cap_row(raw / b, cap / inv) * inv
    return out


def derisk_targets(ctx, targets: pd.DataFrame, *, mom_window=60, k=0.3, only=None,
                   cap=0.45, threshold=0.0) -> pd.DataFrame:
    """Scale selected assets by exp(-k * max(0, z_DXY - threshold)); freed budget to bond."""
    cols, bond = _risky_cols(ctx)
    risky = [c for c in cols if c != bond]
    affected = [c for c in (only or risky) if c in risky]
    z = dxy_momentum(targets.index, mom_window)
    out = targets.copy()
    for d in targets.index:
        zv = z.loc[d]
        if not np.isfinite(zv):
            continue
        row = targets.loc[d].astype(float)
        scale = np.exp(-k * max(0.0, zv - threshold))
        freed = 0.0
        for c in affected:
            old = row[c]
            row[c] = old * scale
            freed += old - row[c]
        room = max(0.0, cap - row[bond])
        add = min(freed, room)
        row[bond] += add
        rest = freed - add
        if rest > 1e-12:
            others = [c for c in risky if c not in affected]
            if others and row[others].sum() > 0:
                row[others] += row[others] / row[others].sum() * rest
            else:
                row["CASH"] += rest
        out.loc[d, out.columns] = row
    return out


def defense_targets(ctx, targets: pd.DataFrame, dates, *, bond_level=0.45,
                    cash=0.10) -> pd.DataFrame:
    """On ``dates`` replace the allocation with the guard-style bond defense.

    bond = min(bond_level, 1 - cash); risky budget = 1 - cash - bond, keeping the
    base month's risky proportions; cash unchanged.
    """
    cols, bond = _risky_cols(ctx)
    risky = [c for c in cols if c != bond]
    out = targets.copy()
    for d in dates:
        if d not in out.index:
            continue
        row = targets.loc[d].astype(float)
        budget = max(0.0, 1.0 - cash - min(bond_level, 1.0 - cash))
        base = row[risky]
        total = base.sum()
        new = row.copy()
        new[bond] = min(bond_level, 1.0 - cash)
        new[risky] = base / total * budget if total > 0 else budget / len(risky)
        new["CASH"] = cash
        out.loc[d, out.columns] = new
    return out


def dxy_shock_dates(ctx, targets: pd.DataFrame, *, mom_window=20, z_thresh=1.5,
                    vol_window=None, vol_z_thresh=None) -> list:
    """Signal dates where DXY momentum (or vol) exceeds threshold."""
    z = dxy_momentum(targets.index, mom_window)
    hit = z > z_thresh
    if vol_window is not None and vol_z_thresh is not None:
        vz = dxy_vol_z(targets.index, window=vol_window)
        hit = hit | (vz > vol_z_thresh)
    return list(targets.index[hit.fillna(False)])


def summarize_row(m: dict) -> dict:
    keep = ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")
    return {k: float(m[k]) for k in keep}


def check_targets(tg: pd.DataFrame, tol: float = 1e-6) -> None:
    """Fail loudly if an overlay breaks budget, bounds or finiteness."""
    sums = tg.sum(axis=1)
    if (sums - 1.0).abs().max() > tol:
        raise ValueError(f"target sum deviates: {(sums - 1).abs().max():.2e}")
    assets = [c for c in tg.columns if c != "CASH"]
    if tg.isna().any().any() or (tg < -1e-9).any().any() or (tg[assets] > 0.45 + 1e-6).any().any():
        raise ValueError("target out of bounds")
