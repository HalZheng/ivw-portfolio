"""Frontier screen 2: risk-based cores (ERC, MDP, HRP, min-vol, ES parity) and covariance estimators."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, "research/validation")
sys.path.insert(0, "examples")

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import leaves_list, linkage
from scipy.optimize import minimize
from scipy.spatial.distance import squareform
from sklearn.covariance import LedoitWolf, OAS

from _lab import config_for, load, run, targets_for  # noqa: E402
from _gc_robust import full_metrics, trigger_dates  # noqa: E402
from _core import fusion_targets  # noqa: E402
from ivw.errors import InvVolError  # noqa: E402
from ivw.strategy import _allocation, cap_row, weights_from_vol  # noqa: E402

OUT = Path("out/research")
TAG = {False: "current", True: "early"}


def cov_estimate(hist, method):
    x = hist.to_numpy(dtype=float)
    if method == "sample":
        cov = np.cov(x, rowvar=False, ddof=1) * 252
    elif method == "lw":
        cov = LedoitWolf().fit(x).covariance_ * 252
    elif method == "oas":
        cov = OAS().fit(x).covariance_ * 252
    elif method.startswith("ewma"):
        hl = float(method.replace("ewma", ""))
        n = len(x)
        w = 0.5 ** (np.arange(n - 1, -1, -1) / hl)
        w = w / w.sum()
        mean = (x * w[:, None]).sum(axis=0)
        xc = x - mean
        cov = (xc * w[:, None]).T @ xc / (1 - (w ** 2).sum()) * 252
    else:
        raise ValueError(method)
    return cov


def erc_weights(cov, x0=None):
    n = len(cov)
    diag = np.maximum(np.diag(cov), 1e-16)
    if x0 is None:
        x0 = (1 / np.sqrt(diag))
        x0 = x0 / x0.sum()
    def obj(w):
        rc = w * (cov @ w)
        return float(np.sum((rc - rc.mean()) ** 2)) * 1e8
    cons = [{"type": "eq", "fun": lambda w: w.sum() - 1}]
    res = minimize(obj, x0, method="SLSQP", bounds=[(1e-8, 1)] * n, constraints=cons,
                   options={"maxiter": 200, "ftol": 1e-12})
    w = np.maximum(res.x, 0)
    return w / w.sum()


def minvol_weights(cov, x0=None):
    n = len(cov)
    if x0 is None:
        x0 = np.ones(n) / n
    def obj(w):
        return float(w @ cov @ w)
    res = minimize(obj, x0, method="SLSQP", bounds=[(1e-8, 1)] * n,
                   constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}],
                   options={"maxiter": 200, "ftol": 1e-12})
    w = np.maximum(res.x, 0)
    return w / w.sum()


def mdp_weights(cov, x0=None):
    n = len(cov)
    std = np.sqrt(np.maximum(np.diag(cov), 1e-16))
    if x0 is None:
        x0 = 1 / std
        x0 = x0 / x0.sum()
    def obj(w):
        var = float(w @ cov @ w)
        if var <= 1e-16:
            return 1e9
        return -float(w @ std) / np.sqrt(var)
    res = minimize(obj, x0, method="SLSQP", bounds=[(1e-8, 1)] * n,
                   constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}],
                   options={"maxiter": 300, "ftol": 1e-12})
    w = np.maximum(res.x, 0)
    return w / w.sum()


def hrp_weights(cov, method="single"):
    n = len(cov)
    std = np.sqrt(np.maximum(np.diag(cov), 1e-16))
    corr = cov / np.outer(std, std)
    d = np.sqrt(np.clip(0.5 * (1 - corr), 0, 1))
    np.fill_diagonal(d, 0)
    Z = linkage(squareform(d, checks=False), method=method)
    order = list(leaves_list(Z))

    def cvar(idx):
        ivp = 1.0 / np.maximum(np.diag(cov)[idx], 1e-16)
        ivp = ivp / ivp.sum()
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
    w = w.reindex(range(n)).to_numpy()
    return w / w.sum()


class Prep:
    def __init__(self, ctx, tg_guard):
        self.ctx = ctx
        self.cols = list(ctx["symbols"])
        self.bond = self.cols[0]
        self.risky = self.cols[1:]
        self.total = ctx["total"][self.cols]
        self.ret = self.total.pct_change()
        self.dates = list(tg_guard.index)
        self.ewma = {}
        self.daily_vol = {}
        self.anchor_bond = {}
        self.daily_ret = {}
        self.ewma_hist = self.total.pct_change(fill_method=None)
        for d in self.dates:
            hist = self.total.loc[:d]
            window = self.ret.loc[:d].tail(60)
            dv = window.std()
            ew = self.ewma_hist.loc[:d].ewm(halflife=40).std().iloc[-1]
            self.daily_vol[d] = dv
            self.ewma[d] = ew
            self.daily_ret[d] = window
            score = (hist.iloc[-1] / hist.iloc[-121] - 1) / (dv * np.sqrt(120))
            av = ew * (1 + 0.2 * np.tanh(score))
            av[self.bond] *= 4
            # weights_from_vol with max_weight .5 and cash .1
            inv = 1 / av
            capped = cap_row(inv / inv.sum(), 0.5) * 0.9
            self.anchor_bond[d] = float(capped[self.bond])
        self.raw_limits = {}
        self._adaptive = {}

    def raw_limit(self, d, cov_est="sample", lookback=60):
        key = (cov_est, lookback)
        if key not in self.raw_limits:
            self.raw_limits[key] = {}
        cache = self.raw_limits[key]
        if d in cache:
            return cache[d]
        window = self.ret.loc[:d].tail(lookback)
        vol = window.std()
        cov = cov_estimate(window, cov_est)
        result = 0.5
        for pct in range(10, 51, 5):
            w = _allocation(vol, self.bond, pct / 100, 0.1)
            vec = pd.Series(w).loc[self.cols].to_numpy()
            if vec @ cov @ vec <= 0.06 ** 2:
                result = pct / 100
                break
        cache[d] = result
        return result

    def adaptive_bond(self, cov_est="sample", lookback=60, seed_limit=0.3):
        key = (cov_est, lookback)
        if key in self._adaptive:
            return self._adaptive[key]
        out = {}
        prev = seed_limit
        for d in self.dates:
            raw = self.raw_limit(d, cov_est, lookback)
            lim = max(prev - 0.1, min(raw, prev + 0.1))
            lim = round(lim, 12)
            if lookback == 60 and cov_est == "sample":
                base_bond = weights_from_vol(self.daily_vol[d], 0.5, 0.1)[self.bond]
            else:
                window = self.ret.loc[:d].tail(lookback)
                base_bond = weights_from_vol(window.std(), 0.5, 0.1)[self.bond]
            out[d] = min(base_bond, 0.9 * lim)
            prev = lim
        self._adaptive[key] = out
        return out

    def bond_weight(self, cov_est="sample", lookback=60):
        ad = self.adaptive_bond(cov_est, lookback)
        out = {}
        for d in self.dates:
            blend = 0.75 * self.anchor_bond[d] + 0.25 * ad[d]
            out[d] = blend
        return out

    def hot_dates(self, ctx, tg_guard):
        return set(trigger_dates(ctx, tg_guard))

    def corr_scores(self):
        if hasattr(self, "_corr"):
            return self._corr
        out = {}
        r = self.ret[self.risky]
        for d in self.dates:
            hist = r.loc[:d].tail(120)
            corr = sum(hist.tail(w).corr() for w in (60, 90, 120)) / 3
            score = corr.sum(skipna=False) - 1
            out[d] = score
        self._corr = out
        return out

    def core_weights(self, d, method):
        if method == "baseline":
            ret_hist = self.ret[self.risky]
            dv = self.daily_vol[d]
            hist = self.total.loc[:d]
            rs = (hist[self.risky].iloc[-1] / hist[self.risky].iloc[-61] - 1) / (
                dv[self.risky] * np.sqrt(60))
            tilt = 1 + 0.2 * np.tanh(rs - rs.median())
            ew = self.ewma[d][self.risky]
            vol = (ew * tilt) ** 1.5
            inv = 1 / vol
            return (inv / inv.sum()).to_numpy()
        if method.startswith("ivw"):
            if method == "ivw60":
                vol = self.daily_vol[d][self.risky]
            elif method == "ivw60_ew24":
                vol = self.ewma_hist.loc[:d].ewm(halflife=24).std().iloc[-1][self.risky]
            elif method == "ivw60_ew40":
                vol = self.ewma[d][self.risky]
            else:
                raise ValueError(method)
            inv = 1 / vol
            return (inv / inv.sum()).to_numpy()
        if method.startswith("baseline_tilt"):
            # baseline but tilt scaled: baseline_tilt_p<power>_c<c>
            parts = method.split("_")
            pw = float(parts[2][1:]); c = float(parts[3][1:])
            hist = self.total.loc[:d]
            dv = self.daily_vol[d]
            rs = (hist[self.risky].iloc[-1] / hist[self.risky].iloc[-61] - 1) / (
                dv[self.risky] * np.sqrt(60))
            tilt = 1 + c * np.tanh(rs - rs.median())
            vol = (self.ewma[d][self.risky] * tilt) ** pw
            inv = 1 / vol
            return (inv / inv.sum()).to_numpy()
        if method.startswith("core_ivw60_rev"):
            hist = self.total.loc[:d]
            dv = self.daily_vol[d]
            rs = (hist[self.risky].iloc[-1] / hist[self.risky].iloc[-61] - 1) / (
                dv[self.risky] * np.sqrt(60))
            tilt = 1 + 0.2 * np.tanh(rs - rs.median())
            vol = self.daily_vol[d][self.risky] * tilt
            inv = 1 / vol
            return (inv / inv.sum()).to_numpy()
        if method.startswith(("es", "semi")):
            # es5_120 / es10_120 / semi60_120
            parts = method.split("_")
            hist = self.ret[self.risky].loc[:d].tail(int(parts[-1]))
            if method.startswith("es5"):
                q = max(1, int(np.ceil(len(hist) * 0.05)))
                risk = -hist.apply(lambda s: s.nsmallest(q).mean())
            elif method.startswith("es10"):
                q = max(1, int(np.ceil(len(hist) * 0.10)))
                risk = -hist.apply(lambda s: s.nsmallest(q).mean())
            elif method.startswith("semi"):
                risk = np.sqrt((hist.clip(upper=0) ** 2).mean())
            else:
                raise ValueError(method)
            risk = risk.clip(lower=1e-6)
            inv = 1 / risk
            return (inv / inv.sum()).to_numpy()
        if method.startswith("core_"):
            # core_<kind>_<window>_<cov>
            parts = method.split("_")
            kind = parts[1]
            window = int(parts[2])
            cov_name = parts[3] if len(parts) > 3 else "sample"
            hist = self.ret[self.risky].loc[:d].tail(window)
            if kind == "hrp":
                cov = cov_estimate(hist, "sample")
                link = cov_name if cov_name in ("single", "average", "complete") else "single"
                w = hrp_weights(cov, method=link)
            else:
                cov = cov_estimate(hist, cov_name)
            if kind == "erc":
                w = erc_weights(cov)
            elif kind == "minvol":
                w = minvol_weights(cov)
            elif kind == "mdp":
                w = mdp_weights(cov)
            elif kind == "hrp":
                pass
            elif kind == "maxdecorr":
                std = np.sqrt(np.diag(cov))
                corr = cov / np.outer(std, std)
                w = minvol_weights(corr)
            else:
                raise ValueError(method)
            return np.asarray(w, dtype=float)
        raise ValueError(method)


def build_targets(prep, *, core="baseline", cov_est="sample", cov_lookback=60,
                  guard="multi_cap", hot_cash=0.1, overlay=True, hot_dates=None):
    cols = prep.cols
    bond = prep.bond
    risky = prep.risky
    corr_scores = prep.corr_scores()
    bw = prep.bond_weight(cov_est, cov_lookback)
    rows = {}
    for d in prep.dates:
        cash = 0.1
        bond_w = bw[d]
        budget = 1.0 - cash - bond_w
        shares = pd.Series(prep.core_weights(d, core), index=risky)
        shares = cap_row(shares / shares.sum(), 0.45 / budget)
        rw = shares * budget
        if not overlay:
            risky_w = rw
        elif guard == "multi_cap":
            score = corr_scores[d]
            risky_w = budget * cap_row(rw * np.exp(-score), 0.45 / budget)
        elif guard == "shrink_cap":
            hist = prep.ret[risky].loc[:d].tail(90)
            score = (hist.corr().sum(skipna=False) - 1) * 0.75
            risky_w = budget * cap_row(rw * np.exp(-score), 0.45 / budget)
        elif guard == "corr90":
            hist = prep.ret[risky].loc[:d].tail(90)
            score = hist.corr().sum(skipna=False) - 1
            risky_w = budget * cap_row(rw * np.exp(-score), 0.45 / budget)
        elif guard == "none":
            risky_w = rw
        else:
            raise ValueError(guard)
        if hot_dates is not None and d in hot_dates:
            bond_out = min(0.45, 1.0 - hot_cash)
            cash_out = hot_cash
            rbudget = max(0.0, 1.0 - bond_out - cash_out)
            rsum = float(risky_w.sum())
            if rbudget <= 0 or rsum <= 0:
                risky_out = pd.Series(0.0, index=risky)
            else:
                risky_out = risky_w * rbudget / rsum
            w = {bond: bond_out, **risky_out.to_dict(), "CASH": cash_out}
        else:
            w = {bond: bond_w, **risky_w.to_dict(), "CASH": 0.1}
        rows[d] = w
    return pd.DataFrame(rows).T[[*cols, "CASH"]]


def evaluate(ctx, cfg, tg, preset="guard-4"):
    return run(ctx, tg, preset=preset), None


def main():
    contexts, cfgs, tgs = {}, {}, {}
    preps, hot = {}, {}
    for early in (False, True):
        ctx = load(early)
        contexts[early] = ctx
        cfgs[early] = config_for(ctx, "guard-4")
        tgs[early] = targets_for(ctx, "guard-4")
        preps[early] = Prep(ctx, tgs[early])
        hot[early] = set(trigger_dates(ctx, tgs[early]))
        # validate baseline reconstruction against production and _core
        b = build_targets(preps[early], core="baseline", guard="multi_cap", hot_cash=0.1,
                          hot_dates=hot[early])
        print(TAG[early], "recon guard-4 max diff", float((b - tgs[early]).abs().max().max()))
        c = build_targets(preps[early], core="baseline", guard="multi_cap", hot_cash=0.55,
                          hot_dates=hot[early])
        tg_c = targets_for(ctx, "guard-cash-4")
        print(TAG[early], "recon guard-cash-4 max diff", float((c - tg_c).abs().max().max()))
        # validate adaptive bond via production _core values indirectly: compare with fusion targets
        f = fusion_targets(ctx, guard="multi_cap", hot_cash=0.1)
        print(TAG[early], "core fusion guard-4 max diff", float((b - f.reindex(b.index)).abs().max().max()))

    rows = []

    def record(name, cat, **kwargs):
        r = dict(name=name, cat=cat)
        for early in (False, True):
            tag = "cur" if not early else "early"
            tg = build_targets(preps[early], hot_dates=hot[early], **kwargs)
            try:
                res = run(contexts[early], tg, preset="guard-4")
                m = full_metrics(res, cfgs[early])
            except InvVolError as exc:
                r[f"{tag}_error"] = exc.code
                for k in ("v2", "v3", "cagr", "mdd", "turnover", "sharpe", "underwater", "es1"):
                    r[f"{tag}_{k}"] = np.nan
                continue
            for k in ("v2", "v3", "cagr", "mdd", "turnover", "sharpe", "underwater", "es1"):
                r[f"{tag}_{k}"] = m[k]
        r["sum_v2"] = r.get("cur_v2", np.nan) + r.get("early_v2", np.nan)
        r["sum_v3"] = r.get("cur_v3", np.nan) + r.get("early_v3", np.nan)
        rows.append(r)
        print(f"{name:34s} {cat:20s} cur v2 {r['cur_v2']:.2f} v3 {r['cur_v3']:.2f} cagr {r['cur_cagr']:.2f} "
              f"mdd {r['cur_mdd']:.2f} to {r['cur_turnover']:.0f} | early v2 {r['early_v2']:.2f} "
              f"v3 {r['early_v3']:.2f} cagr {r['early_cagr']:.2f} mdd {r['early_mdd']:.2f} "
              f"to {r['early_turnover']:.0f} | sum {r['sum_v2']:.2f}/{r['sum_v3']:.2f}", flush=True)

    # baselines
    record("guard-4", "baseline", core="baseline", hot_cash=0.1)
    record("guard-cash-4", "baseline", core="baseline", hot_cash=0.55)
    record("guard-cash-shrink", "baseline", core="baseline", guard="shrink_cap", hot_cash=0.55)

    # simple core variations
    for core in ("ivw60", "ivw60_ew24", "ivw60_ew40", "core_ivw60_rev", "baseline_tilt_p1.0_c0.2",
                 "baseline_tilt_p1.25_c0.2", "baseline_tilt_p1.5_c0.3"):
        record(f"cash_{core}", "core", core=core, hot_cash=0.55)
    for core in ("es5_120", "es10_120", "semi60_120"):
        record(f"cash_{core}", "core", core=core, hot_cash=0.55)

    # investable cores
    for kind in ("erc", "minvol", "mdp", "maxdecorr"):
        for window in (60, 120):
            for covn in ("sample", "lw"):
                core = f"core_{kind}_{window}_{covn}"
                record(f"cash_{core}", "core", core=core, hot_cash=0.55)
    for kind in ("hrp",):
        for window in (60, 120):
            for link in ("single", "average", "complete"):
                core = f"core_hrp_{window}_{link}"
                record(f"cash_{core}", "core", core=core, hot_cash=0.55)

    # top core candidates without overlay, and with guard-4 cash 0.1
    top_cores = ["core_erc_60_sample", "core_erc_60_lw", "core_mdp_60_sample", "core_mdp_60_lw",
                 "core_hrp_60_sample", "core_hrp_120_sample", "core_minvol_60_lw",
                 "core_maxdecorr_60_lw", "baseline"]
    for core in top_cores:
        record(f"cash_nooverlay_{core}", "core_noov", core=core, hot_cash=0.55, overlay=False)
        record(f"guard4_{core}", "core_g4", core=core, hot_cash=0.1)

    # covariance estimator variants for bond limit (baseline core)
    for cov_est, lookback in (("sample", 60), ("sample", 120), ("lw", 60), ("oas", 60),
                              ("ewma10", 60), ("ewma20", 60), ("ewma40", 60), ("lw", 120)):
        name = f"cov_{cov_est}_{lookback}"
        record(name, "cov", core="baseline", cov_est=cov_est, cov_lookback=lookback, hot_cash=0.55)
        record(name + "_g4", "cov_g4", core="baseline", cov_est=cov_est, cov_lookback=lookback,
               hot_cash=0.1)

    table = pd.DataFrame(rows).sort_values("sum_v2", ascending=False)
    table.to_csv(OUT / "_frontier2_results.csv", index=False)
    print("\nTOP 30 by sum_v2:")
    cols = ["name", "cat", "cur_v2", "cur_v3", "cur_cagr", "cur_mdd", "cur_turnover",
            "early_v2", "early_v3", "early_cagr", "early_mdd", "early_turnover", "sum_v2", "sum_v3"]
    print(table.head(30)[cols].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
