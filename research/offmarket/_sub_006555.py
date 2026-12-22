"""Quick test: default strategy with 513100 replaced by 006555 (浦银全球智能科技 QDII)."""
import json, re, sys, time
import numpy as np
import pandas as pd
import requests

sys.path.insert(0, "examples")
sys.path.insert(0, "src")
import compare_asset_swaps as m
from ivw.backtest import FeesConfig, run_backtest, compute_metrics
from ivw.data import build_total_return

m.ALLOWED_GAPS["511270"] = set(m.ALLOWED_GAPS["511270"]) | {"2019-11-07", "2020-01-07"}
for s in ("511270", "515450", "518880", "513100"):
    f = pd.read_csv(f"out/research/window2019/bars/{s}.csv", index_col="date", parse_dates=["date"])
    m.BARS[s] = f.sort_index()

close_raw, open_raw, actions, digest = m.universe_panel(("511270", "515450", "518880", "513100"))
tr = build_total_return(close_raw, actions)
cal = tr.index[(tr.index >= "2020-07-03") & (tr.index <= "2026-11-30")]
tr = tr.reindex(cal).ffill()

# fetch 006555 full history
s = requests.Session(); s.trust_env = False
r = s.get("https://fund.eastmoney.com/pingzhongdata/006555.js", headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
rows = json.loads(re.search(r"Data_netWorthTrend\s*=\s*(\[.*?\]);", r.text, re.S).group(1))
df = pd.DataFrame(rows)
df["date"] = pd.to_datetime(df["x"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai").dt.tz_localize(None).dt.normalize()
df["r"] = pd.to_numeric(df["equityReturn"], errors="coerce") / 100
ser = df.set_index("date")["r"].sort_index().reindex(cal)
ser = ser.shift(1).fillna(0.0)
idx = (1 + ser).cumprod(); idx = idx / idx.iloc[0]

for start, tag in (("2021-01-04", "2021_01"), ("2020-09-01", "2020_09")):
    for name, columns in (("baseline ETF", tr), ("513100->006555", tr[["511270", "515450", "518880"]].assign(**{"006555": idx}))):
        cols = list(columns.columns)
        cfg = m.make_config("guard-cash-4", tuple(cols), bond="511270", start=start, end="2026-11-30")
        cfg = cfg.__class__(**{**cfg.__dict__, "fees": FeesConfig(bps=0.0, minimum=0.0)})
        res = run_backtest(cfg, columns, columns.copy(),
                           pd.DataFrame(columns=["symbol", "type", "ex_date", "cash_per_share", "ratio"]), "tr")
        met = res.metrics
        d = res.equity.pct_change(); d.iloc[0] = res.equity.iloc[0] / cfg.initial_cash - 1
        ann = {str(y): round(100 * (v - 1), 2) for y, v in (1 + d).groupby(d.index.year).prod().items()}
        print(tag, name, "v4", round(met["scorecard_v4"]["total"], 2),
              "cagr", round(100 * met["cagr"], 3), "mdd", round(100 * met["max_drawdown"], 3),
              "sharpe", round(met["sharpe"], 3), "avg_nasdaq", round(100 * res.weights[cols[-1]].mean(), 1),
              ann)
