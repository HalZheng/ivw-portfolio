"""Descriptive statistics: how the four assets relate to the US Dollar Index (DXY).

Outputs out/research/dollar_describe.json and prints the tables used in docs.
All DXY values used on a China trading date d are from the last DXY close
strictly before d (available before the A-share close); US series use the same
conservative one-session lag.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402

OUT = C.OUT


def load_yahoo(sym: str) -> pd.Series:
    d = json.loads((OUT / f"_y_{sym}.json").read_text(encoding="utf8"))["chart"]["result"][0]
    ts = pd.to_datetime(d["timestamp"], unit="s", utc=True).tz_convert("America/New_York")
    ts = ts.tz_localize(None).normalize()
    q = d["indicators"]["quote"][0]
    adj = d["indicators"]["adjclose"][0]["adjclose"] if d["indicators"].get("adjclose") else None
    s = pd.Series(adj if adj is not None else q["close"], index=ts, dtype=float).dropna()
    return s[~s.index.duplicated(keep="last")].sort_index()


def corr_stats(a: pd.Series, b: pd.Series):
    d = pd.concat([a, b], axis=1).dropna()
    if len(d) < 3:
        return None
    c = float(d.iloc[:, 0].corr(d.iloc[:, 1]))
    return round(c, 3)


def panel_stats(total: pd.DataFrame, label: str, symbols) -> dict:
    out = {"label": label, "start": total.index[0].strftime("%Y-%m-%d"),
           "end": total.index[-1].strftime("%Y-%m-%d"), "days": len(total), "assets": {}}
    idx = total.index
    dx_d = C._asof_strictly_before(idx)
    dx_ret = dx_d.pct_change()
    # monthly grid: actual last trading day of each month
    me = pd.DatetimeIndex(idx.to_series().groupby(idx.to_period("M")).max().values)
    mret = total.loc[me].pct_change(fill_method=None)
    mdx = C._asof_strictly_before(me).pct_change(fill_method=None)
    z60 = C.dxy_momentum(me, 60)
    z120 = C.dxy_momentum(me, 120)
    for s in symbols:
        r = total[s].pct_change(fill_method=None)
        d21 = pd.concat([total[s].pct_change(21, fill_method=None), dx_d.pct_change(21, fill_method=None)], axis=1).dropna()
        roll = r.rolling(120).corr(dx_ret).dropna()
        # monthly beta & R2 of same-month return on DXY
        mm = pd.concat([mret[s], mdx.rename("DXY")], axis=1).dropna()
        x, y = mm["DXY"].to_numpy(), mm[s].to_numpy()
        beta = float(np.polyfit(x, y, 1)[0])
        r2 = float(np.corrcoef(x, y)[0, 1] ** 2)
        up = mm["DXY"] > 0
        fwd = mret[s].shift(-1).reindex(mm.index)
        tab = pd.DataFrame({"fwd": fwd, "z60": z60.reindex(mm.index),
                            "z120": z120.reindex(mm.index)}).dropna()
        out["assets"][s] = dict(
            daily_corr=corr_stats(r, dx_ret),
            corr_21d_change=round(float(d21.iloc[:, 0].corr(d21.iloc[:, 1])), 3),
            monthly_corr=round(float(np.corrcoef(x, y)[0, 1]), 3),
            monthly_beta=round(beta, 3),
            monthly_r2=round(r2, 3),
            roll120_mean=round(float(roll.mean()), 3),
            roll120_min=round(float(roll.min()), 3),
            roll120_max=round(float(roll.max()), 3),
            roll120_last=round(float(roll.iloc[-1]), 3),
            same_month_dxy_up=round(100 * float(mm.loc[up, s].mean()), 2),
            same_month_dxy_down=round(100 * float(mm.loc[~up, s].mean()), 2),
            next_month_dxy_up=round(100 * float(fwd[up].mean()), 2),
            next_month_dxy_down=round(100 * float(fwd[~up].mean()), 2),
            pred_z60_corr=round(float(tab["z60"].corr(tab["fwd"])), 3) if len(tab) > 2 else None,
            pred_z120_corr=round(float(tab["z120"].corr(tab["fwd"])), 3) if len(tab) > 2 else None,
            n_months=int(len(tab)),
        )
    return out


def fx_decomposition(total: pd.DataFrame, symbols) -> dict:
    cny = load_yahoo("CNY=X")
    gld = load_yahoo("GLD")
    qqq = load_yahoo("QQQ")
    idx = total.index
    me = pd.DatetimeIndex(idx.to_series().groupby(idx.to_period("M")).max().values)
    r = total.loc[me].pct_change(fill_method=None)
    r = r[[c for c in symbols if c in r.columns]]
    mdx = C._asof_strictly_before(me).pct_change(fill_method=None)
    fx = cny.reindex(me, method="ffill").pct_change(fill_method=None)
    gm = gld.reindex(me, method="ffill").pct_change(fill_method=None)
    qm = qqq.reindex(me, method="ffill").pct_change(fill_method=None)
    df = pd.concat([r, pd.DataFrame({"DXY": mdx, "USDCNY": fx, "GLD_USD": gm, "QQQ_USD": qm})],
                   axis=1).dropna()
    out = {"months": int(len(df)), "corr": {c: round(float(df["DXY"].corr(df[c])), 3)
            for c in df.columns if c != "DXY"}}
    out["corr"]["DXY_USDCNY"] = round(float(df["DXY"].corr(df["USDCNY"])), 3)
    out["corr"]["DXY_GLD_USD"] = round(float(df["DXY"].corr(df["GLD_USD"])), 3)
    out["corr"]["DXY_QQQ_USD"] = round(float(df["DXY"].corr(df["QQQ_USD"])), 3)
    out["corr"]["GLD_USD_USDCNY"] = round(float(df["GLD_USD"].corr(df["USDCNY"])), 3)
    out["corr"]["QQQ_USD_USDCNY"] = round(float(df["QQQ_USD"].corr(df["USDCNY"])), 3)
    if "518880" in df and "513100" in df:
        out["identity"] = {
            "gold_CNY_corr_GLD_USD_plus_FX": round(float(df["518880"].corr(df["GLD_USD"] + df["USDCNY"])), 3),
            "qdii_CNY_corr_QQQ_USD_plus_FX": round(float(df["513100"].corr(df["QQQ_USD"] + df["USDCNY"])), 3),
        }
    return out


def long_history() -> dict:
    """Predictive regressions over long Yahoo histories (monthly, next-month)."""
    out = {}
    for sym, start in [("GC=F", "2000-09-01"), ("NQ=F", "2000-09-01"), ("SPY", "1994-01-01"),
                       ("TLT", "2003-01-01"), ("GLD", "2005-01-01"), ("QQQ", "2000-01-01")]:
        p = load_yahoo(sym)
        me = p.resample("ME").last().dropna()
        fwd = me.pct_change().shift(-1)
        tab = pd.DataFrame({"fwd": fwd, "z60": C.dxy_momentum(me.index, 60),
                            "z120": C.dxy_momentum(me.index, 120),
                            "z120_120": C.dxy_momentum(me.index, 120)}).dropna().loc[start:]
        row = {"months": int(len(tab)), "start": tab.index[0].strftime("%Y-%m"),
               "end": tab.index[-1].strftime("%Y-%m")}
        for c in ("z60", "z120"):
            x, y = tab[c].to_numpy(), tab["fwd"].to_numpy()
            cc = float(np.corrcoef(x, y)[0, 1])
            t = cc * np.sqrt(len(x) - 2) / np.sqrt(max(1e-12, 1 - cc * cc))
            row[c] = {"corr": round(cc, 3), "t": round(float(t), 2)}
        out[sym] = row
    # DXY's own momentum persistence
    me = C.DXY.resample("ME").last().dropna()
    fwd = me.pct_change().shift(-1)
    for m in (20, 60, 120):
        z = C.dxy_momentum(me.index, m).reindex(fwd.index)
        tab = pd.DataFrame({"f": fwd, "z": z}).dropna()
        cc = float(tab["z"].corr(tab["f"]))
        t = cc * np.sqrt(len(tab) - 2) / np.sqrt(1 - cc * cc)
        out[f"DXY_own_z{m}"] = {"months": int(len(tab)), "corr": round(cc, 3),
                                "t": round(float(t), 2)}
    return out


def main():
    result = {}
    for label, syms, early in [("current_515450", ("511270", "515450", "518880", "513100"), False),
                               ("early_proxy", ("511010", "510880", "518880", "513100"), True)]:
        ctx = C.make_china_ctx(syms, early)
        result[label] = panel_stats(ctx["total"], label, syms)
        result[label]["fx"] = fx_decomposition(ctx["total"], syms)
    # US ETF pool long sample (2005-2026, actual US calendar = its own dates)
    close = pd.DataFrame({s: load_yahoo(s) for s in ("TLT", "IEF", "SPY", "GLD", "QQQ")})
    result["us_etf_2005_2026"] = panel_stats(close.dropna(), "us_etf_2005_2026", list(close.columns))
    result["long_history_prediction"] = long_history()
    (OUT / "dollar_describe.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                              encoding="utf8")
    for k, v in result.items():
        if k == "long_history_prediction":
            print("\n== long-history next-month predictive corr ==")
            for sym, row in v.items():
                print(" ", sym, row)
            continue
        print(f"\n== {k}: {v['start']}..{v['end']} days={v['days']} ==")
        for s, row in v["assets"].items():
            print(f"  {s:8s} day {row['daily_corr']:+.2f} 21d {row['corr_21d_change']:+.2f} "
                  f"mon {row['monthly_corr']:+.2f} beta {row['monthly_beta']:+.2f} R2 {row['monthly_r2']:.2f} "
                  f"roll120 [{row['roll120_min']:+.2f},{row['roll120_max']:+.2f}] "
                  f"same-mo up/dn {row['same_month_dxy_up']:+.2f}/{row['same_month_dxy_down']:+.2f} "
                  f"next-mo up/dn {row['next_month_dxy_up']:+.2f}/{row['next_month_dxy_down']:+.2f} "
                  f"pred60 {row['pred_z60_corr']:+.2f} pred120 {row['pred_z120_corr']:+.2f}")
        if "fx" in v:
            print("  fx:", v["fx"])


if __name__ == "__main__":
    main()
