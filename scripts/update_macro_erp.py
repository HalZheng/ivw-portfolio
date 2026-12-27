"""Refresh data/macro/cn_erp_inputs.csv from public CSI and Eastmoney endpoints.

Usage: python scripts/update_macro_erp.py [--root .]

Inputs:
- CSI Dividend Index (000922 price and H00922 total return) daily closes -> trailing
  252-session dividend yield proxy (percent).
- China 10Y government bond yield (Eastmoney RPTA_WEB_TREASURYYIELD) -> prior-day yield.
- spread = dividend_yield - prior-day 10Y yield (percentage points).
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path

import pandas as pd

UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.csindex.com.cn/"}


def _get(url: str, timeout: int = 40) -> bytes:
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def _csi_close(code: str, start: str, end: str) -> pd.Series:
    url = (f"https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={code}"
           f"&startDate={start}&endDate={end}")
    payload = json.loads(_get(url).decode("utf-8"))
    rows = payload.get("data") or []
    if not rows:
        raise RuntimeError(f"no CSI data for {code}")
    frame = pd.DataFrame(rows)
    frame["tradeDate"] = pd.to_datetime(frame["tradeDate"].astype(str))
    series = pd.to_numeric(frame.set_index("tradeDate")["close"], errors="coerce").dropna().sort_index()
    return series[~series.index.duplicated(keep="last")]


def _cn10() -> pd.Series:
    rows = []
    page = 1
    while True:
        url = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
               "reportName=RPTA_WEB_TREASURYYIELD&columns=ALL&pageSize=500"
               f"&pageNumber={page}&sortColumns=SOLAR_DATE&sortTypes=-1")
        payload = json.loads(_get(url).decode("utf-8"))
        result = payload.get("result") or {}
        data = result.get("data") or []
        rows.extend(data)
        if not data or page >= int(result.get("pages", 1)):
            break
        page += 1
    frame = pd.DataFrame(rows)
    frame["date"] = pd.to_datetime(frame["SOLAR_DATE"]).dt.normalize()
    series = pd.to_numeric(frame.set_index("date")["EMM00166466"], errors="coerce").dropna().sort_index()
    return series[~series.index.duplicated(keep="last")]


def build(start: str = "20041201", end: str | None = None) -> pd.DataFrame:
    end = end or pd.Timestamp.today().strftime("%Y%m%d")
    price = _csi_close("000922", start, end)
    total = _csi_close("H00922", start, end)
    idx = price.index.intersection(total.index)
    rp = price.loc[idx].pct_change(fill_method=None)
    rt = total.loc[idx].pct_change(fill_method=None)
    div = (1 + rt) / (1 + rp) - 1
    dividend_yield = (div.rolling(252, min_periods=200).sum() * 100).dropna()
    rate = _cn10()
    prior = rate.reindex(dividend_yield.index, method="ffill").shift(1)
    spread = (dividend_yield - prior).dropna()
    dy = dividend_yield.reindex(spread.index)
    used = dy - spread
    out = pd.DataFrame({
        "date": spread.index.strftime("%Y-%m-%d"),
        "dividend_yield": dy.to_numpy(),
        "cn10_yield": used.to_numpy(),
        "spread": spread.to_numpy(),
    })
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    frame = build()
    target = root / "data" / "macro" / "cn_erp_inputs.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(target, index=False, float_format="%.8f")
    print(f"wrote {target} rows={len(frame)} {frame.date.iloc[0]}..{frame.date.iloc[-1]}")


if __name__ == "__main__":
    main()
