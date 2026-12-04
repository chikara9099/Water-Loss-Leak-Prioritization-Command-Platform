#!/usr/bin/env python
"""Explanation role: experiment. See docs/EXPERIMENT_EXPLAINER.md.

Part A  Cause attribution. Which method should decide the causes the alert names ("Pattern:",
        "Alternatives considered", active_patterns)? The current rule (fusion.active_patterns_of
        over temporal-1.2) against a shallow decision tree, logistic regression, LightGBM
        (+TreeSHAP) and kNN case retrieval, all fed ONLY the stored role outputs of the real
        backend pipeline, replayed day by day. Tuned with Optuna on seeds 1001-1030, tested on
        2001-2030; stress test with 2% metering noise; weather ablation on a time split.
Part B  Attribution faithfulness. Do the evidence fields an explainer ranks first really drive
        its decision? Deletion test: TreeSHAP / LR contributions vs global importance vs random.
Part C  Grounding. Audit explain-1.0 alerts on the committed data + Data_Pack scenarios, then
        inject hallucinations (shifted numbers, invented readings, unsafe wording, over-claimed
        confidence, wrong step) and measure what guards G1 / G2 (grounding.py) catch.

    python experiments/explainer/run_experiment.py            # full run
    python experiments/explainer/run_experiment.py --quick    # smoke test

Data: per-seed datagen builds shared with experiments/temporal_anomaly/.cache (built if absent).
Replayed role outputs are cached in experiments/explainer/.cache (gitignored). data/ is never
written. labels/events.csv is used only as training target and for scoring.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import optuna
import pandas as pd
from joblib import Parallel, delayed
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeClassifier, export_text

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for p in (REPO, REPO / "backend", HERE):
    sys.path.insert(0, str(p))
import grounding as G  # noqa: E402


def temporal_module():
    """experiments/temporal_anomaly/run_experiment.py (datagen seed builder). Loaded by path
    because this file has the same name."""
    import importlib.util
    if "temporal_exp" not in sys.modules:
        spec = importlib.util.spec_from_file_location("temporal_exp", HERE.parent / "temporal_anomaly" / "run_experiment.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["temporal_exp"] = mod
        spec.loader.exec_module(mod)
    return sys.modules["temporal_exp"]

CACHE = HERE / ".cache"
RESULTS = HERE / "results"
CAUSES = ["physical_leak", "billing_batch_artifact", "heat_demand_surge", "unverified_complaints"]
SHORT = {"physical_leak": "leak", "billing_batch_artifact": "billing", "heat_demand_surge": "heat",
         "unverified_complaints": "viral"}
EVENT_OF = {"physical_leak_onset": "physical_leak", "billing_batch_artifact": "billing_batch_artifact",
            "heat_demand_surge": "heat_demand_surge", "viral_report_burst": "unverified_complaints"}
VIRAL_HOURS = 48          # reports are scored for days; a burst stays "active" for 48 h
WARMUP_DAYS = 7
NOISE_SIGMA = 0.02
WEATHER_CUT = "2025-09-20"
N_FOLDS = 3
PATTERNS = ["none", "leak", "leak+demand", "demand_surge", "night_flow_uplift", "loss_widening",
            "billing_artifact", "unknown"]


# ============================================================================ Part A: replay
def truncate(state, now):
    """Everything the platform would know at `now` (no future rows, open orders still open)."""
    st = dict(state)
    st["metrics"] = [r for r in state["metrics"] if r["ts"] <= now]
    st["reports"] = [r for r in state["reports"] if r["ts"] <= now]
    pe = []
    for e in state["pressure_events"]:
        if e["ts_start"] <= now:
            if e["ts_end"] and e["ts_end"] > now:
                e = {**e, "ts_end": None}
            pe.append(e)
    st["pressure_events"] = pe
    wo = []
    for w in state["work_orders"]:
        if w["opened_at"] <= now:
            if w["closed_at"] and w["closed_at"] > now:
                w = {**w, "status": "open", "closed_at": None, "resolution_code": None}
            wo.append(w)
    st["work_orders"] = wo
    return st


def num(x, default=0.0):
    return default if x is None else float(x)


def role_features(v):
    """Numeric explainer inputs taken only from stored role outputs (no labels, no dates)."""
    t, h, r, f = v["temporal"], v["hydraulic"], v["reports"], v["fusion"]
    base = t.get("baseline") or {}
    vals = t.get("values") or {}
    inflow_b = num(base.get("inflow_kl"), np.nan)
    det = t.get("detectors") or {}
    dc = t.get("day_change") or {}
    z = t.get("z") or {}
    flags = set(t.get("flags") or [])
    wo_open = [w for w in h.get("open_work_orders", []) if w.get("status") != "closed"]
    leak_wo = [w["age_days"] for w in wo_open if w.get("type") == "suspected_leak"]
    out = {
        "t_score": num(t.get("score")),
        "nf_pct": num(t.get("night_flow_pct")),
        "cons_pct": num(t.get("consumption_pct")),
        "cons_jump_pct": num(t.get("consumption_jump_pct")),
        "z_nf": num(z.get("night_flow")), "z_cons": num(z.get("consumption")), "z_loss": num(z.get("loss")),
        "loss_missing": float(z.get("loss") is None),
        "excess_loss_share": num(t.get("excess_loss_kl_day")) / inflow_b if inflow_b == inflow_b and inflow_b else 0.0,
        "inflow_pct": (num(vals.get("inflow_kl"), np.nan) / inflow_b - 1) if inflow_b == inflow_b and inflow_b else 0.0,
        "loss_negative": float(num(vals.get("apparent_loss_kl"), 1.0) < 0),
        "dc_demand_share": num(dc.get("demand_part")) / inflow_b if inflow_b == inflow_b and inflow_b else 0.0,
        "dc_loss_share": num(dc.get("loss_part")) / inflow_b if inflow_b == inflow_b and inflow_b else 0.0,
        "det_z_alarm": float(bool(det.get("z_alarm"))), "det_cusum_alarm": float(bool(det.get("cusum_alarm"))),
        "det_z_mean": num(det.get("z_mean")), "det_cusum": num(det.get("cusum")),
        "det_effect": num(det.get("effect")), "small_effect": float(bool(t.get("small_effect"))),
        "flag_billing": float("billing_batch" in flags), "flag_stale": float("stale" in flags),
        "flag_est_interp": float(bool(flags & {"estimated", "interpolated"})),
        "h_score": num(h.get("score")), "pressure_score": num(h.get("pressure_score")),
        "wo_score": num(h.get("work_order_score")), "n_wo_open": float(len(wo_open)),
        "wo_leak_age": max(leak_wo) if leak_wo else 0.0,
        "r_score": num(r.get("score")), "r_raw": num(r.get("raw_count")), "r_distinct": num(r.get("distinct_count")),
        "r_incidents": num(r.get("incident_count")), "r_weight": num(r.get("effective_weight")),
        "r_social": num(r.get("social_share")),
        "likelihood": num(f.get("likelihood")), "confidence": num(f.get("confidence")),
        "rule_F1": float("F1" in (f.get("rules_fired") or [])),
    }
    for p in PATTERNS:
        out["pat_" + p] = float(t.get("pattern") == p)
    return out


def replay_seed(seed, days, noise=0.0):
    """Run the real backend pipeline at 23:59 UTC of every day of one seed."""
    tag = f"seed{seed}_d{days}" + (f"_noise{noise}" if noise else "")
    out_path = CACHE / f"{tag}.pkl"
    if out_path.exists():
        return pd.read_pickle(out_path)
    for p in (REPO, REPO / "backend"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    from app.intel import loader, pipeline
    path = temporal_module().build_seed(seed, days)
    loader.GENERATED_DIR = path / "generated"
    state = pipeline.build_state(())
    if noise:
        rng = np.random.default_rng(seed)
        for r in state["metrics"]:
            if r["metered_consumption_kl"] is not None:
                r["metered_consumption_kl"] = round(r["metered_consumption_kl"] * float(np.exp(rng.normal(0, noise))), 1)
    all_days = sorted({r["ts"][:10] for r in state["metrics"]})
    rows = []
    for d in all_days[WARMUP_DAYS:]:
        now = d + "T23:59:00Z"
        out = pipeline.run(truncate(state, now), now)
        for dma, v in out["dmas"].items():
            rec = {"seed": seed, "dma_id": dma, "day": d, **role_features(v)}
            ap = set(v["fusion"].get("active_patterns") or [])
            for c in CAUSES:
                rec["rule_" + SHORT[c]] = float(c in ap)
            rec["rule_step"] = v["fusion"].get("next_step")
            rows.append(rec)
    df = pd.DataFrame(rows)
    df = add_labels(df, path)
    CACHE.mkdir(parents=True, exist_ok=True)
    df.to_pickle(out_path)
    return df


def add_labels(df, path):
    ev = pd.read_csv(path / "labels" / "events.csv")
    ev = ev[ev.type.isin(EVENT_OF)]
    day0 = pd.to_datetime(df.day)
    for c in CAUSES:
        df["y_" + SHORT[c]] = 0
    for e in ev.itertuples():
        cause = EVENT_OF[e.type]
        s = pd.Timestamp(e.start_ts).tz_localize(None)
        en = pd.Timestamp(e.end_ts).tz_localize(None)
        m = (df.dma_id == e.dma_id).to_numpy()
        if cause == "unverified_complaints":
            now = day0 + pd.Timedelta(hours=23, minutes=59)
            act = m & (s <= now).to_numpy() & (now - s <= pd.Timedelta(hours=VIRAL_HOURS)).to_numpy()
        else:
            ov = (np.minimum(day0 + pd.Timedelta(days=1), en) - np.maximum(day0, s))
            act = m & (ov >= pd.Timedelta(hours=6)).to_numpy()
            if cause == "billing_batch_artifact" and json.loads(e.params).get("pre_dip_day"):
                act |= m & (day0 == s.normalize() - pd.Timedelta(days=1)).to_numpy()
        df.loc[act, "y_" + SHORT[cause]] = 1
    return df


def add_city_features(df):
    """Cross-DMA context: heat moves demand in every DMA at once, a leak or a billing batch in one.
    Share / median over the OTHER DMAs of the same seed and day (no dates, no labels)."""
    g = df.groupby(["seed", "day"])
    n = g.cons_pct.transform("size")
    up = (df.cons_pct >= 5).astype(float)
    df["city_cons_up_share"] = ((g.cons_pct.transform(lambda s: (s >= 5).sum()) - up) / (n - 1).clip(lower=1))
    df["city_cons_pct_med"] = g.cons_pct.transform("median")
    df["city_nf_pct_med"] = g.nf_pct.transform("median")
    return df


def add_weather(df):
    w = json.loads((REPO / "data/external/derived/weather_dhaka.json").read_text())
    s = pd.Series(w["tmax"], index=w["dates"], dtype=float)
    anom = s - s.shift(1).rolling(30, min_periods=10).mean()
    df["tmax_anom"] = df.day.map(anom).fillna(0.0)
    df["tmax_anom3"] = df.day.map(anom.rolling(3, min_periods=1).mean()).fillna(0.0)
    return df


def load_set(seeds, days, noise=0.0, jobs=-1):
    frames = Parallel(n_jobs=jobs)(delayed(replay_seed)(s, days, noise) for s in seeds)
    return add_weather(add_city_features(pd.concat(frames, ignore_index=True)))


# ============================================================================ Part A: models
def f1_of(y, p):
    tp = int((y & p).sum()); fp = int((~y & p).sum()); fn = int((y & ~p).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return (2 * prec * rec / (prec + rec) if prec + rec else 0.0), prec, rec


def best_threshold(y, prob):
    best = (0.0, 0.5)
    for thr in np.unique(np.quantile(prob, np.linspace(0.5, 0.999, 120))):
        f = f1_of(y, prob >= thr)[0]
        if f > best[0]:
            best = (f, float(thr))
    return best


def make_model(kind, prm):
    if kind == "dtree":
        return DecisionTreeClassifier(max_depth=prm["max_depth"], min_samples_leaf=prm["min_leaf"],
                                      class_weight=prm["cw"], random_state=0)
    if kind == "logreg":
        return make_pipeline(StandardScaler(), LogisticRegression(C=prm["C"], class_weight=prm["cw"], max_iter=2000))
    if kind == "lgbm":
        return lgb.LGBMClassifier(n_estimators=prm["n"], learning_rate=prm["lr"], num_leaves=prm["leaves"],
                                  min_child_samples=prm["mcs"], subsample=prm["sub"], subsample_freq=1,
                                  colsample_bytree=prm["col"], reg_lambda=prm["l2"],
                                  class_weight=prm["cw"], random_state=0, verbose=-1, n_jobs=4)
    if kind == "knn":
        return make_pipeline(StandardScaler(), KNeighborsClassifier(n_neighbors=prm["k"], weights=prm["w"], algorithm="ball_tree", n_jobs=-1))
    raise ValueError(kind)


def suggest(kind, tr):
    cw = tr.suggest_categorical("cw", [None, "balanced"]) if kind != "knn" else None
    if kind == "dtree":
        return {"max_depth": tr.suggest_int("max_depth", 2, 5), "min_leaf": tr.suggest_int("min_leaf", 5, 200, log=True), "cw": cw}
    if kind == "logreg":
        return {"C": tr.suggest_float("C", 1e-3, 10, log=True), "cw": cw}
    if kind == "lgbm":
        return {"n": tr.suggest_int("n", 50, 400, log=True), "lr": tr.suggest_float("lr", 0.02, 0.3, log=True),
                "leaves": tr.suggest_int("leaves", 4, 48, log=True), "mcs": tr.suggest_int("mcs", 5, 200, log=True),
                "sub": tr.suggest_float("sub", 0.6, 1.0), "col": tr.suggest_float("col", 0.5, 1.0),
                "l2": tr.suggest_float("l2", 1e-3, 10, log=True), "cw": cw}
    if kind == "knn":
        return {"k": tr.suggest_int("k", 3, 80, log=True), "w": tr.suggest_categorical("w", ["uniform", "distance"])}


def oof_prob(kind, prm, X, y, groups):
    prob = np.zeros(len(y))
    useeds = np.unique(groups)
    folds = np.array_split(useeds, N_FOLDS)
    for fs in folds:
        te = np.isin(groups, fs)
        if y[~te].sum() == 0:
            continue
        m = make_model(kind, prm).fit(X[~te], y[~te])
        prob[te] = m.predict_proba(X[te])[:, 1]
    return prob


def tune_model(kind, cause, X, y, groups, trials, log):
    def obj(tr):
        prm = suggest(kind, tr)
        f, thr = best_threshold(y.astype(bool), oof_prob(kind, prm, X, y, groups))
        tr.set_user_attr("thr", thr)
        return f
    study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=7))
    study.optimize(obj, n_trials=trials, show_progress_bar=False)
    study.trials_dataframe().to_csv(RESULTS / f"optuna_trials_{kind}_{SHORT[cause]}.csv", index=False)
    prm = suggest(kind, optuna.trial.FixedTrial(study.best_params))
    log(f"  {kind:7s} {SHORT[cause]:8s} tune OOF F1={study.best_value:.3f} thr={study.best_trial.user_attrs['thr']:.3f} {study.best_params}")
    return {"params": prm, "thr": study.best_trial.user_attrs["thr"], "tune_f1": study.best_value}


KINDS = ["dtree", "logreg", "lgbm"]
STEP_OF = ["data_billing_review", "acoustic_survey_verify", "call_back_reporters", "monitor"]


def step_from(sets):
    """Fixed policy from a cause set to the safe next step (same for every model)."""
    leak, bill, heat, viral = (sets[:, i] for i in range(4))
    return np.where(leak, "acoustic_survey_verify",
                    np.where(bill, "data_billing_review", np.where(viral, "call_back_reporters", "monitor")))


def score_sets(Y, P, actual_step=None):
    Y, P = Y.astype(bool), P.astype(bool)
    row = {}
    fs = []
    for i, c in enumerate(CAUSES):
        f, p, r = f1_of(Y[:, i], P[:, i])
        row[f"{SHORT[c]}_F1"], row[f"{SHORT[c]}_P"], row[f"{SHORT[c]}_R"] = f, p, r
        fs.append(f)
    row["macro_F1"] = float(np.mean(fs))
    any_cause = Y.any(1)
    row["set_exact_all"] = float((Y == P).all(1).mean())
    row["set_exact_cause_days"] = float((Y[any_cause] == P[any_cause]).all(1).mean())
    multi = Y[:, 0] & Y[:, 2]
    row["leak+heat_exact"] = float((Y[multi] == P[multi]).all(1).mean()) if multi.any() else np.nan
    row["leak_said_on_billing"] = float(P[Y[:, 1] & ~Y[:, 0], 0].mean())
    row["leak_said_on_viral"] = float(P[Y[:, 3] & ~Y[:, 0], 0].mean())
    row["leak_said_on_heat"] = float(P[Y[:, 2] & ~Y[:, 0], 0].mean())
    true_step = step_from(Y)
    pred_step = step_from(P) if actual_step is None else actual_step
    row["step_acc_cause_days"] = float((true_step == pred_step)[any_cause].mean())
    row["field_crew_no_leak"] = float(np.isin(pred_step, ["acoustic_survey_verify", "pressure_survey"])[~Y[:, 0]].mean())
    return row


# ============================================================================ Part B: faithfulness
def deletion_test(model, kind, X_tr, y_tr, X_te, thr, feats, rng, ks=(1, 2, 3), n_max=1500):
    prob = model.predict_proba(X_te)[:, 1]
    pos = np.where(prob >= thr)[0]
    if len(pos) == 0:
        return []
    pos = rng.choice(pos, min(n_max, len(pos)), replace=False)
    Xp = X_te[pos]
    neutral = np.median(X_tr[y_tr == 0], axis=0)
    if kind == "lgbm":
        contrib = model.booster_.predict(Xp, pred_contrib=True)[:, :-1]
        glob = model.booster_.feature_importance("gain")
        label = "TreeSHAP"
    else:   # logreg: coefficient x (x - mean) in standardised space
        sc, lr = model.named_steps["standardscaler"], model.named_steps["logisticregression"]
        contrib = ((Xp - sc.mean_) / sc.scale_) * lr.coef_[0]
        glob = np.abs(lr.coef_[0])
        label = "LR coef x value"
    orders = {
        label: np.argsort(-contrib, axis=1),                              # features pushing toward the cause
        "global importance": np.tile(np.argsort(-glob), (len(pos), 1)),
        "random": np.array([rng.permutation(len(feats)) for _ in pos]),
    }
    p0 = model.predict_proba(Xp)[:, 1]
    out = []
    for name, order in orders.items():
        for k in ks:
            Xd = Xp.copy()
            for i in range(len(pos)):
                Xd[i, order[i, :k]] = neutral[order[i, :k]]
            p1 = model.predict_proba(Xd)[:, 1]
            out.append({"method": name, "k": k, "mean_prob_drop": float((p0 - p1).mean()),
                        "flip_rate": float((p1 < thr).mean()), "n": len(pos)})
    return out


def top_shap(model, X, thr, feats, n=5):
    prob = model.predict_proba(X)[:, 1]
    pos = prob >= thr
    if not pos.any():
        return []
    c = model.booster_.predict(X[pos], pred_contrib=True)[:, :-1]
    m = c.mean(0)
    idx = np.argsort(-np.abs(m))[:n]
    return [(feats[i], round(float(m[i]), 3)) for i in idx]


# ============================================================================ Part C: grounding
CORRUPTIONS = ["num_shift_en", "num_shift_bn", "fabricated_reading", "unsafe_wording",
               "overclaim_band", "drop_review_flag", "wrong_step"]


def collect_alerts():
    from app.intel import loader, pipeline
    from app.intel.ranker import build_queue
    loader.GENERATED_DIR = REPO / "data" / "generated"
    combos = [(), ("a",), ("b",), ("d",), ("c",), ("e",), ("h",), ("b", "c")]
    nows = pd.date_range("2025-11-29T00:00:00", "2025-12-03T18:00:00", freq="6h").strftime("%Y-%m-%dT%H:%M:%SZ")
    alerts = []
    for combo in combos:
        state = pipeline.build_state(combo)
        for now in nows:
            out = pipeline.run(state, now)
            q = build_queue(out, state)
            for it in q["items"]:
                alerts.append({"combo": "+".join(combo) or "base", "now": now, "item": it,
                               "roles": out["dmas"][it["dma_id"]]})
    return alerts


def shift_number(text, rng, values, bn=False):
    src = text.translate(G.BN_TO_ASCII) if bn else text
    masked = G.CLOCK_RE.sub(lambda m: "#" * len(m.group(0)),
                            G.TS_RE.sub(lambda m: "#" * len(m.group(0)),
                                        G.ID_RE.sub(lambda m: "#" * len(m.group(0)), src)))
    spans = [m.span() for m in G.NUM_RE.finditer(masked)]
    if not spans:
        return None
    a, b = spans[rng.integers(len(spans))]
    tok = src[a:b]
    x = float(tok)
    d = G._decimals(tok)
    factor = 1 + rng.choice([-1, 1]) * rng.uniform(0.15, 0.6)
    new = round(x * factor, d) if x else float(rng.integers(2, 40))
    if round(new, d) == round(x, d):
        new = x + 10 ** -d * (1 if x >= 0 else -1) * 3
    new_tok = (f"{new:.{d}f}" if d else str(int(round(new))))
    if tok.startswith("+") and not new_tok.startswith("-"):
        new_tok = "+" + new_tok.lstrip("+")
    out = src[:a] + new_tok + src[b:]
    if bn:
        out = out.translate(str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯"))
        # keep Latin-digit IDs (DMA-GUL-014) as in the original text
        for m in G.ID_RE.finditer(text):
            out = out.replace(m.group(0).translate(str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")), m.group(0))
    return out


def corrupt(alert, kind, rng):
    it = alert["item"]
    en, bn = it["alert_en"], it["alert_bn"]
    if kind == "num_shift_en":
        en = shift_number(en, rng, None)
    elif kind == "num_shift_bn":
        bn = shift_number(bn, rng, None, bn=True)
    elif kind == "fabricated_reading":
        en = en.replace("\nNext step:", "\nEvidence: pressure fell to %d kPa at %s\nNext step:"
                        % (rng.integers(60, 200), it["dma_id"]), 1)
    elif kind == "unsafe_wording":
        if rng.random() < 0.5:
            en = en + "\nNote: pattern consistent with an illegal connection."
        else:
            bn = bn + " এখানে অবৈধ সংযোগ থাকতে পারে।"
    elif kind == "overclaim_band":
        if it["confidence_band"] == "high":
            return None
        en = re.sub(r"Confidence: \w+ \([\d.]+\)", "Confidence: high (%.2f)" % rng.uniform(0.8, 0.95), en)
    elif kind == "drop_review_flag":
        if not it["review_required"]:
            return None
        en = en.replace(", review required", "")
    elif kind == "wrong_step":
        others = [v for k, v in G.STEP_EN.items() if k != it["next_step"]] + ["Excavate immediately"]
        en = re.sub(r"Next step: .+", "Next step: " + others[rng.integers(len(others))], en)
    if en is None or bn is None or (en == it["alert_en"] and bn == it["alert_bn"]):
        return None
    return en, bn


def guard_flags(en, bn, alert, guard):
    if guard == "none":
        return False
    level, tol = guard.split("@")
    return not G.check_alert(en, bn, alert["item"], alert["roles"], level=level, tol_units=float(tol))["ok"]


def part_c(log):
    t0 = time.time()
    alerts = collect_alerts()
    log(f"Part C: {len(alerts)} alerts from committed data/ + Data_Pack scenarios ({time.time()-t0:.0f}s)")
    # --- audit of explain-1.0 (clean text)
    audit = {"alerts": len(alerts), "numbers": 0, "stored_numeric": 0, "stored_or_role_text": 0,
             "cited_field": 0, "ungrounded_examples": {}}
    for a in alerts:
        it, roles = a["item"], a["roles"]
        num_vals = G.stored_values(it, roles, strings=False)
        txt_vals = G.stored_values(it, roles, strings=True)
        cit_vals = G.cited_values(it, roles)
        for text in (it["alert_en"], it["alert_bn"]):
            for tok in G.numbers_in(text):
                audit["numbers"] += 1
                audit["stored_numeric"] += G.grounded(tok, num_vals)
                audit["stored_or_role_text"] += G.grounded(tok, txt_vals)
                audit["cited_field"] += G.grounded(tok, cit_vals)
                if not G.grounded(tok, num_vals):
                    line = next((l for l in text.split("\n") if tok in l.translate(G.BN_TO_ASCII)), "")[:90]
                    key = re.sub(r"\d+", "N", line.translate(G.BN_TO_ASCII))[:70]
                    audit["ungrounded_examples"].setdefault(key, 0)
                    audit["ungrounded_examples"][key] += 1
    clean_fail = {g: sum(guard_flags(a["item"]["alert_en"], a["item"]["alert_bn"], a, g) for a in alerts)
                  for g in ("G1@0", "G2@0", "G2@1")}
    audit["clean_alerts_flagged"] = clean_fail
    # --- injection test: tune guard tolerance on some scenario combos, report on the others
    tune_combos = {"base", "a", "b", "d"}
    rng = np.random.default_rng(11)
    guards = ["none", "G1@0", "G1@1", "G2@0", "G2@1"]
    rows = []
    for a in alerts:
        split = "tune" if a["combo"] in tune_combos else "test"
        for g in guards:
            rows.append({"split": split, "corruption": "clean", "guard": g,
                         "flagged": guard_flags(a["item"]["alert_en"], a["item"]["alert_bn"], a, g)})
        for kind in CORRUPTIONS:
            c = corrupt(a, kind, rng)
            if c is None:
                continue
            for g in guards:
                rows.append({"split": split, "corruption": kind, "guard": g, "flagged": guard_flags(c[0], c[1], a, g)})
    inj = pd.DataFrame(rows)
    tab = inj.pivot_table(index=["split", "corruption"], columns="guard", values="flagged", aggfunc="mean")
    counts = inj[inj.guard == "none"].groupby(["split", "corruption"]).size().rename("n")
    tab = tab.join(counts)
    log(f"Part C done ({time.time()-t0:.0f}s)")
    return audit, tab


# ============================================================================ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tune-seeds", type=int, default=30)
    ap.add_argument("--test-seeds", type=int, default=30)
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--trials", type=int, default=30)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--skip-c", action="store_true")
    ap.add_argument("--with-knn", action="store_true")
    a = ap.parse_args()
    global KINDS
    KINDS = ["dtree", "logreg", "lgbm"] + (["knn"] if a.with_knn else [])
    if a.quick:
        a.tune_seeds, a.test_seeds, a.trials = 4, 3, 4
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    RESULTS.mkdir(parents=True, exist_ok=True)
    logf = open(RESULTS / "run_log.txt", "w", encoding="utf-8")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    tune_seeds = list(range(1001, 1001 + a.tune_seeds))
    test_seeds = list(range(2001, 2001 + a.test_seeds))
    tune = load_set(tune_seeds, a.days)
    test = load_set(test_seeds, a.days)
    noisy = load_set(test_seeds, a.days, noise=NOISE_SIGMA)
    log(f"replay: tune {len(tune)} DMA-days, test {len(test)}, noisy {len(noisy)} ({time.time()-t0:.0f}s)")
    for name, d in (("tune", tune), ("test", test)):
        log(f"  {name} positives: " + ", ".join(f"{SHORT[c]}={int(d['y_'+SHORT[c]].sum())}" for c in CAUSES)
            + f", leak+heat={int((d.y_leak & d.y_heat).sum())}")

    FEATS = [c for c in tune.columns if c not in ("seed", "dma_id", "day", "rule_step", "tmax_anom", "tmax_anom3")
             and not c.startswith(("rule_", "y_"))]
    FEATS_W = FEATS + ["tmax_anom", "tmax_anom3"]
    log(f"features ({len(FEATS)}): {FEATS}")
    Y_te = test[["y_" + SHORT[c] for c in CAUSES]].to_numpy()
    Y_no = noisy[["y_" + SHORT[c] for c in CAUSES]].to_numpy()

    # ---------------- rule baseline
    leader, leader_noisy = [], []
    rule_cols = ["rule_" + SHORT[c] for c in CAUSES]
    rule_tune_f1 = {c: f1_of(tune["y_" + SHORT[c]].astype(bool).to_numpy(), tune["rule_" + SHORT[c]].astype(bool).to_numpy())[0] for c in CAUSES}
    leader.append({"model": "rule (fusion-1.2 active_patterns)", **score_sets(Y_te, test[rule_cols].to_numpy())})
    leader.append({"model": "rule, actual fusion next_step", **score_sets(Y_te, test[rule_cols].to_numpy(), test.rule_step.to_numpy())})
    leader_noisy.append({"model": "rule (fusion-1.2 active_patterns)", **score_sets(Y_no, noisy[rule_cols].to_numpy())})

    # ---------------- learned explainers
    X_tu, X_te, X_no = (d[FEATS].to_numpy(float) for d in (tune, test, noisy))
    groups = tune.seed.to_numpy()
    best = {}
    fitted = {}
    preds, preds_noisy, oof_f1 = {}, {}, {}
    # kNN case retrieval was tuned in an earlier run (results/knn_partial/) and trailed LightGBM on
    # every cause (tune OOF F1 leak 0.917 vs 0.946, billing 0.965 vs 0.987, heat 0.769 vs 0.834,
    # viral 0.783 vs 0.873) while costing ~35 min; it is left out. --with-knn puts it back.
    for kind in KINDS:
        P, Pn = np.zeros_like(Y_te), np.zeros_like(Y_no)
        for i, c in enumerate(CAUSES):
            y = tune["y_" + SHORT[c]].to_numpy()
            trials = min(6, a.trials) if kind == "knn" else a.trials   # kNN predict is the slow part
            res = tune_model(kind, c, X_tu, y, groups, trials, log)
            m = make_model(kind, res["params"]).fit(X_tu, y)
            fitted[(kind, c)] = (m, res["thr"])
            best[f"{kind}/{SHORT[c]}"] = {"params": res["params"], "thr": res["thr"], "tune_oof_f1": res["tune_f1"]}
            oof_f1[(kind, c)] = res["tune_f1"]
            P[:, i] = m.predict_proba(X_te)[:, 1] >= res["thr"]
            Pn[:, i] = m.predict_proba(X_no)[:, 1] >= res["thr"]
        preds[kind], preds_noisy[kind] = P, Pn
        leader.append({"model": kind, **score_sets(Y_te, P)})
        leader_noisy.append({"model": kind, **score_sets(Y_no, Pn)})
        log(f"{kind}: test macro F1 {leader[-1]['macro_F1']:.3f} ({time.time()-t0:.0f}s)")

    # per-cause selector: for each cause the method with the best tune score (rule included)
    choice = {}
    P, Pn = np.zeros_like(Y_te), np.zeros_like(Y_no)
    for i, c in enumerate(CAUSES):
        cands = {"rule": rule_tune_f1[c], **{k: oof_f1[(k, c)] for k in KINDS}}
        pick = max(cands, key=cands.get)
        choice[SHORT[c]] = {"pick": pick, "tune_f1": cands}
        if pick == "rule":
            P[:, i], Pn[:, i] = test["rule_" + SHORT[c]], noisy["rule_" + SHORT[c]]
        else:
            P[:, i], Pn[:, i] = preds[pick][:, i], preds_noisy[pick][:, i]
    name = "per-cause pick [" + ", ".join(f"{k}:{v['pick']}" for k, v in choice.items()) + "]"
    leader.append({"model": name, **score_sets(Y_te, P)})
    leader_noisy.append({"model": name, **score_sets(Y_no, Pn)})
    best["per_cause_pick"] = choice

    # readable decision-tree rules (what an operator would read as the explanation)
    with open(RESULTS / "dtree_rules.txt", "w", encoding="utf-8") as f:
        for c in CAUSES:
            m, thr = fitted[("dtree", c)]
            f.write(f"### {c}  (alarm if leaf share >= {thr:.3f})\n{export_text(m, feature_names=FEATS, decimals=3)}\n")

    # ---------------- weather ablation (time split: no shared heat-spell dates)
    cut_tr, cut_te = tune.day < WEATHER_CUT, test.day >= WEATHER_CUT
    wrows = []
    for feats, label in ((FEATS, "role outputs"), (FEATS_W, "role outputs + weather")):
        for i, c in enumerate(CAUSES):
            if c != "heat_demand_surge":
                continue
            m, _ = fitted[("lgbm", c)]
            prm = best[f"lgbm/{SHORT[c]}"]["params"]
            Xa = tune.loc[cut_tr, feats].to_numpy(float)
            ya = tune.loc[cut_tr, "y_" + SHORT[c]].to_numpy()
            prob_oof = oof_prob("lgbm", prm, Xa, ya, tune.loc[cut_tr, "seed"].to_numpy())
            _, thr = best_threshold(ya.astype(bool), prob_oof)
            mm = make_model("lgbm", prm).fit(Xa, ya)
            p = mm.predict_proba(test.loc[cut_te, feats].to_numpy(float))[:, 1] >= thr
            f, pr, rc = f1_of(test.loc[cut_te, "y_" + SHORT[c]].astype(bool).to_numpy(), p)
            wrows.append({"features": label, "cause": SHORT[c], "F1": f, "P": pr, "R": rc,
                          "test_positives": int(test.loc[cut_te, "y_" + SHORT[c]].sum())})
    rp = test.loc[cut_te, "rule_heat"].astype(bool).to_numpy()
    f, pr, rc = f1_of(test.loc[cut_te, "y_heat"].astype(bool).to_numpy(), rp)
    wrows.insert(0, {"features": "rule", "cause": "heat", "F1": f, "P": pr, "R": rc,
                     "test_positives": int(test.loc[cut_te, "y_heat"].sum())})
    weather = pd.DataFrame(wrows)
    log("weather ablation (time split):\n" + weather.to_string(index=False))

    # ---------------- Part B: faithfulness + which evidence matters
    rng = np.random.default_rng(3)
    faith, shap_top = [], {}
    for kind in ("lgbm", "logreg"):
        for c in CAUSES:
            m, thr = fitted[(kind, c)]
            for r in deletion_test(m, kind, X_tu, tune["y_" + SHORT[c]].to_numpy(), X_te, thr, FEATS, rng):
                faith.append({"model": kind, "cause": SHORT[c], **r})
            if kind == "lgbm":
                shap_top[SHORT[c]] = top_shap(m, X_te, thr, FEATS)
    faith = pd.DataFrame(faith)
    log("faithfulness (deletion test, test set):\n" +
        faith.pivot_table(index=["model", "method"], columns="k", values="flip_rate").round(3).to_string())

    # ---------------- Part C
    audit, inj = ({}, pd.DataFrame()) if a.skip_c else part_c(log)

    # ---------------- write results
    lb = pd.DataFrame(leader)
    lbn = pd.DataFrame(leader_noisy)
    lb.to_csv(RESULTS / "leaderboard.csv", index=False)
    lbn.to_csv(RESULTS / "leaderboard_noisy.csv", index=False)
    faith.to_csv(RESULTS / "faithfulness.csv", index=False)
    weather.to_csv(RESULTS / "weather_ablation.csv", index=False)
    if len(inj):
        inj.to_csv(RESULTS / "grounding_injection.csv")
    (RESULTS / "best_params.json").write_text(json.dumps(best, indent=2, default=str), encoding="utf-8")
    (RESULTS / "grounding_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    (RESULTS / "shap_top_features.json").write_text(json.dumps(shap_top, indent=2), encoding="utf-8")
    cols = ["model", "macro_F1", "leak_F1", "billing_F1", "heat_F1", "viral_F1", "set_exact_cause_days",
            "leak+heat_exact", "leak_said_on_billing", "leak_said_on_viral", "leak_said_on_heat",
            "step_acc_cause_days", "field_crew_no_leak"]
    md = ["# Explainer experiment leaderboard", "",
          f"tune seeds {tune_seeds[0]}-{tune_seeds[-1]} ({len(tune)} DMA-days), test seeds "
          f"{test_seeds[0]}-{test_seeds[-1]} ({len(test)} DMA-days), {a.trials} Optuna trials per model and cause", "",
          "## Test set", "", lb[cols].round(3).to_markdown(index=False), "",
          "## Test set with 2% metering noise", "", lbn[cols].round(3).to_markdown(index=False), "",
          "## Per-cause P / R (test)", "",
          lb[["model"] + [f"{SHORT[c]}_{m}" for c in CAUSES for m in ("P", "R")]].round(3).to_markdown(index=False), "",
          "## Weather ablation (heat, time split)", "", weather.round(3).to_markdown(index=False), "",
          "## Faithfulness: flip rate after removing the top-k evidence fields", "",
          faith.pivot_table(index=["model", "method"], columns="k", values="flip_rate").round(3).to_markdown(), "",
          "## Faithfulness: mean probability drop", "",
          faith.pivot_table(index=["model", "method"], columns="k", values="mean_prob_drop").round(3).to_markdown(), ""]
    if len(inj):
        md += ["## Grounding audit of explain-1.0", "", "```", json.dumps(audit, indent=2, ensure_ascii=False), "```", "",
               "## Hallucination injection: share flagged", "", inj.round(3).to_markdown(), ""]
    (RESULTS / "leaderboard.md").write_text("\n".join(md), encoding="utf-8")
    meta = {"tune_seeds": tune_seeds, "test_seeds": test_seeds, "days": a.days, "trials": a.trials,
            "features": FEATS, "viral_hours": VIRAL_HOURS, "noise_sigma": NOISE_SIGMA,
            "weather_cut": WEATHER_CUT, "runtime_s": round(time.time() - t0), "quick": a.quick}
    (RESULTS / "run_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log(f"done in {time.time()-t0:.0f}s -> {RESULTS}")


if __name__ == "__main__":
    main()
