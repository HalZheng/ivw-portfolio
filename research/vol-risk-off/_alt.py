"""Alternative risk-based allocation cores: HRP, ES parity, semideviation, GARCH."""
import sys

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.optimize import minimize
from scipy.spatial.distance import squareform

sys.path.insert(0, "research/vol-risk-off")
sys.path.insert(0, "out/research")
import _sweep1 as S  # noqa: E402
from ivw.strategy import cap_row, weights_from_vol  # noqa: E402


def hrp_weights(cov):
    n = len(cov)
    std = np.sqrt(np.diag(cov))
    corr = cov / np.outer(std, std)
    d = np.sqrt(np.clip(0.5 * (1 - corr), 0, 1))
    np.fill_diagonal(d, 0)
    Z = linkage(squareform(d, checks=False), method="single")
    order = list(leaves_list(Z))

    def cvar(idx):
        ivp = 1.0 / np.diag(cov)[idx]
        ivp /= ivp.sum()
        return float(ivp @ cov[np.ix_(idx, idx)] @ ivp)

    w = pd.Series(1.0, index=order)
    clusters = [order]
    while clusters:
        new = []
        for cl in clusters:
            if len(cl) <= 1:
                continue
            half = len(cl) // 2
            left, right = cl[:half], cl[half:]
            v_l, v_r = cvar(left), cvar(right)
            alpha = 1.0 - v_l / (v_l + v_r)
            w[left] *= alpha
            w[right] *= 1.0 - alpha
            new += [left, right]
        clusters = new
    w = w.reindex(range(n))
    w = w / w.sum()
    return w.to_numpy()


def garch_fit(r):
    """GARCH(1,1) with Gaussian QML on a 1-D array of returns."""
    from scipy.signal import lfilter

    r = np.asarray(r, dtype=float)
    var = r.var()
    x = np.concatenate(([var], r[:-1] ** 2))

    def path(theta):
        omega, alpha, beta = np.exp(theta)
        if alpha + beta >= 0.999:
            return None
        s2 = lfilter([1.0], [1.0, -beta], omega + alpha * x, zi=[beta * var])[0]
        return s2

    def nll(theta):
        s2 = path(theta)
        if s2 is None or np.any(s2 <= 0):
            return 1e9
        return float(np.mean(np.log(s2) + r * r / s2))

    best = None
    for init in ((0.05 * var, 0.08, 0.87), (0.1 * var, 0.05, 0.9)):
        try:
            res = minimize(nll, np.log(np.array(init)), method="Nelder-Mead",
                           options=dict(maxiter=400, xatol=1e-4, fatol=1e-6))
            if best is None or res.fun < best.fun:
                best = res
        except Exception:
            continue
    omega, alpha, beta = np.exp(best.x)
    s2 = path(best.x)
    return float(np.sqrt(omega + alpha * r[-1] ** 2 + beta * s2[-1]))


def build_series(ctx, need_garch=False):
    """Return monthly risk-measure frames for the 4 assets."""
    ret = ctx["ret"][list(ctx["symbols"])]
    days = ctx["days"]
    rows = {}
    for d in days:
        h60 = ret.loc[:d].tail(60)
        h120 = ret.loc[:d].tail(120)
        if len(h60) < 60 or h60.isna().any().any():
            continue
        row = {}
        row["std60"] = h60.std()
        row["std120"] = h120.std()
        row["ewma20"] = ret.loc[:d].ewm(halflife=20).std().iloc[-1]
        row["semi60"] = h60.clip(upper=0).pow(2).mean().pow(0.5)
        row["semi120"] = h120.clip(upper=0).pow(2).mean().pow(0.5)
        row["es5_120"] = -h120.apply(lambda s: s.nsmallest(max(1, int(np.ceil(len(s) * .05)))).mean())
        row["es10_120"] = -h120.apply(lambda s: s.nsmallest(max(1, int(np.ceil(len(s) * .1)))).mean())
        if need_garch:
            row["garch"] = pd.Series({c: garch_fit(ret.loc[:d, c].dropna().to_numpy()) for c in ret.columns})
        rows[d] = row
    return rows


def core_targets(ctx, kind, *, cash=0.1, cap=0.5):
    series = build_series(ctx, need_garch=(kind == "garch"))
    cols = list(ctx["symbols"])
    out = {}
    for d, row in series.items():
        if kind.startswith("hrp"):
            window = 120 if kind.endswith("120") else 60
            hist = ctx["ret"].loc[:d, cols].tail(window)
            cov = hist.cov().to_numpy() * 252
            if kind.startswith("hrp_lw"):
                from sklearn.covariance import LedoitWolf
                cov = LedoitWolf().fit(hist.to_numpy()).covariance_ * 252
            w = hrp_weights(cov)
            w = cap_row(pd.Series(w, index=cols), cap / (1 - cash)) * (1 - cash)
            out[d] = {**w.to_dict(), "CASH": cash}
        else:
            key = {"ivw60": "std60", "ivw120": "std120", "ewma20": "ewma20",
                   "semi60": "semi60", "semi120": "semi120",
                   "es5": "es5_120", "es10": "es10_120", "garch": "garch"}[kind]
            w = weights_from_vol(row[key], cap, cash)
            out[d] = w
    return pd.DataFrame(out).T[[*cols, "CASH"]]


if __name__ == "__main__":
    kinds = ["ivw60", "ivw120", "ewma20", "semi60", "semi120", "es5", "es10", "garch",
             "hrp60", "hrp120", "hrp_lw60", "hrp_lw120"]
    rows = []
    for kind in kinds:
        row = {"kind": kind}
        for early in (False, True):
            tg = core_targets(S.CTX[early], kind)
            res = S.run(S.CTX[early], tg)
            m = res.metrics
            row["early" if early else "cur"] = (m["scorecard_v2"]["total"], m["scorecard_v3"]["total"],
                                                round(100 * m["cagr"], 2), round(100 * m["max_drawdown"], 2),
                                                round(100 * m["annual_turnover"], 1))
        rows.append(row)
        print(row, flush=True)
    df = pd.DataFrame(rows)
    df["sum"] = df.cur.apply(lambda x: x[0]) + df.early.apply(lambda x: x[0])
    print(df.sort_values("sum", ascending=False).to_string(index=False))
