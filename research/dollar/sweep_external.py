"""Apply the shortlisted DXY overlays to the three external-validation panels.

Panels: US TLT/SPY/GLD/QQQ, US IEF/SPY/GLD/QQQ, CN 2005-2014 proxy.
Writes out/research/dollar_sweep_external.csv.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dxy_core as C  # noqa: E402
import dxy_external as E  # noqa: E402

# name -> overlay spec; affected="value" maps to GLD+QQQ (US) / GOLD+QQQ (CN proxy)
SPECS = [
    ("base", None),
    ("tilt_beta_w250_m250_l0.3_risky", dict(kind="tilt", scope="risky", kind_="beta", w=250, m=250, lam=0.3)),
    ("tilt_beta_w250_m250_l0.2_risky", dict(kind="tilt", scope="risky", kind_="beta", w=250, m=250, lam=0.2)),
    ("tilt_beta_w120_m250_l0.3_risky", dict(kind="tilt", scope="risky", kind_="beta", w=120, m=250, lam=0.3)),
    ("tilt_beta_w250_m250_l0.3_all", dict(kind="tilt", scope="all", kind_="beta", w=250, m=250, lam=0.3)),
    ("tilt_corr_w120_m60_l0.2_risky", dict(kind="tilt", scope="risky", kind_="corr", w=120, m=60, lam=0.2)),
    ("tilt_corr_w250_m250_l0.2_risky", dict(kind="tilt", scope="risky", kind_="corr", w=250, m=250, lam=0.2)),
    ("derisk_all_m250_thr1.0_k0.2", dict(kind="derisk", scope="all", m=250, k=0.2, thr=1.0)),
    ("derisk_all_m250_thr1.0_k0.4", dict(kind="derisk", scope="all", m=250, k=0.4, thr=1.0)),
    ("derisk_all_m250_thr1.0_k0.6", dict(kind="derisk", scope="all", m=250, k=0.6, thr=1.0)),
    ("derisk_value_m250_thr1.0_k0.4", dict(kind="derisk", scope="value", m=250, k=0.4, thr=1.0)),
    ("derisk_all_m250_thr0.5_k0.4", dict(kind="derisk", scope="all", m=250, k=0.4, thr=0.5)),
    ("derisk_all_m120_thr1.0_k0.4", dict(kind="derisk", scope="all", m=120, k=0.4, thr=1.0)),
    ("defense_m20_z1.5", dict(kind="defense", m=20, zthr=1.5)),
]


def apply_spec(ctx, base, spec):
    if spec is None:
        return base
    if spec["kind"] == "tilt":
        return C.tilt_targets(ctx, base, corr_window=spec["w"], mom_window=spec["m"],
                              lam=spec["lam"], kind=spec["kind_"], scope=spec["scope"])
    if spec["kind"] == "derisk":
        if spec["scope"] == "all":
            only = None
        else:
            value = {"TLT": ("GLD", "QQQ"), "IEF": ("GLD", "QQQ"),
                     "BOND": ("GOLD", "QQQ")}.get(ctx["symbols"][0], ())
            only = [c for c in value if c in ctx["symbols"]]
        return C.derisk_targets(ctx, base, mom_window=spec["m"], k=spec["k"], only=only,
                                threshold=spec["thr"])
    if spec["kind"] == "defense":
        dates = C.dxy_shock_dates(ctx, base, mom_window=spec["m"], z_thresh=spec["zthr"])
        return C.defense_targets(ctx, base, dates)
    raise ValueError(spec["kind"])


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
        rows.append(dict(dataset=label, name="base", **base_m, error=None))
        print(label, "base", {k: round(v, 2) for k, v in base_m.items()}, flush=True)
        for name, spec in SPECS[1:]:
            t0 = time.time()
            try:
                tg = apply_spec(ctx, base, spec)
                C.check_targets(tg)
                mm = C.summarize_row(E.run_external(ctx, tg))
                err = None
            except Exception as exc:
                mm = {k: float("nan") for k in base_m}
                err = f"{type(exc).__name__}: {exc}"
            rows.append(dict(dataset=label, name=name, **mm, error=err))
            print(f"  {name:36s} v4 {mm['v4']:6.2f} dv4 {mm['v4']-base_m['v4']:+6.2f} "
                  f"cagr {mm['cagr']:5.2f} mdd {mm['mdd']:6.2f} to {mm['turnover']:5.0f} "
                  f"({time.time()-t0:.1f}s) {err or ''}", flush=True)
    df = pd.DataFrame(rows)
    out = Path("out/research/dollar_sweep_external.csv")
    df.to_csv(out, index=False)
    print("wrote", out, len(df))


if __name__ == "__main__":
    main()
