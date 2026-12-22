"""Third sweep: volatility-spike cash defense design and exit rules."""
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
    cases = [("base", {})]
    for hc in (0.25, 0.35, 0.45, 0.55, 0.65, 0.75):
        cases.append((f"cash{hc}", dict(hot_cash=hc)))
    for hc in (0.35, 0.45):
        for lv in (0.30, 0.35, 0.40):
            cases.append((f"cash{hc}_bond{lv}", dict(hot_cash=hc, hot_level=lv)))
    for er in (1.0, 1.05, 1.1):
        cases.append((f"exitratio{er}", dict(exit_mode="ratio", exit_ratio=er, hot_cash=0.35)))
    for m in (2, 3):
        cases.append((f"stay{m}", dict(exit_mode="months", defend_months=m, exit_ratio=1.2, hot_cash=0.35)))
        cases.append((f"stay{m}r1.0", dict(exit_mode="months", defend_months=m, exit_ratio=1.0, hot_cash=0.35)))
    for k in (0.2, 0.4, 0.6, 1.0):
        cases.append((f"cashcont{k}", dict(defense_mode="none", cash_cont=k, cash_max=0.4, cash_start=1.0)))
        cases.append((f"cashcont{k}s1.1", dict(defense_mode="none", cash_cont=k, cash_max=0.4, cash_start=1.1)))
    for k in (0.2, 0.4):
        cases.append((f"hotpluscont{k}", dict(hot_cash=0.1, cash_cont=k, cash_max=0.4, cash_start=1.0)))
    for hc in (0.35, 0.45):
        cases.append((f"cash{hc}_rev", dict(hot_cash=hc, recover=False)))

    rows = []
    for name, kwargs in cases:
        name, out = evaluate(name, **kwargs)
        c, e = out[False], out[True]
        rows.append(dict(name=name, cur_v2=c["v2"], cur_v3=c["v3"], cur_cagr=c["cagr"],
                         cur_mdd=c["mdd"], cur_to=c["turnover"], cur_uw=c["underwater"],
                         cur_es1=c["ES1"], early_v2=e["v2"], early_v3=e["v3"], early_cagr=e["cagr"],
                         early_mdd=e["mdd"], early_to=e["turnover"], early_uw=e["underwater"],
                         early_es1=e["ES1"], sum_v2=c["v2"] + e["v2"], sum_v3=c["v3"] + e["v3"]))
        print(rows[-1], flush=True)
    table = pd.DataFrame(rows)
    table.to_csv("out/research/_sweep3.csv", index=False)
    print(table.sort_values("sum_v2", ascending=False).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
