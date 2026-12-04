#!/usr/bin/env python
"""R2 Hydraulic / stress role: model-selection experiment.

Compares the current rule (hydraulic.py: severity-decay pressure + work-order type x age,
weights tuned), logistic regression, gradient boosting (sklearn HistGradientBoosting and
LightGBM) and two
ensembles (k-of-n vote, Optuna-weighted fusion). Same seeds, labels and event-level metrics as
experiments/temporal_anomaly (imported from there). See docs/EXPERIMENT_HYDRAULIC.md.

    python experiments/hydraulic_stress/run_experiment.py            # full run
    python experiments/hydraulic_stress/run_experiment.py --quick    # smoke test

Inputs per DMA-day (as of the end of the day, causal): pressure events and work orders from
load_for_inference(); the metric row only provides the DMA-day grid and the stale flag.
Labels (labels/events.csv) are used only as training targets and for scoring.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import optuna
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "temporal_anomaly"))
import run_experiment as T  # noqa: E402  (shared data builder, Dataset, evaluate, Vote)
from datagen.io import load_for_inference  # noqa: E402

RESULTS = HERE / "results"
SEV = {"low": 0.3, "medium": 0.6, "high": 1.0}
HALF_LIVES = [6, 12, 24, 48, 72]
DROP_SHARE = 0.5      # stress test: share of pressure events lost (late / missing ingest)
N_FOLDS = 3

FEATS = ["p_open", "p_dec12", "p_dec48", "n_ev_1d", "n_ev_3d", "n_ev_7d", "n_hi_7d", "min_rel_p_3d",
         "evening_share_7d", "days_since_event", "wo_leak_age", "wo_survey_age", "wo_audit_age",
         "wo_icr_age", "wo_leak_open", "wo_high_open", "wo_repaired_3d", "wo_noleak_7d", "feed_stale"]


# --------------------------------------------------------------------------- features
def hours(s):
    return pd.to_datetime(s.replace("", None), utc=True).dt.tz_localize(None)


def load_side(path, seed, drop_share=0.0, rng=None):
    pe = load_for_inference("pressure_events", data_dir=path)
    if drop_share and rng is not None:
        pe = pe[rng.random(len(pe)) >= drop_share]
    pe = pd.DataFrame({"dma_id": pe.dma_id, "start": hours(pe.ts_start), "end": hours(pe.ts_end),
                       "sev": pe.severity.map(SEV).fillna(0.3), "kpa": pe.pressure_kpa})
    wo = load_for_inference("work_orders", data_dir=path)
    wo = pd.DataFrame({"dma_id": wo.dma_id, "type": wo["type"], "opened": hours(wo.opened_at),
                       "closed": hours(wo.closed_at), "prio": wo.priority_hint,
                       "res": wo.resolution_code})
    m = load_for_inference("dma_metrics", data_dir=path)
    m["day"] = pd.to_datetime(m.ts.str[:10])
    stale = m.groupby(["dma_id", "day"]).data_quality_flags.last().map(lambda f: "stale" in f)
    return seed, pe, wo, stale


def hydraulic_features(ds, sides):
    """One row per ds.df row. As-of time = end of the day (day + 24 h)."""
    out = pd.DataFrame(0.0, index=ds.df.index, columns=list(dict.fromkeys(FEATS + [f"p_dec{h}" for h in HALF_LIVES])))
    side = {s[0]: s[1:] for s in sides}
    for (seed, dma), g in ds.df.groupby(["seed", "dma_id"]):
        pe, wo, stale = side[seed]
        T_ = (g.day + pd.Timedelta(days=1)).to_numpy()[:, None]          # (days, 1)
        e = pe[pe.dma_id == dma]
        if len(e):
            st, en = e.start.to_numpy()[None, :], e.end.to_numpy()[None, :]
            started = st <= T_
            open_ = started & (pd.isna(en) | (en > T_))
            ended = started & ~open_
            sev = e.sev.to_numpy()[None, :]
            age_h = np.where(ended, (T_ - np.where(pd.isna(en), T_, en)) / np.timedelta64(1, "h"), np.inf)
            out.loc[g.index, "p_open"] = np.where(open_, sev, 0).max(1)
            for hl in set(HALF_LIVES) | {12, 48}:
                out.loc[g.index, f"p_dec{hl}"] = np.maximum(
                    np.where(open_, sev, 0), np.where(ended, sev * 0.5 ** (age_h / hl), 0)).max(1)
            since_h = np.where(started, (T_ - st) / np.timedelta64(1, "h"), np.inf)
            for k in (1, 3, 7):
                out.loc[g.index, f"n_ev_{k}d"] = (since_h <= 24 * k).sum(1)
            in7 = since_h <= 24 * 7
            out.loc[g.index, "n_hi_7d"] = (in7 & (sev >= 0.6)).sum(1)
            # pressure relative to the median of this DMA's earlier event pressures
            kpa = e.kpa.to_numpy()[None, :]
            ref = np.array([np.nanmedian(np.where(started[i], kpa[0], np.nan)) if started[i].any() else np.nan
                            for i in range(len(g))])
            rel = np.where(since_h <= 72, kpa / ref[:, None], np.inf)
            out.loc[g.index, "min_rel_p_3d"] = np.nan_to_num(np.where(np.isinf(rel), 1.5, rel).min(1), nan=1.5)
            eve = ((e.start.dt.hour >= 12) & (e.start.dt.hour <= 17)).to_numpy()[None, :]
            n7 = in7.sum(1)
            out.loc[g.index, "evening_share_7d"] = np.where(n7 > 0, (in7 & eve).sum(1) / np.maximum(n7, 1), 0.5)
            out.loc[g.index, "days_since_event"] = np.minimum(np.nan_to_num(since_h.min(1) / 24, posinf=30), 30)
        else:
            out.loc[g.index, "min_rel_p_3d"] = 1.5
            out.loc[g.index, "evening_share_7d"] = 0.5
            out.loc[g.index, "days_since_event"] = 30
        w = wo[wo.dma_id == dma]
        if len(w):
            op, cl = w.opened.to_numpy()[None, :], w.closed.to_numpy()[None, :]
            is_open = (op <= T_) & (pd.isna(cl) | (cl > T_))
            age_d = np.where(is_open, (T_ - op) / np.timedelta64(1, "D"), 0)
            for t, col in (("suspected_leak", "wo_leak_age"), ("pressure_survey", "wo_survey_age"),
                           ("meter_audit", "wo_audit_age"), ("illegal_connection_review", "wo_icr_age")):
                mask = (w["type"] == t).to_numpy()[None, :]
                out.loc[g.index, col] = np.where(mask, age_d, 0).max(1)
            out.loc[g.index, "wo_leak_open"] = (is_open & (w["type"] == "suspected_leak").to_numpy()[None, :]).any(1).astype(float)
            out.loc[g.index, "wo_high_open"] = (is_open & (w.prio == "high").to_numpy()[None, :]).any(1).astype(float)
            closed_ago = np.where(~pd.isna(cl) & (cl <= T_), (T_ - np.where(pd.isna(cl), T_, cl)) / np.timedelta64(1, "D"), np.inf)
            out.loc[g.index, "wo_repaired_3d"] = ((closed_ago <= 3) & (w.res == "leak_repaired").to_numpy()[None, :]).any(1).astype(float)
            out.loc[g.index, "wo_noleak_7d"] = ((closed_ago <= 7) & w.res.isin(["no_leak_found"]).to_numpy()[None, :]).any(1).astype(float)
        out.loc[g.index, "feed_stale"] = stale.reindex(pd.MultiIndex.from_arrays(
            [[dma] * len(g), g.day])).fillna(False).to_numpy().astype(float)
    return out.astype(float)


def with_feats(name, seeds, days, drop_share=0.0):
    paths = [(s, T.build_seed(s, days)) for s in seeds]
    ds = T.Dataset(name, [T.load_metrics(p, s) for s, p in paths], [T.load_events(p, s) for s, p in paths])
    rng = np.random.default_rng(0)
    ds.H = hydraulic_features(ds, [load_side(p, s, drop_share, rng) for s, p in paths])
    return ds


# --------------------------------------------------------------------------- models
class Rule:
    """hydraulic.py formula, vectorised: wp * pressure + (1 - wp) * work-order stress."""
    name = "rule"

    @staticmethod
    def space(t):
        return dict(wp=t.suggest_float("wp", 0.0, 1.0), hl=t.suggest_categorical("hl", HALF_LIVES),
                    full_age=t.suggest_float("full_age", 2.0, 21.0),
                    w_survey=t.suggest_float("w_survey", 0.0, 1.0), w_audit=t.suggest_float("w_audit", 0.0, 1.0),
                    w_icr=t.suggest_float("w_icr", 0.0, 1.0), tau=t.suggest_float("tau", 0.05, 0.9),
                    persist=t.suggest_int("persist", 1, 3))

    def __init__(self, **p):
        self.p = p

    def fit(self, ds):
        return self

    def score(self, ds):
        p, H = self.p, ds.H
        wo = np.max([w * np.clip(H[c] / p["full_age"], 0, 1) for w, c in
                     ((1.0, "wo_leak_age"), (p["w_survey"], "wo_survey_age"),
                      (p["w_audit"], "wo_audit_age"), (p["w_icr"], "wo_icr_age"))], axis=0)
        return (p["wp"] * H[f"p_dec{p['hl']}"] + (1 - p["wp"]) * wo).to_numpy()

    def run(self, ds, scores=None):
        s = self.score(ds) if scores is None else scores
        return s, T.persist(s >= self.p["tau"], ds.grp_start, self.p["persist"]), s / self.p["tau"]


class Learned:
    """Supervised day classifier; alarm = P(leak) >= tau for `persist` days."""
    def __init__(self, **p):
        self.p = p

    def fit(self, ds, rows=None):
        rows = np.arange(len(ds.df)) if rows is None else rows
        self.m = self.make().fit(ds.H[FEATS].to_numpy()[rows], ds.df.leak.to_numpy()[rows])
        return self

    def score(self, ds, rows=None):
        X = ds.H[FEATS].to_numpy()
        return self.m.predict_proba(X if rows is None else X[rows])[:, 1]

    def run(self, ds, scores=None):
        s = self.score(ds) if scores is None else scores
        return s, T.persist(s >= self.p["tau"], ds.grp_start, self.p["persist"]), s / self.p["tau"]

    def oof(self, ds):
        """Out-of-fold scores on the tuning set: folds are whole seeds."""
        seeds = ds.df.seed.to_numpy()
        uniq = np.unique(seeds)
        s = np.zeros(len(seeds))
        for k in range(N_FOLDS):
            hold = np.isin(seeds, uniq[k::N_FOLDS])
            self.fit(ds, np.flatnonzero(~hold))
            s[hold] = self.score(ds, np.flatnonzero(hold))
        return s


class LogReg(Learned):
    name = "logreg"

    @staticmethod
    def space(t):
        return dict(C=t.suggest_float("C", 1e-3, 10.0, log=True),
                    balanced=t.suggest_categorical("balanced", [True, False]),
                    tau=t.suggest_float("tau", 0.05, 0.95), persist=t.suggest_int("persist", 1, 3))

    def make(self):
        return make_pipeline(StandardScaler(), LogisticRegression(
            C=self.p["C"], class_weight="balanced" if self.p["balanced"] else None, max_iter=2000))


class GBoost(Learned):
    name = "gboost"

    @staticmethod
    def space(t):
        return dict(lr=t.suggest_float("lr", 0.02, 0.3, log=True), depth=t.suggest_int("depth", 2, 8),
                    iters=t.suggest_int("iters", 50, 400, step=50), leaf=t.suggest_int("leaf", 10, 200, log=True),
                    l2=t.suggest_float("l2", 1e-3, 10.0, log=True),
                    balanced=t.suggest_categorical("balanced", [True, False]),
                    tau=t.suggest_float("tau", 0.05, 0.95), persist=t.suggest_int("persist", 1, 3))

    def make(self):
        p = self.p
        return HistGradientBoostingClassifier(
            learning_rate=p["lr"], max_depth=p["depth"], max_iter=p["iters"], min_samples_leaf=p["leaf"],
            l2_regularization=p["l2"], class_weight="balanced" if p["balanced"] else None, random_state=0)


class LGBM(Learned):
    name = "lightgbm"

    @staticmethod
    def space(t):
        return dict(lr=t.suggest_float("lr", 0.02, 0.3, log=True),
                    leaves=t.suggest_int("leaves", 4, 64, log=True),
                    iters=t.suggest_int("iters", 50, 400, step=50),
                    min_child=t.suggest_int("min_child", 10, 200, log=True),
                    subsample=t.suggest_float("subsample", 0.5, 1.0),
                    colsample=t.suggest_float("colsample", 0.5, 1.0),
                    l2=t.suggest_float("l2", 1e-3, 10.0, log=True),
                    balanced=t.suggest_categorical("balanced", [True, False]),
                    tau=t.suggest_float("tau", 0.05, 0.95), persist=t.suggest_int("persist", 1, 3))

    def make(self):
        p = self.p
        return lgb.LGBMClassifier(
            learning_rate=p["lr"], num_leaves=p["leaves"], n_estimators=p["iters"],
            min_child_samples=p["min_child"], subsample=p["subsample"], subsample_freq=1,
            colsample_bytree=p["colsample"], reg_lambda=p["l2"],
            class_weight="balanced" if p["balanced"] else None, random_state=0, verbose=-1, n_jobs=-1)


class Weighted:
    name = "weighted_fusion"
    MEMBERS = ["rule", "logreg", "gboost", "lightgbm"]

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
        return fused, T.persist(fused >= self.p["tau"], ds.grp_start, self.p["persist"]), fused


# --------------------------------------------------------------------------- tuning
# Learned models: the score depends only on the model hyper-parameters, so each trial computes
# out-of-fold scores once, then tau / persist are applied to them.
def study(name, objective, trials):
    st = optuna.create_study(direction="maximize", study_name=name, sampler=optuna.samplers.TPESampler(seed=7))
    st.optimize(objective, n_trials=trials)
    st.trials_dataframe().to_csv(RESULTS / f"optuna_trials_{name}.csv", index=False)
    print(f"  {name}: best tune F={st.best_value:.4f} params={st.best_params}", flush=True)
    return st.best_params


def objective_for(cls, ds):
    def obj(t):
        p = cls.space(t)
        m = cls(**p)
        s = m.oof(ds) if isinstance(m, Learned) else None
        sc, al, _ = m.run(ds, s)
        r = T.evaluate(ds, sc, al)
        for k in ("precision", "timely_recall", "false_alarms_per_dma_month"):
            t.set_user_attr(k, r[k])
        return r["objective_F"]
    return obj


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tune-seeds", type=int, default=30)
    ap.add_argument("--test-seeds", type=int, default=30)
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--trials", type=int, default=60)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    if a.quick:
        a.tune_seeds, a.test_seeds, a.trials = 4, 4, 8
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    RESULTS.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    tune_seeds = list(range(1001, 1001 + a.tune_seeds))
    test_seeds = list(range(2001, 2001 + a.test_seeds))
    print("building features ...", flush=True)
    tune_ds = with_feats("tune", tune_seeds, a.days)
    test_ds = with_feats("test", test_seeds, a.days)
    drop_ds = with_feats("test_drop", test_seeds, a.days, drop_share=DROP_SHARE)
    s42, s42_mask = T.canonical_seed42()
    s42.H = hydraulic_features(s42, [load_side(T.REPO / "data", 42)])
    print(f"  tune: {len(tune_ds.events)} leaks / {len(tune_ds.df)} DMA-days; "
          f"test: {len(test_ds.events)} leaks", flush=True)

    best, fitted, base_out = {}, {}, {}
    for cls in (Rule, LogReg, GBoost, LGBM):
        print(f"tuning {cls.name} ({a.trials} trials) ...", flush=True)
        best[cls.name] = study(cls.name, objective_for(cls, tune_ds), a.trials)
        m = cls(**best[cls.name])
        # tune-set outputs for the ensembles: out-of-fold for learned models (no in-sample scores)
        tune_scores = m.oof(tune_ds) if isinstance(m, Learned) else None
        base_out[(cls.name, "tune")] = m.run(tune_ds, tune_scores)
        fitted[cls.name] = m.fit(tune_ds)
        for ds in (test_ds, drop_ds, s42):
            base_out[(cls.name, ds.name)] = fitted[cls.name].run(ds)

    print("ensembles ...", flush=True)
    votes = [T.Vote(list(ms), k, base_out) for n in range(2, len(Weighted.MEMBERS) + 1)
             for ms in itertools.combinations(Weighted.MEMBERS, n) for k in range(1, n + 1)]
    vote_F = {v.name: T.evaluate(tune_ds, *v.run(tune_ds)[:2])["objective_F"] for v in votes}
    best_vote = max(votes, key=lambda v: vote_F[v.name])
    print(f"  vote: best on tune = {best_vote.name} F={vote_F[best_vote.name]:.4f}", flush=True)

    def wobj(t):
        sc, al, _ = Weighted(base_out, **Weighted.space(t)).run(tune_ds)
        return T.evaluate(tune_ds, sc, al)["objective_F"]
    best["weighted_fusion"] = study("weighted_fusion", wobj, a.trials)
    best["vote"] = {"members": best_vote.members, "kmin": best_vote.kmin, "tune_F_all_variants": vote_F}
    lr = fitted["logreg"].m[-1]
    best["logreg_standardised_coefficients"] = dict(sorted(
        zip(FEATS, np.round(lr.coef_[0], 3).tolist()), key=lambda kv: -abs(kv[1])))

    models = {"rule": None, "logreg": None, "gboost": None, "lightgbm": None, best_vote.name: best_vote,
              "weighted_fusion": Weighted(base_out, **best["weighted_fusion"])}
    segs = [("tune", tune_ds, None), ("test", test_ds, None), ("test_pressure_drop50", drop_ds, None),
            ("seed42_all", s42, None), ("seed42_holdout", s42, s42_mask)]
    rows = []
    for name, det in models.items():
        for seg, ds, mask in segs:
            sc, al, _ = base_out[(name, ds.name)] if det is None else det.run(ds)
            rows.append({"model": name, "segment": seg, **T.evaluate(ds, sc, al, mask)})
    board = pd.DataFrame(rows)
    board.to_csv(RESULTS / "leaderboard.csv", index=False)
    cols = ["model", "objective_F", "precision", "recall", "timely_recall", "median_delay_d",
            "false_alarms_per_dma_month", "pr_auc", "recall_small(<3%)", "recall_medium(3-8%)",
            "recall_large(>=8%)", "n_events"]
    md = [f"# Hydraulic / stress experiment: leaderboard\n\nGenerated by `run_experiment.py` "
          f"({len(tune_seeds)} tune seeds, {len(test_seeds)} test seeds, {a.days} days, {a.trials} Optuna trials).\n"]
    for seg, _, _ in segs[1:] + segs[:1]:
        t = board[board.segment == seg][cols].sort_values("objective_F", ascending=False)
        md.append(f"\n## {seg}\n\n" + t.to_markdown(index=False))
    (RESULTS / "leaderboard.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (RESULTS / "best_params.json").write_text(json.dumps(best, indent=2, default=str), encoding="utf-8")
    meta = {"tune_seeds": [tune_seeds[0], tune_seeds[-1]], "test_seeds": [test_seeds[0], test_seeds[-1]],
            "days": a.days, "trials": a.trials, "folds": N_FOLDS, "pressure_drop_share": DROP_SHARE,
            "tune_leaks": len(tune_ds.events), "test_leaks": len(test_ds.events),
            "runtime_s": round(time.time() - t0, 1), "optuna": optuna.__version__}
    (RESULTS / "run_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(board[board.segment == "test"][cols[:7]].sort_values("objective_F", ascending=False).to_string(index=False))
    print(f"done in {meta['runtime_s']} s -> {RESULTS}")


if __name__ == "__main__":
    main()
