"""Second sweep: defense design (level, cash, absorption ratio, correlation, continuous)."""
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, "research/vol-risk-off")
sys.path.insert(0, "out/research")
import _sweep1 as S  # noqa: E402
from _core import fusion_targets  # noqa: E402


def evaluate(name, **kwargs):
    out = {}
    for early in (False, True):
        tg = fusion_targets(S.CTX[early], **kwargs)
        res = S.run(S.CTX[early], tg)
        out[early] = S.summarize(res, S.CFG[early], S.REF[early])
    return name, out


def main():
    cases = []
    for lv in (0.35, 0.40, 0.42, 0.44, 0.46, 0.48):
        cases.append((f"hotlvl{lv}", dict(hot_level=lv)))
    for hc in (0.12, 0.15, 0.20, 0.25):
        cases.append((f"hotcash{hc}", dict(hot_cash=hc)))
        cases.append((f"hot40cash{hc}", dict(hot_level=0.40, hot_cash=hc)))
    for ar in (0.55, 0.60, 0.65):
        cases.append((f"ar{ar}", dict(defense_mode="ar", ar_thresh=ar)))
        cases.append((f"hotar{ar}", dict(defense_mode="hot_or_ar", ar_thresh=ar)))
    for c in (0.25, 0.30, 0.35):
        cases.append((f"corr{c}", dict(defense_mode="corr", corr_thresh=c)))
        cases.append((f"hotcorr{c}", dict(defense_mode="hot_or_corr", corr_thresh=c)))
    for k in (0.2, 0.4, 0.6):
        cases.append((f"cont{k}", dict(hot_cont=k)))
    cases.append(("hot40ar0.6", dict(hot_level=0.40, defense_mode="hot_or_ar", ar_thresh=0.60)))
    cases.append(("hot40corr0.3", dict(hot_level=0.40, defense_mode="hot_or_corr", corr_thresh=0.30)))

    rows = []
    for name, kwargs in cases:
        name, out = evaluate(name, **kwargs)
        c, e = out[False], out[True]
        rows.append(dict(name=name, cur_v2=c["v2"], cur_v3=c["v3"], cur_cagr=c["cagr"],
                         cur_mdd=c["mdd"], cur_to=c["turnover"], cur_wins=c["wins"],
                         cur_es1=c["ES1"], early_v2=e["v2"], early_v3=e["v3"], early_cagr=e["cagr"],
                         early_mdd=e["mdd"], early_to=e["turnover"], early_wins=e["wins"],
                         early_es1=e["ES1"], sum_v2=c["v2"] + e["v2"], sum_v3=c["v3"] + e["v3"]))
        print(rows[-1], flush=True)
    table = pd.DataFrame(rows)
    table.to_csv("out/research/_sweep2.csv", index=False)
    print(table.sort_values("sum_v2", ascending=False).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
