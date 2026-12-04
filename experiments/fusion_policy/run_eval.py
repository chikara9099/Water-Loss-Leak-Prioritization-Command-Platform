#!/usr/bin/env python
"""Fusion policy evaluation + confidence calibration fit. See docs/EXPERIMENT_EXPLAINER.md §8.

Reads the day-by-day pipeline replays written by experiments/explainer/run_experiment.py
(experiments/explainer/.cache/seed*_d180.pkl: role outputs + fusion outputs + labels for every
DMA-day of seeds 1001-1030 (tune) and 2001-2030 (test)) and scores the fusion policy against the
ground-truth labels:

  * ranking:      does `likelihood` put leak days first (PR-AUC / ROC-AUC)?
  * next step:    leak days sent to a field check / acoustic crew, precision of field calls,
                  field calls on no-leak days, leaks hidden by a billing batch
  * confidence:   does `confidence` separate right from wrong field calls (ROC-AUC, per band)?
  * F1 rule:      report-driven calls on viral bursts vs real leaks

and fits the likelihood -> P(leak) calibration table used by fusion-1.2 (isotonic regression on
the TUNE seeds only; knots written to results/confidence_calibration.json).

    python experiments/fusion_policy/run_eval.py --tag fusion-1.1   # score whatever the cache holds
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, roc_auc_score

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "explainer" / ".cache"
RESULTS = HERE / "results"
FIELD = ["acoustic_survey_verify", "pressure_survey"]
GRID = [0.0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.7, 0.8, 0.9, 1.0]


def load(prefix):
    files = [p for p in sorted(glob.glob(str(CACHE / f"seed{prefix}*_d180.pkl"))) if "noise" not in p]
    d = pd.concat([pd.read_pickle(p) for p in files], ignore_index=True)
    return d.sort_values(["seed", "dma_id", "day"]).reset_index(drop=True)


def evaluate(d):
    y = d.y_leak.astype(bool).to_numpy()
    step = d.rule_step.to_numpy()
    field = np.isin(step, FIELD)
    acoustic = step == "acoustic_survey_verify"
    band = np.where(d.confidence >= 0.70, "high", np.where(d.confidence >= 0.45, "medium", "low"))
    out = {
        "dma_days": len(d), "leak_days": int(y.sum()),
        "likelihood_pr_auc": average_precision_score(y, d.likelihood),
        "likelihood_roc_auc": roc_auc_score(y, d.likelihood),
        "leak_days_field_check": field[y].mean(),
        "leak_days_acoustic": acoustic[y].mean(),
        "leak_days_monitor": (step == "monitor")[y].mean(),
        "acoustic_precision": y[acoustic].mean() if acoustic.any() else float("nan"),
        "field_precision": y[field].mean() if field.any() else float("nan"),
        "field_calls_per_no_leak_day": field[~y].mean(),
        "confidence_auc_field_calls": roc_auc_score(y[field], d.confidence[field]),
        "billing_and_leak_days": int((y & (d.y_billing == 1)).sum()),
        "billing_and_leak_field_checked": field[y & (d.y_billing == 1).to_numpy()].mean(),
        "F1_fired": int(d.rule_F1.sum()),
        "F1_on_viral": d.y_viral[d.rule_F1 == 1].mean() if d.rule_F1.any() else float("nan"),
        "F1_on_leak": d.y_leak[d.rule_F1 == 1].mean() if d.rule_F1.any() else float("nan"),
    }
    for b in ("high", "medium", "low"):
        m = field & (band == b)
        out[f"field_calls_{b}"] = int(m.sum())
        out[f"field_precision_{b}"] = y[m].mean() if m.any() else float("nan")
    return out


def fit_calibration(tu):
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(tu.likelihood, tu.y_leak)
    knots = [round(float(v), 3) for v in iso.predict(GRID)]
    for i in range(1, len(knots)):                 # keep monotone after rounding
        knots[i] = max(knots[i], knots[i - 1])
    return {"likelihood": GRID, "p_leak": knots,
            "fitted_on": "tune seeds 1001-1030, all DMA-days (isotonic regression, labels/events.csv leak windows)"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True, help="name for this policy version, e.g. fusion-1.1")
    ap.add_argument("--fit", action="store_true", help="also write the calibration table")
    a = ap.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)
    tu, te = load(1), load(2)
    res = {"tune": evaluate(tu), "test": evaluate(te)}
    (RESULTS / f"eval_{a.tag}.json").write_text(json.dumps(res, indent=2, default=float), encoding="utf-8")
    for k, v in res["test"].items():
        print(f"  {k:32s} {v:.3f}" if isinstance(v, float) else f"  {k:32s} {v}")
    if a.fit:
        cal = fit_calibration(tu)
        (RESULTS / "confidence_calibration.json").write_text(json.dumps(cal, indent=2), encoding="utf-8")
        print("calibration knots:", dict(zip(cal["likelihood"], cal["p_leak"])))


if __name__ == "__main__":
    main()
