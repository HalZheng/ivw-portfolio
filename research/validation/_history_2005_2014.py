"""2005-2014 independent history: CN bond + dividend TRI, gold and Nasdaq in CNY."""
import json
import sys
import urllib.request
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd

from _gc_robust import full_metrics, defense_targets, trigger_dates
from _candidate_deep import period_stats
from _cross_market import install_us_calendar, load_yahoo
from _frontier2 import Prep
from _frontier1 import skip_small_rebalance
from _combo_test import combo_base

from ivw.backtest import _target_weights, load_backtest_config, run_backtest, with_preset
from ivw.data import ACTION_COLUMNS

OUT = Path("out/research")
COLS = ("BOND", "DIV", "GOLD", "QQQ")


def csi_series(code, start="20041231", end="20141231"):
    path = OUT / f"_csi_{code}.csv"
    if not path.exists():
        url = ("https://www.csindex.com.cn/csindex-home/perf/index-perf"
               f"?indexCode={code}&startDate={start}&endDate={end}")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                   "Referer": "https://www.csindex.com.cn/"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf8"))
        rows = payload["data"]
        s = pd.Series({pd.Timestamp(r["tradeDate"]): float(r["close"]) for r in rows}).sort_index()
        s.to_csv(path, header=["close"])
    s = pd.read_csv(path, index_col=0, parse_dates=True).iloc[:, 0].sort_index()
    return s


def build_panel():
    bond = csi_series("H11001")
    div = csi_series("H00015")
    gld = load_yahoo("GLD")
    qqq = load_yahoo("QQQ")
    fx = load_yahoo("CNY=X")["adjclose"]
    gold = gld["adjclose"] * fx.reindex(gld.index).ffill()
    nasdaq = qqq["adjclose"] * fx.reindex(qqq.index).ffill()
    df = pd.DataFrame({"BOND": bond, "DIV": div, "GOLD": gold, "QQQ": nasdaq}).dropna()
    df = df.loc["2005-01-04":"2014-12-31"]
    return df


def make_cfg(preset, symbols, start, end):
    base = load_backtest_config("config/backtest.yaml", apply_preset=False)
    cfg = with_preset(base, Path("."), preset, execute="next_open")
    cfg = replace(cfg, universe=tuple(symbols), start=pd.Timestamp(start),
                  end=pd.Timestamp(end), end_latest=False,
                  strategy=replace(cfg.strategy, bond=symbols[0]))
    return cfg


def main():
    panel = build_panel()
    print(f"panel {panel.index[0].date()} .. {panel.index[-1].date()}  n={len(panel)}")
    print("annualised vol:", (np.log(panel).diff().std() * np.sqrt(252)).round(3).to_dict())
    install_us_calendar(panel.index)
    close = panel
    op = panel.copy()
    actions = pd.DataFrame(columns=ACTION_COLUMNS)
    idx = close.index
    days = idx[:-1][idx[:-1].month != idx[1:].month]
    start = idx[idx >= pd.Timestamp("2005-08-01")][0]
    end = idx[-1]
    print("start", start.date(), "end", end.date())
    days = days[(days >= start - pd.Timedelta(days=20)) & (days <= end)]

    results = {}
    for preset in ("classic-4", "guard-4", "guard-cash-4"):
        cfg = make_cfg(preset, COLS, start, end)
        targets = pd.DataFrame({d: _target_weights(cfg, close, actions, d) for d in days}).T
        targets = targets[[*COLS, "CASH"]]
        res = run_backtest(cfg, close, op, actions, "cn-2005-2014", research_targets=targets.to_dict("index").__getitem__)
        results[preset] = (cfg, targets, res)
        m = full_metrics(res, cfg)
        print(f"{preset:14s} v4 {m['v4']:6.2f} cagr {m['cagr']:6.2f} "
              f"mdd {m['mdd']:7.2f} sharpe {m['sharpe']:.3f} to {m['turnover']:5.0f} "
              f"uw {m['underwater']:4d} wy {m['worst_year']:6.2f} es1 {m['es1']:7.3f}")

    # round candidates on this unseen period: shrink+tilt combo and skip0.05
    ctx = dict(symbols=list(COLS), total=close, ret=close.pct_change())
    g4_cfg, g4_tg, g4_res = results["guard-4"]
    prep = Prep(ctx, g4_tg)
    trig = trigger_dates(ctx, g4_tg)
    extra = {
        "s0.75_c0.30": defense_targets(combo_base(prep, 0.75, 0.30), trig),
        "s0.5_c0.35": defense_targets(combo_base(prep, 0.5, 0.35), trig),
        "cash-skip0.05": skip_small_rebalance(results["guard-cash-4"][1], 0.05),
    }
    cfg = make_cfg("guard-4", COLS, start, end)
    for name, tg in extra.items():
        res = run_backtest(cfg, close, op, actions, "cn-2005-2014",
                           research_targets=tg.to_dict("index").__getitem__)
        results[name] = (cfg, tg, res)
        m = full_metrics(res, cfg)
        print(f"{name:14s} v4 {m['v4']:6.2f} cagr {m['cagr']:6.2f} "
              f"mdd {m['mdd']:7.2f} sharpe {m['sharpe']:.3f} to {m['turnover']:5.0f} "
              f"uw {m['underwater']:4d} wy {m['worst_year']:6.2f} es1 {m['es1']:7.3f}")

    tg = results["guard-cash-4"][1]
    hot = tg.index[tg["CASH"] > 0.5]
    print(f"\nhot defense months ({len(hot)}): {[str(d.date()) for d in hot]}")

    print("\nsubperiods (cagr / mdd / v4 if >=756d):")
    for pn, s, e in (("2005-2007", "2005-08-01", "2007-12-31"),
                     ("2008-2009", "2008-01-02", "2009-12-31"),
                     ("2010-2012", "2010-01-04", "2012-12-31"),
                     ("2013-2014", "2013-01-04", "2014-12-31")):
        vals = []
        for preset in ("classic-4", "guard-4", "guard-cash-4"):
            cfg, _, res = results[preset]
            p = period_stats(res, cfg, s, e)
            vals.append(f"{preset}: {p['cagr']:+.2f}%/{p['mdd']:.2f}%"
                        + (f"/v4 {p['v4']:.1f}" if "v4" in p else ""))
        print(f"  {pn}  " + " | ".join(vals))

    print("\nannual returns:")
    for preset in ("classic-4", "guard-4", "guard-cash-4"):
        res = results[preset][2]
        print(f"  {preset:14s}", {a["year"]: round(100 * a["return"], 1) for a in res.metrics["annual_returns"]})


if __name__ == "__main__":
    main()
