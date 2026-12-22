"""Combine shrink factor and reversal tilt candidates, then scenario check."""
import sys
from pathlib import Path

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd

from _lab import config_for, load, run, targets_for  # noqa: E402
from _gc_robust import defense_targets, full_metrics, trigger_dates  # noqa: E402
from _frontier2 import Prep  # noqa: E402
from _frontier1 import skip_small_rebalance  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402
from ivw.strategy import cap_row  # noqa: E402

OUT = Path("out/research")


def combo_base(prep, factor, c, power=1.5, mode="corr90"):
    cols, risky, bond = prep.cols, prep.risky, prep.bond
    bw = prep.bond_weight()
    multi = prep.corr_scores()
    out = {}
    method = f"baseline_tilt_p{power}_c{c}"
    for d in prep.dates:
        budget = 0.9 - bw[d]
        shares = pd.Series(prep.core_weights(d, method), index=risky)
        shares = cap_row(shares / shares.sum(), 0.45 / budget)
        raw = shares * budget
        if mode == "corr90":
            hist = prep.ret[risky].loc[:d].tail(90)
            score = (hist.corr().sum(skipna=False) - 1) * factor
        else:
            score = multi[d] * factor
        risky_w = budget * cap_row(raw * np.exp(-score), 0.45 / budget)
        out[d] = {bond: bw[d], **risky_w.to_dict(), "CASH": 0.1}
    return pd.DataFrame(out).T[[*cols, "CASH"]]


def main():
    contexts, cfgs, tgs, preps, trig = {}, {}, {}, {}, {}
    for e in (False, True):
        ctx = load(e)
        contexts[e] = ctx
        cfgs[e] = config_for(ctx, "guard-4")
        tgs[e] = targets_for(ctx, "guard-4")
        preps[e] = Prep(ctx, tgs[e])
        trig[e] = trigger_dates(ctx, tgs[e])
    scenarios = {
        "std": {}, "stress": dict(initial_cash=100_000, slippage_bps=10),
        "small50k": dict(initial_cash=50_000), "delay1": dict(delay=1),
        "delay2": dict(delay=2), "slip20": dict(slippage_bps=20), "slip50": dict(slippage_bps=50),
    }
    rows = []

    def eval_case(name, tgs_map):
        for e in (False, True):
            tag = "cur" if not e else "early"
            for sc, kw in scenarios.items():
                try:
                    res = run(contexts[e], tgs_map[e], preset="guard-4", **kw)
                    m = full_metrics(res, cfgs[e])
                    rows.append(dict(name=name, sample=tag, scenario=sc, v2=m["v2"], v3=m["v3"],
                                     cagr=m["cagr"], mdd=m["mdd"], turnover=m["turnover"]))
                except InvVolError as exc:
                    rows.append(dict(name=name, sample=tag, scenario=sc, v2=np.nan,
                                     error=exc.code))

    # references
    gc4 = {e: defense_targets(tgs[e], trig[e]) for e in (False, True)}
    g4 = {e: tgs[e] for e in (False, True)}
    eval_case("guard-4", g4)
    eval_case("guard-cash-4", gc4)
    cases = {}
    for factor in (0.25, 0.5, 0.75):
        for c in (0.2, 0.25, 0.3, 0.35):
            cases[f"s{factor}_c{c}"] = {
                e: defense_targets(combo_base(preps[e], factor, c), trig[e]) for e in (False, True)}
    for name, tg in cases.items():
        eval_case(name, tg)
    # skip0.05 on promising combos
    for base_name in ("s0.75_c0.25", "s0.5_c0.25", "s0.75_c0.3"):
        eval_case(base_name + "_skip05",
                  {e: skip_small_rebalance(cases[base_name][e], 0.05) for e in (False, True)})
    table = pd.DataFrame(rows)
    table.to_csv(OUT / "_combo_results.csv", index=False)
    piv = table.pivot_table(index="name", columns=["sample", "scenario"], values="v2", aggfunc="first")
    print(piv.round(2).to_string())
    base = table[table.name == "guard-cash-4"].set_index(["sample", "scenario"]).v2
    print("\nmin dv2 vs guard-cash-4 across scenarios / mean:")
    for name in table.name.unique():
        sub = table[table.name == name].set_index(["sample", "scenario"]).v2
        diff = sub - base
        print(f"  {name:22s} cur mean {diff.loc['cur'].mean():+.2f} min {diff.loc['cur'].min():+.2f} "
              f"max {diff.loc['cur'].max():+.2f} | early mean {diff.loc['early'].mean():+.2f} "
              f"min {diff.loc['early'].min():+.2f} max {diff.loc['early'].max():+.2f}")


if __name__ == "__main__":
    main()
