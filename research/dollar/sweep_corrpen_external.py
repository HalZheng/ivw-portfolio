"""Grid for the static DXY correlation-penalty overlay on external panels."""
from __future__ import annotations
import itertools, sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C
import dxy_external as E

def main():
    rows = []
    for label, build in [("us_tlt", lambda: E.us_ctx(("TLT", "SPY", "GLD", "QQQ"))),
                         ("us_ief", lambda: E.us_ctx(("IEF", "SPY", "GLD", "QQQ"))),
                         ("cn_2005_2014", E.cn_2005_ctx)]:
        ctx = build()
        base = ctx["targets"]
        base_m = C.summarize_row(E.run_external(ctx, base))
        rows.append(dict(dataset=label, scope="base", w=0, gamma=0.0, **base_m))
        print(label, "base", round(base_m["v4"], 2), flush=True)
        for w, gamma in itertools.product((20, 40, 60, 90, 120, 250),
                                          (-0.5, -0.4, -0.25, -0.1, 0.1, 0.25, 0.4, 0.5)):
            tg = C.corr_penalty_targets(ctx, base, corr_window=w, gamma=gamma, scope="risky")
            C.check_targets(tg)
            mm = C.summarize_row(E.run_external(ctx, tg))
            rows.append(dict(dataset=label, scope="risky", w=w, gamma=gamma, **mm))
        print(label, "done", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/dollar_sweep_corrpen_external.csv", index=False)
    print("wrote", len(df))

if __name__ == "__main__":
    main()
