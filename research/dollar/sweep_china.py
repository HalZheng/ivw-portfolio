"""Sweep DXY overlay parameters on China research panels (in-sample exploration).

Writes out/research/dollar_sweep_china.csv. Not a validation run.
"""
from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402

DATASETS = {
    "cur515450": (("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
    "earlyprox": (("511010", "510880", "518880", "513100"), True, "guard-4"),
}
GOLD_QDII = {"518880", "513100"}


def safe_eval(ctx, tg, preset):
    C.check_targets(tg)
    try:
        return C.summarize_row(C.evaluate_china(ctx, tg, preset)), None
    except Exception as exc:  # execution edges (e.g. cash floor with tiny tilts)
        return {k: float("nan") for k in ("v4", "cagr", "mdd", "sharpe", "turnover", "underwater", "worst_year", "worst3", "es1")}, f"{type(exc).__name__}: {exc}"


def main():
    rows = []
    for label, (syms, early, preset) in DATASETS.items():
        ctx = C.make_china_ctx(syms, early)
        base_tg = C.china_targets(ctx, preset)
        base = C.summarize_row(C.evaluate_china(ctx, base_tg, preset))
        rows.append(dict(dataset=label, family="base", **base))
        print(label, "base", {k: round(v, 2) for k, v in base.items()}, flush=True)
        # tilt grid
        t0 = time.time()
        for scope, kind, w, m, lam in itertools.product(
                ("risky", "all"), ("corr", "beta"), (60, 120, 250), (20, 60, 120, 250), (0.1, 0.2, 0.3)):
            tg = C.tilt_targets(ctx, base_tg, corr_window=w, mom_window=m, lam=lam, kind=kind, scope=scope)
            mm, err = safe_eval(ctx, tg, preset)
            rows.append(dict(dataset=label, family="tilt", scope=scope, kind=kind, w=w, m=m, lam=lam, error=err, **mm))
        print(label, "tilt done", f"{time.time()-t0:.0f}s", flush=True)
        # derisk grid
        t0 = time.time()
        for only, m, k, thr in itertools.product(
                ("gold_qdii", "all"), (20, 60, 120, 250), (0.1, 0.2, 0.4, 0.6), (0.0, 0.5, 1.0)):
            only_set = sorted(GOLD_QDII & set(syms)) if only == "gold_qdii" else None
            tg = C.derisk_targets(ctx, base_tg, mom_window=m, k=k, only=only_set, threshold=thr)
            mm, err = safe_eval(ctx, tg, preset)
            rows.append(dict(dataset=label, family="derisk", scope=only, m=m, k=k, thr=thr, error=err, **mm))
        print(label, "derisk done", f"{time.time()-t0:.0f}s", flush=True)
        # shock defense as a full bond defense
        t0 = time.time()
        for m, zt in itertools.product((10, 20, 60), (0.5, 1.0, 1.5, 2.0)):
            dates = C.dxy_shock_dates(ctx, base_tg, mom_window=m, z_thresh=zt)
            tg = C.defense_targets(ctx, base_tg, dates)
            mm, err = safe_eval(ctx, tg, preset)
            rows.append(dict(dataset=label, family="defense", m=m, zthr=zt,
                             n_dates=len(dates), error=err, **mm))
        print(label, "defense done", f"{time.time()-t0:.0f}s", flush=True)
    df = pd.DataFrame(rows)
    out = Path("out/research/dollar_sweep_china.csv")
    df.to_csv(out, index=False)
    print("wrote", out, len(df))


if __name__ == "__main__":
    main()
