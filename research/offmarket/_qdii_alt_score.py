"""Screen QDII alternatives to purchase-limited Nasdaq 100 funds."""
import json
import pickle
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, "src")
from ivw.scoring import scorecard_v4

OUT = Path("out/research")
START, END = pd.Timestamp("2021-01-04"), pd.Timestamp("2026-11-30")
CANDIDATES = [
    "161620", "014127",  # 融通核心价值混合(QDII)
    "270023", "021277",  # 广发全球精选股票(QDII)
    "012920", "012922",  # 易方达全球成长精选混合(QDII)
    "018229", "018230",  # 易方达全球优质企业混合(QDII)
    "486002",            # 工银全球精选股票(QDII)
    "008253", "008254",  # 华宝致远混合(QDII)
    "006555", "014002",  # 浦银全球智能科技(QDII)
    "100055", "022184",  # 富国全球科技互联网股票(QDII)
    "005698", "024239",  # 华夏全球科技先锋混合(QDII)
    "539002", "018147",  # 建信新兴市场混合(QDII)
    "017653", "017654",  # 创金合信全球芯片产业股票发起(QDII)
    "000041",            # 华夏全球股票(QDII)
    "202801",            # 南方全球精选配置(QDII-FOF)
    "007455",            # 富国蓝筹精选股票(QDII)
    "017429", "017431",  # 嘉实全球创新龙头股票(QDII)
    "016664", "016665",  # 天弘全球高端制造混合(QDII)
    "007729",            # 招商普盛全球配置(QDII)
    "519696",            # 交银环球精选混合(QDII)
    "006373", "021842",  # 国富全球科技互联混合(QDII)
]
CACHE = OUT / "qdii_alt_navs.pkl"

# reference: 160213 (Nasdaq 100 QDII) from existing cache
ref_df = pd.read_csv(OUT / "default_otc_navs.csv", parse_dates=["date"], dtype={"code": str})
ref = ref_df[ref_df.code == "160213"].set_index("date")["r"].sort_index()


def fetch_all():
    if CACHE.exists():
        return pickle.loads(CACHE.read_bytes())
    s = requests.Session()
    s.trust_env = False
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    out = {}
    for code in CANDIDATES:
        url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js"
        for attempt in range(3):
            try:
                r = s.get(url, headers=headers, timeout=25)
                m = re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", r.text, re.S)
                if not m:
                    print("no data", code)
                    break
                rows = json.loads(m.group(1))
                df = pd.DataFrame(rows)
                df["date"] = (pd.to_datetime(df["x"], unit="ms", utc=True)
                              .dt.tz_convert("Asia/Shanghai").dt.tz_localize(None).dt.normalize())
                df["r"] = pd.to_numeric(df["equityReturn"], errors="coerce") / 100.0
                df = df[(df.date >= "2020-12-01") & (df.date <= END)][["date", "r"]].dropna()
                out[code] = df
                break
            except Exception as e:
                print("err", code, type(e).__name__, e)
                time.sleep(0.5)
        time.sleep(0.25)
    CACHE.write_bytes(pickle.dumps(out))
    return out


def metrics_for(code, df):
    s = df.set_index("date")["r"].sort_index()
    s = s[~s.index.duplicated(keep="last")]
    idx = (1 + s).cumprod()
    base = idx[idx.index <= pd.Timestamp("2020-12-31")]
    if base.empty:
        return None
    idx = idx / float(base.iloc[-1])
    # align to ETF calendar
    b = pd.read_csv("out/research/window2019/bars/518880.csv", parse_dates=["date"])
    cal = pd.DatetimeIndex(sorted(b[(b.date >= START) & (b.date <= END)].date))
    aligned = idx.reindex(cal).ffill()
    coverage = len(s[(s.index >= START) & (s.index <= END)]) / len(cal)
    equity = 1_000_000 * aligned
    n = len(equity)
    total = float(equity.iloc[-1] / 1_000_000 - 1)
    cagr = (1 + total) ** (252 / n) - 1
    ret = equity.pct_change()
    ret.iloc[0] = equity.iloc[0] / 1_000_000 - 1
    sharpe = float(ret.mean() / ret.std(ddof=1) * np.sqrt(252))
    curve = pd.concat([pd.Series([1_000_000.0]), equity], ignore_index=True)
    mdd = float((curve / curve.cummax() - 1).min())
    met = dict(cagr=round(cagr, 6), sharpe=round(sharpe, 6), max_drawdown=round(mdd, 6),
               annual_turnover=0.0)
    v4 = None
    if n >= 756:
        card = scorecard_v4(equity, 1_000_000, met, 1)
        v4 = card["total"]
    j = pd.concat([s.rename("f"), ref.rename("ref")], axis=1).dropna()
    corr = float(j["f"].corr(j["ref"])) if len(j) > 100 else np.nan
    beta = float(j["f"].cov(j["ref"]) / j["ref"].var()) if len(j) > 100 else np.nan
    # worst/1yr returns etc
    ann = {}
    d = equity.pct_change()
    d.iloc[0] = equity.iloc[0] / 1_000_000 - 1
    for y, v in (1 + d).groupby(d.index.year).prod().items():
        ann[str(y)] = round(100 * (v - 1), 1)
    return dict(v4=None if v4 is None else round(v4, 2), cagr=round(100 * cagr, 2),
                mdd=round(100 * mdd, 2), sharpe=round(sharpe, 2), corr=round(corr, 3),
                beta=round(beta, 2), n_days=int(n), coverage=round(coverage, 3),
                first=str(s.index.min().date()), annual=ann)


def main():
    nav = fetch_all()
    status = pd.read_csv(OUT / "fund_purchase_status.csv", dtype={"基金代码": str})
    status = status.set_index("基金代码")
    rows = []
    for code in CANDIDATES:
        if code not in nav:
            print("missing", code)
            continue
        m = metrics_for(code, nav[code])
        if m is None:
            continue
        st = status.loc[code] if code in status.index else None
        rows.append(dict(code=code,
                         name=st["基金简称"] if st is not None else "",
                         type=st["基金类型"] if st is not None else "",
                         status=st["申购状态"] if st is not None else "",
                         limit=st["日累计限定金额"] if st is not None else np.nan,
                         fee=st["手续费"] if st is not None else np.nan,
                         **{k: v for k, v in m.items() if k != "annual"},
                         annual=m["annual"]))
    out = pd.DataFrame(rows).sort_values("corr", ascending=False)
    out.to_csv(OUT / "qdii_alt_screen.csv", index=False, encoding="utf8")
    pd.set_option("display.width", 300)
    pd.set_option("display.max_columns", 30)
    print(out[["code", "name", "type", "status", "limit", "v4", "cagr", "mdd", "sharpe", "corr", "beta", "n_days", "first"]].to_string(index=False))
    print("\nannual returns:")
    for r in rows:
        print(r["code"], r["name"], r["annual"])


if __name__ == "__main__":
    main()
