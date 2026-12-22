"""First sweep: knobs of the fusion-4 + guard pipeline on both samples."""
import sys
from dataclasses import replace

import numpy as np
import pandas as pd

sys.path.insert(0, "research/vol-risk-off")
sys.path.insert(0, "out/research")
from _core import fusion_targets  # noqa: E402
from _lab import config_for, load, run, summarize, targets_for  # noqa: E402
from validate_research import window  # noqa: E402

CTX = {early: load(early) for early in (False, True)}
CFG = {early: config_for(CTX[early], "guard-4") for early in (False, True)}
BASE = {early: targets_for(CTX[early], "guard-4") for early in (False, True)}
REF_RESULT = {early: run(CTX[early], BASE[early]) for early in (False, True)}
REF = {early: np.array([window(REF_RESULT[early], CFG[early], d)
                        for d in REF_RESULT[early].equity.index[755:][::-63]])
       for early in (False, True)}


def evaluate(name, **kwargs):
    out = {}
    for early in (False, True):
        tg = fusion_targets(CTX[early], **kwargs)
        res = run(CTX[early], tg)
        row = summarize(res, CFG[early], REF[early])
        out[early] = row
    return name, out


def main():
    cases = [("base", {})]
    for n in (20, 60, 120):
        cases.append((f"rev{n}", dict(rev_n=n)))
    for c in (0.1, 0.3, 0.4):
        cases.append((f"revc{c}", dict(rev_c=c)))
    for n in (60, 120):
        cases.append((f"rev{n}c0.3", dict(rev_n=n, rev_c=0.3)))
    for hl in (15, 20, 30, 60):
        cases.append((f"hl{hl}", dict(vol_hl=hl)))
    for p in (1.0, 2.0, 2.5):
        cases.append((f"pow{p}", dict(power=p)))
    for b in (0.0, 0.5, 1.0):
        cases.append((f"blend{b}", dict(blend=b)))
    for c in (0.0, 0.4):
        cases.append((f"anchorc{c}", dict(anchor_c=c)))
    for bm in (2.0, 6.0):
        cases.append((f"bondmult{bm}", dict(bond_mult=bm)))
    for kind in ("shrink_cap", "tail_guard", "bond_fusion"):
        cases.append((kind, dict(guard=kind)))
    for wins in ((60,), (90,), (120,), (20, 60, 120), (40, 80, 120)):
        cases.append((f"cw{wins}", dict(corr_windows=wins)))
    for s in (0.5, 1.5):
        cases.append((f"shrink{s}", dict(corr_shrink=s)))
    for t in (1.1, 1.15, 1.3):
        cases.append((f"hot{t}", dict(hot_thresh=t)))
    for lv in (0.40, 0.50):
        cases.append((f"hotlvl{lv}", dict(hot_level=lv)))
    cases.append(("norecover", dict(recover=False)))
    cases.append(("notail", dict(tail=False)))

    rows = []
    for name, kwargs in cases:
        name, out = evaluate(name, **kwargs)
        c, e = out[False], out[True]
        rows.append(dict(name=name, cur_v2=c["v2"], cur_v3=c["v3"], cur_cagr=c["cagr"],
                         cur_mdd=c["mdd"], cur_to=c["turnover"], cur_wins=c["wins"],
                         early_v2=e["v2"], early_v3=e["v3"], early_cagr=e["cagr"],
                         early_mdd=e["mdd"], early_to=e["turnover"], early_wins=e["wins"],
                         sum_v2=c["v2"] + e["v2"], sum_v3=c["v3"] + e["v3"]))
        print(rows[-1], flush=True)
    table = pd.DataFrame(rows)
    table.to_csv("out/research/_sweep1.csv", index=False)
    print(table.sort_values("sum_v2", ascending=False).round(2).to_string(index=False))


if __name__ == "__main__":
    main()
