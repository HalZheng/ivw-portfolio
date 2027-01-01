"""Cross-market external validation: same guard-4 / guard-cash-4 rules on a US ETF pool."""
import json
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd

from _gc_robust import full_metrics
from _candidate_deep import period_stats

from ivw.backtest import _target_weights, load_backtest_config, run_backtest, with_preset
from ivw.data import ACTION_COLUMNS
import ivw.backtest as _bt
import ivw.strategy as _st

OUT = Path("out/research")
POOL = ("TLT", "SPY", "GLD", "QQQ")
POOL_IEF = ("IEF", "SPY", "GLD", "QQQ")


def install_us_calendar(index):
    """Swap the SSE calendar helpers for US-session month ends of this panel."""
    idx = pd.DatetimeIndex(index).sort_values()

    def anchor(stamp, unit, anchor_name):
        end = pd.Timestamp(stamp) + pd.offsets.MonthEnd(0)
        pos = idx.searchsorted(end, side="right") - 1
        return idx[max(pos, 0)]

    def nxt(value):
        pos = idx.searchsorted(pd.Timestamp(value), side="right")
        return idx[pos] if pos < len(idx) else idx[-1] + pd.Timedelta(days=10)

    _bt.anchor_session = anchor
    _st.anchor_session = anchor
    _bt.next_session = nxt


def load_yahoo(symbol):
    path = OUT / f"_y_{symbol}.json"
    data = json.loads(path.read_text(encoding="utf8"))
    res = data["chart"]["result"][0]
    ts = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert("America/New_York").tz_localize(None).normalize()
    q = res["indicators"]["quote"][0]
    adj = res["indicators"]["adjclose"][0]["adjclose"]
    frame = pd.DataFrame({"open": q["open"], "close": q["close"], "adjclose": adj}, index=ts)
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    frame["open_adj"] = frame["open"] * frame["adjclose"] / frame["close"]
    return frame


def build_pool(symbols):
    frames = {s: load_yahoo(s) for s in symbols}
    close = pd.DataFrame({s: frames[s]["adjclose"] for s in symbols}).dropna()
    op = pd.DataFrame({s: frames[s]["open_adj"] for s in symbols}).reindex(close.index).ffill()
    return close, op


def make_cfg(preset, symbols, start, end):
    base = load_backtest_config("config/backtest.yaml", apply_preset=False)
    cfg = with_preset(base, Path("."), preset, execute="next_open")
    cfg = replace(cfg, universe=tuple(symbols), start=pd.Timestamp(start),
                  end=pd.Timestamp(end), end_latest=False,
                  strategy=replace(cfg.strategy, bond=symbols[0]))
    return cfg


def run_pool(symbols, start="2006-01-03", end="2026-11-30"):
    close, op = build_pool(symbols)
    install_us_calendar(close.index)
    actions = pd.DataFrame(columns=ACTION_COLUMNS)
    idx = close.index
    days = idx[:-1][idx[:-1].month != idx[1:].month]
    days = days[(days >= pd.Timestamp(start) - pd.Timedelta(days=20)) & (days <= pd.Timestamp(end))]
    out = {}
    for preset in ("classic-4", "guard-4", "guard-cash-4"):
        cfg = make_cfg(preset, symbols, start, end)
        targets = pd.DataFrame({d: _target_weights(cfg, close, actions, d) for d in days}).T
        targets = targets[[*symbols, "CASH"]]
        res = run_backtest(cfg, close, op, actions, "yahoo-us", research_targets=targets.to_dict("index").__getitem__)
        out[preset] = (cfg, targets, res)
    return close, out


def main():
    for label, symbols in (("US-4: TLT/SPY/GLD/QQQ", POOL), ("US-4 IEF variant", POOL_IEF)):
        close, out = run_pool(symbols)
        print(f"\n================ {label} ({close.index[0].date()} .. {close.index[-1].date()}) ================")
        base_cfg, base_tg, base_res = out["guard-4"]
        cfg, tg, res = out["guard-cash-4"]
        hot = tg.index[tg["CASH"] > 0.5]
        print(f"hot defense months ({len(hot)}): {[str(d.date()) for d in hot]}")
        for name, (c, t, r) in (("classic-4", out["classic-4"]), ("guard-4", (base_cfg, base_tg, base_res)),
                                ("guard-cash-4", (cfg, tg, res))):
            m = full_metrics(r, c)
            print(f"{name:14s} v4 {m['v4']:6.2f} cagr {m['cagr']:6.2f} "
                  f"mdd {m['mdd']:7.2f} sharpe {m['sharpe']:.3f} to {m['turnover']:5.0f} "
                  f"uw {m['underwater']:4d} wy {m['worst_year']:6.2f} es1 {m['es1']:7.3f}")
        print("\nsubperiods (cagr / mdd):")
        for pn, s, e in (("2006-2009", "2006-01-03", "2009-12-31"),
                         ("2010-2014", "2010-01-04", "2014-12-31"),
                         ("2015-2019", "2015-01-02", "2019-12-31"),
                         ("2020-2026", "2020-01-02", "2026-11-30")):
            vals = []
            for name, (c, t, r) in (("classic-4", out["classic-4"]), ("guard-4", (base_cfg, base_tg, base_res)),
                                    ("guard-cash-4", (cfg, tg, res))):
                p = period_stats(r, c, s, e)
                vals.append(f"{name}: {p['cagr']:+.2f}%/{p['mdd']:.2f}%"
                            + (f"/v4 {p['v4']:.1f}" if "v4" in p else ""))
            print(f"  {pn}  " + " | ".join(vals))
        # yearly
        yr = lambda r: {a["year"]: round(100 * a["return"], 1) for a in r.metrics["annual_returns"]}
        print("annual guard-4     :", yr(base_res))
        print("annual guard-cash-4:", yr(res))


if __name__ == "__main__":
    main()
