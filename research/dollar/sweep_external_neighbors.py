"""Neighbour check for the slow DXY-beta tilt family across the 3 external panels."""
from __future__ import annotations

import itertools
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402
import dxy_external as E  # noqa: E402


def main():
    panels = [
        ("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ"))),
        ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ"))),
        ("cn_2005_2014", E.cn_2005_ctx),
    ]
    rows = []
    for label, build in panels:
        ctx = build()
        base = ctx["targets"]
        base_m = C.summarize_row(E.run_external(ctx, base))
        rows.append(dict(dataset=label, scope="base", w=0, m=0, lam=0, **base_m))
        print(label, "base", round(base_m["v4"], 2), flush=True)
        for scope, w, m, lam in itertools.product(("risky", "all"), (120, 250), (60, 120, 250),
                                                  (0.1, 0.2, 0.3)):
            tg = C.tilt_targets(ctx, base, corr_window=w, mom_window=m, lam=lam, kind="beta",
                                scope=scope)
            C.check_targets(tg)
            mm = C.summarize_row(E.run_external(ctx, tg))
            rows.append(dict(dataset=label, scope=scope, w=w, m=m, lam=lam, **mm))
        print(label, "done", flush=True)
    df = pd.DataFrame(rows)
    out = Path("out/research/dollar_sweep_external_neighbors.csv")
    df.to_csv(out, index=False)
    print("wrote", out, len(df))


if __name__ == "__main__":
    main()
