"""Grid for the static DXY correlation-penalty overlay on China panels."""
from __future__ import annotations
import itertools, sys
from pathlib import Path
import pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C

DATASETS = {
    "cur515450": (("511270", "515450", "518880", "513100"), False, "guard-4-515450"),
    "earlyprox": (("511010", "510880", "518880", "513100"), True, "guard-4"),
}

def main():
    rows = []
    for label, (syms, early, preset) in DATASETS.items():
        ctx = C.make_china_ctx(syms, early)
        base_tg = C.china_targets(ctx, preset)
        base = C.summarize_row(C.evaluate_china(ctx, base_tg, preset))
        rows.append(dict(dataset=label, scope="base", w=0, gamma=0.0, **base))
        print(label, "base", round(base["v4"], 2), flush=True)
        for w, gamma, scope in itertools.product((20, 40, 60, 90, 120, 250),
                                                  (-0.5, -0.4, -0.25, -0.1, 0.1, 0.25, 0.4, 0.5),
                                                  ("risky",)):
            tg = C.corr_penalty_targets(ctx, base_tg, corr_window=w, gamma=gamma, scope=scope)
            C.check_targets(tg)
            try:
                mm = C.summarize_row(C.evaluate_china(ctx, tg, preset))
                err = None
            except Exception as exc:
                mm = {k: float("nan") for k in base}
                err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, scope=scope, w=w, gamma=gamma, error=err, **mm))
        print(label, "done", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv("out/research/dollar_sweep_corrpen_china.csv", index=False)
    print("wrote", len(df))

if __name__ == "__main__":
    main()
