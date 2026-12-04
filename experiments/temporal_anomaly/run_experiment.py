#!/usr/bin/env python
"""R1 Temporal / NRW anomaly role: model-selection experiment.

Compares Baseline+Z-score, CUSUM, Isolation Forest, rolling STL and two ensembles (k-of-n vote,
Optuna-weighted score fusion). Every model is tuned with Optuna on one set of datagen
seeds and tested on a different set. See docs/EXPERIMENT_TEMPORAL.md.

    pip install -r requirements-experiments.txt
    python experiments/temporal_anomaly/run_experiment.py            # full run
    python experiments/temporal_anomaly/run_experiment.py --quick    # smoke test

Data: each seed is a fresh `python -m datagen build --mode public --days N` written to
experiments/temporal_anomaly/.cache/ (gitignored). data/ is never written.
Labels (data/labels/events.csv per seed) are used ONLY for scoring, never as features.
"""
from __future__ import annotations

import argparse
import itertools
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import optuna
import pandas as pd
from sklearn.ensemble import IsolationForest
from joblib import Parallel, delayed
from sklearn.metrics import average_precision_score
from statsmodels.tsa.seasonal import STL

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from datagen.io import load_for_inference  # noqa: E402

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".cache"
RESULTS = HERE / "results"

BASELINE_EXCLUDE = {"billing_batch", "stale", "estimated", "interpolated"}
MIN_PERIODS = 7          # days of history before any score is produced
TOL_BEFORE, TOL_AFTER = 1, 3   # episode counts as true if it touches [onset-1d, end+3d]
DELAY_HORIZON = 14       # timely credit = max(0, 1 - delay/14)
NOISE_SIGMA = 0.02       # stress test: extra metering noise on consumption
WINDOWS = [14, 21, 28, 42, 56]
GAPS = [0, 3, 7, 14]
STL_WINDOWS = [28, 56]


# --------------------------------------------------------------------------- data
def build_seed(seed: int, days: int) -> Path:
    out = CACHE / f"seed{seed}_d{days}"
    if not (out / "labels" / "events.csv").exists():
        ext = out / "external"
        ext.mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO / "data/external/derived", ext / "derived", dirs_exist_ok=True)
        shutil.copy2(REPO / "data/external/MANIFEST.json", ext / "MANIFEST.json")
        subprocess.run([sys.executable, "-m", "datagen", "--out", str(out), "build",
                        "--seed", str(seed), "--days", str(days), "--mode", "public"],
                       cwd=REPO, check=True, capture_output=True)
    return out


def load_metrics(path: Path, seed: int) -> pd.DataFrame:
    m = load_for_inference("dma_metrics", data_dir=path)   # drops ground_truth_tag
    m["day"] = pd.to_datetime(m.ts.str[:10])
    m = m.sort_values(["dma_id", "ts"]).groupby(["dma_id", "day"], as_index=False).last()
    return pd.DataFrame({
        "seed": seed, "dma_id": m.dma_id, "day": m.day,
        "nf": m.night_flow_kl_h, "cons": m.metered_consumption_kl, "inflow": m.inflow_kl,
        "loss": m.inflow_kl - m.metered_consumption_kl,
        "base_ok": m.data_quality_flags.map(lambda f: not (set(f) & BASELINE_EXCLUDE)),
    })


def load_events(path: Path, seed: int) -> pd.DataFrame:
    ev = pd.read_csv(path / "labels" / "events.csv")
    ev["seed"] = seed
    for c in ("start_ts", "end_ts"):
        ev[c] = pd.to_datetime(ev[c], utc=True).dt.tz_localize(None)
    ev["params"] = ev.params.map(json.loads)
    return ev


class Dataset:
    def __init__(self, name, frames, events):
        df = pd.concat(frames).sort_values(["seed", "dma_id", "day"]).reset_index(drop=True)
        df["key"] = df.seed.astype(str) + "|" + df.dma_id
        self.name, self.df, self._feat = name, df, {}
        self.grp_start = (df.key != df.key.shift()).to_numpy()
        self._label(pd.concat(events))

    def _active(self, rows, start, end):
        days = self.df.day.to_numpy()[rows]
        ov = np.minimum(days + np.timedelta64(1, "D"), np.datetime64(end)) - np.maximum(days, np.datetime64(start))
        return ov >= np.timedelta64(6, "h")

    def _label(self, events):
        df, n = self.df, len(self.df)
        by_key = {k: g.index.to_numpy() for k, g in df.groupby("key")}
        leak, near, bill, heat = (np.zeros(n, bool) for _ in range(4))
        self.events = []
        for e in events.itertuples():
            rows = by_key.get(f"{e.seed}|{e.dma_id}")
            if rows is None:
                continue
            act = rows[self._active(rows, e.start_ts, e.end_ts)]
            if len(act) == 0:
                continue
            if e.type == "physical_leak_onset":
                leak[act] = True
                d = df.day.to_numpy()
                lo, hi = d[act].min(), d[act].max()
                near[rows[(d[rows] >= lo - np.timedelta64(TOL_BEFORE, "D")) &
                          (d[rows] <= hi + np.timedelta64(TOL_AFTER, "D"))]] = True
                frac = e.params.get("peak_frac_of_inflow")
                if frac is None:
                    frac = e.magnitude / df.inflow.iloc[rows].median()
                self.events.append({"event_id": e.event_id, "seed": e.seed, "idx": act,
                                    "peak_frac": float(frac), "shape": e.params.get("shape")})
            elif e.type == "billing_batch_artifact":
                bill[act] = True
                if e.params.get("pre_dip_day") and act[0] - 1 in rows:
                    bill[act[0] - 1] = True
            elif e.type == "heat_demand_surge":
                heat[act] = True
        df["leak"], df["near"], df["bill"], df["heat"] = leak, near, bill & ~leak, heat & ~leak

    def with_noise(self, sigma, seed=0):
        new = object.__new__(Dataset)
        new.__dict__.update(self.__dict__)
        new.df = self.df.copy()
        new._feat = {}
        new.name = self.name + "_noisy"
        rng = np.random.default_rng(seed)
        new.df["cons"] = new.df.cons * np.exp(rng.normal(0, sigma, len(new.df)))
        new.df["loss"] = new.df.inflow - new.df.cons
        return new

    def stl_feats(self, W):
        """Causal rolling STL (period 7): for each day, fit STL on the previous W days only
        (flagged rows forward-filled), forecast today = last trend + seasonal of the same weekday,
        z = (today - forecast) / robust scale of the fit residuals.
        (A first version that put today inside the fit scored F 0.37: STL's trend follows the
        window endpoint and absorbs a leak step. See docs/EXPERIMENT_TEMPORAL.md.)"""
        if ("stl", W) in self._feat:
            return self._feat[("stl", W)]
        df = self.df
        groups = [g.index.to_numpy() for _, g in df.groupby("key", sort=False)]
        res = Parallel(n_jobs=-1)(delayed(_stl_group)(
            df.nf.to_numpy()[ix], df.loss.to_numpy()[ix], df.inflow.to_numpy()[ix],
            df.base_ok.to_numpy()[ix], W) for ix in groups)
        z_nf, z_loss = np.full(len(df), np.nan), np.full(len(df), np.nan)
        for ix, (a, b) in zip(groups, res):
            z_nf[ix], z_loss[ix] = a, b
        F = pd.DataFrame({"z_nf": z_nf, "z_loss": np.where(np.isnan(z_loss), z_nf, z_loss)}, index=df.index)
        self._feat[("stl", W)] = F
        return F

    def feats(self, W, gap):
        """Causal features: trailing median / IQR over W days, skipping the last `gap` days
        and flagged rows (billing, stale, estimated, interpolated)."""
        if (W, gap) in self._feat:
            return self._feat[(W, gap)]
        df, key = self.df, self.df.key
        stat = {}
        for col in ("nf", "loss", "cons", "inflow"):
            sh = df[col].where(df.base_ok).groupby(key).shift(1 + gap)
            r = sh.groupby(key).rolling(W, min_periods=MIN_PERIODS)
            for q in (0.25, 0.5, 0.75):
                stat[(col, q)] = r.quantile(q).droplevel(0).reindex(df.index)
        def z(col, floor):
            med = stat[(col, 0.5)]
            scale = np.maximum((stat[(col, 0.75)] - stat[(col, 0.25)]) / 1.349, floor)
            return (df[col] - med) / scale, med
        inflow_med = stat[("inflow", 0.5)]
        z_nf, nf_med = z("nf", 0.01 * stat[("nf", 0.5)])
        z_loss, loss_med = z("loss", 0.005 * inflow_med)
        z_cons, cons_med = z("cons", 0.01 * stat[("cons", 0.5)])
        F = pd.DataFrame({
            "z_nf": z_nf, "z_loss": z_loss.fillna(z_nf), "z_cons": z_cons,
            "nf_pct": df.nf / nf_med - 1,
            "loss_share": ((df.loss - loss_med) / inflow_med).fillna(df.nf / nf_med - 1),
            "cons_pct": df.cons / cons_med - 1,
            "valid": nf_med.notna(),
        })
        F["z_nf3"] = F.z_nf.groupby(key).transform(lambda s: s.rolling(3, min_periods=1).mean())
        F["z_loss3"] = F.z_loss.groupby(key).transform(lambda s: s.rolling(3, min_periods=1).mean())
        self._feat[(W, gap)] = F
        return F


# --------------------------------------------------------------------------- helpers
def _stl_z(x, base_ok, W, floor_ref):
    hist = pd.Series(np.where(base_ok, x, np.nan)).ffill().to_numpy()
    z = np.full(len(x), np.nan)
    for t in range(14, len(x)):
        win = hist[max(0, t - W):t]          # history only: today is NOT in the fit
        if np.isnan(x[t]) or np.isnan(win).any():
            continue
        fit = STL(win, period=7, robust=False).fit()
        pred = fit.trend[-1] + fit.seasonal[-7]   # one-step forecast: last trend + same weekday
        q75, q25 = np.percentile(fit.resid, [75, 25])
        z[t] = (x[t] - pred) / max((q75 - q25) / 1.349, floor_ref[t])
    return z


def _stl_group(nf, loss, inflow, base_ok, W):
    nf_floor = 0.01 * pd.Series(nf).rolling(W, min_periods=1).median().to_numpy()
    loss_floor = 0.005 * pd.Series(inflow).rolling(W, min_periods=1).median().to_numpy()
    return _stl_z(nf, base_ok, W, nf_floor), _stl_z(loss, base_ok, W, loss_floor)



def combine(a, b, how):
    return {"nf": a, "loss": b, "max": np.fmax(a, b), "mean": (a + b) / 2, "min": np.fmin(a, b)}[how]


def persist(raw, grp_start, p):
    raw = np.nan_to_num(np.asarray(raw, float)) > 0
    if p <= 1:
        return raw
    run, c = np.zeros(len(raw), int), 0
    for i in range(len(raw)):
        c = (1 if raw[i] else 0) if grp_start[i] else (c + 1 if raw[i] else 0)
        run[i] = c
    return run >= p


# --------------------------------------------------------------------------- detectors
class ZScore:
    name = "zscore"

    @staticmethod
    def space(t):
        return dict(W=t.suggest_categorical("W", WINDOWS),
                    combine=t.suggest_categorical("combine", ["nf", "loss", "max", "mean", "min"]),
                    k=t.suggest_float("k", 1.5, 10.0), min_eff=t.suggest_float("min_eff", 0.0, 0.10),
                    persist=t.suggest_int("persist", 1, 3))

    def __init__(self, **p):
        self.p = p

    def fit(self, ds):
        return self

    def run(self, ds):
        p, F = self.p, ds.feats(self.p["W"], 0)
        s = combine(F.z_nf, F.z_loss, p["combine"]).to_numpy()
        eff = combine(F.nf_pct, F.loss_share, p["combine"]).to_numpy()
        alarm = persist((s >= p["k"]) & (eff >= p["min_eff"]), ds.grp_start, p["persist"])
        return np.nan_to_num(s, nan=0.0), alarm, np.nan_to_num(s / p["k"])


class STLDetector:
    name = "stl"

    @staticmethod
    def space(t):
        return dict(W=t.suggest_categorical("W", STL_WINDOWS),
                    combine=t.suggest_categorical("combine", ["nf", "loss", "max", "mean", "min"]),
                    k=t.suggest_float("k", 1.5, 10.0), persist=t.suggest_int("persist", 1, 3))

    def __init__(self, **p):
        self.p = p

    def fit(self, ds):
        return self

    def run(self, ds):
        p, F = self.p, ds.stl_feats(self.p["W"])
        s = combine(F.z_nf, F.z_loss, p["combine"]).to_numpy()
        alarm = persist(s >= p["k"], ds.grp_start, p["persist"])
        return np.nan_to_num(s, nan=0.0), alarm, np.nan_to_num(s / p["k"])


class Cusum:
    name = "cusum"

    @staticmethod
    def space(t):
        return dict(W=t.suggest_categorical("W", WINDOWS), gap=t.suggest_categorical("gap", GAPS),
                    combine=t.suggest_categorical("combine", ["nf", "loss", "max", "mean", "min"]),
                    k=t.suggest_float("k", 0.0, 2.0), h=t.suggest_float("h", 1.0, 25.0),
                    zclip=t.suggest_float("zclip", 3.0, 10.0))

    def __init__(self, **p):
        self.p = p

    def fit(self, ds):
        return self

    def run(self, ds):
        p, F = self.p, ds.feats(self.p["W"], self.p["gap"])
        z = np.clip(np.nan_to_num(combine(F.z_nf, F.z_loss, p["combine"]).to_numpy()), -p["zclip"], p["zclip"])
        S, s, g, k = np.zeros(len(z)), 0.0, ds.grp_start, p["k"]
        for i in range(len(z)):
            s = max(0.0, (0.0 if g[i] else s) + z[i] - k)
            S[i] = s
        return S, S >= p["h"], S / p["h"]


class IForest:
    name = "iforest"
    LEAK = ["z_nf", "z_loss", "z_nf3", "z_loss3", "nf_pct", "loss_share"]
    DEMAND = ["z_cons", "cons_pct"]

    @staticmethod
    def space(t):
        return dict(W=t.suggest_categorical("W", WINDOWS), gap=t.suggest_categorical("gap", GAPS),
                    n_estimators=t.suggest_int("n_estimators", 50, 300, step=50),
                    max_samples=t.suggest_categorical("max_samples", [128, 256, 512]),
                    max_features=t.suggest_float("max_features", 0.5, 1.0),
                    features=t.suggest_categorical("features", ["leak", "all"]),
                    directional=t.suggest_categorical("directional", [True, False]),
                    q=t.suggest_float("q", 0.85, 0.995), persist=t.suggest_int("persist", 1, 3))

    def __init__(self, **p):
        self.p = p

    def _X(self, ds):
        F = ds.feats(self.p["W"], self.p["gap"])
        X = F[self.LEAK].fillna(0.0).to_numpy()
        if self.p["directional"]:
            X = np.maximum(X, 0.0)      # only increases in flow / loss count as unusual
        if self.p["features"] == "all":
            X = np.hstack([X, F[self.DEMAND].fillna(0.0).to_numpy()])
        return X, F.valid.to_numpy()

    def fit(self, ds):
        """Unsupervised: fit on the tuning seeds' features, labels are not used."""
        X, valid = self._X(ds)
        X = X[valid]
        if len(X) > 20000:
            X = X[np.random.default_rng(0).choice(len(X), 20000, replace=False)]
        self.m = IsolationForest(n_estimators=self.p["n_estimators"], max_samples=self.p["max_samples"],
                                 max_features=self.p["max_features"], random_state=0, n_jobs=-1).fit(X)
        self.thr = np.quantile(-self.m.score_samples(X), self.p["q"])
        return self

    def run(self, ds):
        X, valid = self._X(ds)
        s = np.where(valid, -self.m.score_samples(X), 0.0)
        return s, persist(s >= self.thr, ds.grp_start, self.p["persist"]), s / self.thr


class Vote:
    """k-of-n vote over frozen, tuned base detectors."""
    def __init__(self, members, kmin, base_out):
        self.members, self.kmin, self.base_out = members, kmin, base_out
        self.name = f"vote_{kmin}of{len(members)}[{'+'.join(members)}]"

    def run(self, ds):
        outs = [self.base_out[(m, ds.name)] for m in self.members]
        votes = np.sum([o[1] for o in outs], axis=0)
        ratio = np.mean([np.clip(o[2], 0, 4) for o in outs], axis=0)
        return votes + 0.01 * ratio, votes >= self.kmin, ratio


class Weighted:
    """Optuna-weighted fusion of threshold-normalised scores (score / own threshold)."""
    name = "weighted_fusion"
    MEMBERS = ["zscore", "cusum", "iforest", "stl"]

    @staticmethod
    def space(t):
        p = {f"w_{m}": t.suggest_float(f"w_{m}", 0.0, 1.0) for m in Weighted.MEMBERS}
        p.update(tau=t.suggest_float("tau", 0.3, 2.0), persist=t.suggest_int("persist", 1, 3))
        return p

    def __init__(self, base_out, **p):
        self.p, self.base_out = p, base_out

    def run(self, ds):
        w = np.array([self.p[f"w_{m}"] for m in self.MEMBERS])
        r = np.array([np.clip(self.base_out[(m, ds.name)][2], 0, 4) for m in self.MEMBERS])
        fused = (w[:, None] * r).sum(0) / max(w.sum(), 1e-9)
        return fused, persist(fused >= self.p["tau"], ds.grp_start, self.p["persist"]), fused


# --------------------------------------------------------------------------- metrics
def evaluate(ds, score, alarm, mask=None):
    df = ds.df
    mask = np.ones(len(df), bool) if mask is None else mask
    a = np.asarray(alarm, bool)
    prev = np.r_[False, a[:-1]]
    start = a & (ds.grp_start | ~prev)
    ep = np.cumsum(start)
    eps = pd.DataFrame({"ep": ep[a], "near": df.near.to_numpy()[a], "first": np.flatnonzero(a)})
    eps = eps.groupby("ep").agg(near=("near", "any"), first=("first", "min"))
    eps = eps[mask[eps["first"].to_numpy()]]
    n_ep, tp_ep = len(eps), int(eps.near.sum())

    evs = [e for e in ds.events if mask[e["idx"][0]]]
    det, credit, delays, bands = [], [], [], {"small(<3%)": [], "medium(3-8%)": [], "large(>=8%)": []}
    for e in evs:
        hits = np.flatnonzero(a[e["idx"]])
        d = bool(len(hits))
        det.append(d)
        if d:
            delays.append(int(hits[0]))
        credit.append(max(0.0, 1 - hits[0] / DELAY_HORIZON) if d else 0.0)
        b = "small(<3%)" if e["peak_frac"] < 0.03 else "medium(3-8%)" if e["peak_frac"] < 0.08 else "large(>=8%)"
        bands[b].append(d)

    prec = tp_ep / n_ep if n_ep else 0.0
    tr = float(np.mean(credit)) if credit else 0.0
    f = 2 * prec * tr / (prec + tr) if prec + tr else 0.0
    neg = mask & ~df.leak.to_numpy()
    y = df.leak.to_numpy()[mask]
    return {
        "objective_F": round(f, 4), "precision": round(prec, 4),
        "recall": round(float(np.mean(det)) if det else 0.0, 4), "timely_recall": round(tr, 4),
        "median_delay_d": float(np.median(delays)) if delays else None,
        "false_alarms_per_dma_month": round((n_ep - tp_ep) / (mask.sum() / 30), 3),
        "billing_day_alarm_rate": round(float(a[neg & df.bill.to_numpy()].mean()) if (neg & df.bill.to_numpy()).any() else 0.0, 4),
        "heat_day_alarm_rate": round(float(a[neg & df.heat.to_numpy()].mean()) if (neg & df.heat.to_numpy()).any() else 0.0, 4),
        "pr_auc": round(float(average_precision_score(y, np.nan_to_num(score)[mask])), 4) if y.any() else None,
        "n_events": len(evs), "n_episodes": n_ep,
        **{f"recall_{k}": (round(float(np.mean(v)), 3) if v else None) for k, v in bands.items()},
    }


# --------------------------------------------------------------------------- main
def run_study(name, factory, space, ds, trials, seed):
    def obj(t):
        p = space(t)
        det = factory(p)
        s, a, _ = det.run(ds)
        m = evaluate(ds, s, a)
        for k in ("precision", "timely_recall", "false_alarms_per_dma_month"):
            t.set_user_attr(k, m[k])
        return m["objective_F"]
    study = optuna.create_study(direction="maximize", study_name=name,
                                sampler=optuna.samplers.TPESampler(seed=seed))
    study.optimize(obj, n_trials=trials)
    study.trials_dataframe().to_csv(RESULTS / f"optuna_trials_{name}.csv", index=False)
    print(f"  {name}: best tune F={study.best_value:.4f} params={study.best_params}", flush=True)
    return study.best_params


def canonical_seed42():
    """The committed data/ build (seed 42, 90 days) + its holdout split from splits.json."""
    path = REPO / "data"
    ds = Dataset("seed42", [load_metrics(path, 42)], [load_events(path, 42)])
    splits = json.loads((path / "labels" / "splits.json").read_text())["metrics"]
    mask = np.zeros(len(ds.df), bool)
    for dma, r in splits.items():
        lo, hi = pd.Timestamp(r["holdout"][0][:10]), pd.Timestamp(r["holdout"][1][:10])
        mask |= ((ds.df.dma_id == dma) & (ds.df.day >= lo) & (ds.df.day <= hi)).to_numpy()
    return ds, mask


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tune-seeds", type=int, default=30)
    ap.add_argument("--test-seeds", type=int, default=30)
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--trials", type=int, default=60)
    ap.add_argument("--quick", action="store_true", help="4+4 seeds, 8 trials")
    a = ap.parse_args()
    if a.quick:
        a.tune_seeds, a.test_seeds, a.trials = 4, 4, 8
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    RESULTS.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    tune_seeds = list(range(1001, 1001 + a.tune_seeds))
    test_seeds = list(range(2001, 2001 + a.test_seeds))
    print(f"building {len(tune_seeds) + len(test_seeds)} datagen seeds ({a.days} days) ...", flush=True)
    def make(name, seeds):
        paths = [(s, build_seed(s, a.days)) for s in seeds]
        return Dataset(name, [load_metrics(p, s) for s, p in paths], [load_events(p, s) for s, p in paths])
    tune_ds, test_ds = make("tune", tune_seeds), make("test", test_seeds)
    noisy_ds = test_ds.with_noise(NOISE_SIGMA)
    s42, s42_mask = canonical_seed42()
    evals = [(test_ds, None), (noisy_ds, None), (s42, None), (s42, s42_mask)]
    seg_names = ["test", "test_noisy", "seed42_all", "seed42_holdout"]
    print(f"  tune: {len(tune_ds.events)} leaks / {len(tune_ds.df)} DMA-days; "
          f"test: {len(test_ds.events)} leaks / {len(test_ds.df)} DMA-days", flush=True)

    # 1) base detectors
    best, fitted, base_out = {}, {}, {}
    for cls in (ZScore, Cusum, IForest, STLDetector):
        print(f"tuning {cls.name} ({a.trials} trials) ...", flush=True)
        best[cls.name] = run_study(cls.name, lambda p, c=cls: c(**p).fit(tune_ds), cls.space,
                                   tune_ds, a.trials, seed=7)
        fitted[cls.name] = cls(**best[cls.name]).fit(tune_ds)
        for ds in (tune_ds, test_ds, noisy_ds, s42):
            base_out[(cls.name, ds.name)] = fitted[cls.name].run(ds)

    # 2) ensembles on frozen base detectors
    print("ensembles ...", flush=True)
    votes = []
    for n in range(2, len(Weighted.MEMBERS) + 1):
        for members in itertools.combinations(Weighted.MEMBERS, n):
            for k in range(1, n + 1):
                votes.append(Vote(list(members), k, base_out))
    vote_scores = {v.name: evaluate(tune_ds, *v.run(tune_ds)[:2])["objective_F"] for v in votes}
    best_vote = max(votes, key=lambda v: vote_scores[v.name])
    print(f"  vote: best on tune = {best_vote.name} F={vote_scores[best_vote.name]:.4f}", flush=True)
    best["weighted_fusion"] = run_study("weighted_fusion", lambda p: Weighted(base_out, **p), Weighted.space,
                                        tune_ds, a.trials, seed=7)
    best["vote"] = {"members": best_vote.members, "kmin": best_vote.kmin, "tune_F_all_variants": vote_scores}

    models = {n: fitted[n] for n in fitted}
    models[best_vote.name] = best_vote
    models["weighted_fusion"] = Weighted(base_out, **best["weighted_fusion"])

    # 3) evaluation
    rows = []
    for mname, det in models.items():
        for seg, (ds, mask) in zip(["tune"] + seg_names, [(tune_ds, None)] + evals):
            s, al, _ = det.run(ds)
            rows.append({"model": mname, "segment": seg, **evaluate(ds, s, al, mask)})
    board = pd.DataFrame(rows)
    board.to_csv(RESULTS / "leaderboard.csv", index=False)

    cols = ["model", "objective_F", "precision", "recall", "timely_recall", "median_delay_d",
            "false_alarms_per_dma_month", "billing_day_alarm_rate", "heat_day_alarm_rate", "pr_auc",
            "recall_small(<3%)", "recall_medium(3-8%)", "recall_large(>=8%)", "n_events"]
    md = [f"# Temporal anomaly experiment: leaderboard\n\nGenerated by `run_experiment.py` "
          f"({len(tune_seeds)} tune seeds, {len(test_seeds)} test seeds, {a.days} days, {a.trials} Optuna trials).\n"]
    for seg in ["test", "test_noisy", "seed42_all", "seed42_holdout", "tune"]:
        t = board[board.segment == seg][cols].sort_values("objective_F", ascending=False)
        md.append(f"\n## {seg}\n\n" + t.to_markdown(index=False))
    (RESULTS / "leaderboard.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (RESULTS / "best_params.json").write_text(json.dumps(best, indent=2, default=str), encoding="utf-8")
    meta = {"tune_seeds": [tune_seeds[0], tune_seeds[-1]], "test_seeds": [test_seeds[0], test_seeds[-1]],
            "days": a.days, "trials": a.trials, "noise_sigma": NOISE_SIGMA,
            "tune_leaks": len(tune_ds.events), "test_leaks": len(test_ds.events),
            "tune_dma_days": len(tune_ds.df), "test_dma_days": len(test_ds.df),
            "runtime_s": round(time.time() - t0, 1), "optuna": optuna.__version__}
    (RESULTS / "run_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(board[board.segment == "test"][cols[:8]].sort_values("objective_F", ascending=False).to_string(index=False))
    print(f"done in {meta['runtime_s']} s -> {RESULTS}")


if __name__ == "__main__":
    main()
