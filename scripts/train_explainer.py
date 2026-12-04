# Train the advisory explainer model (one LightGBM per cause) for app/intel/explainer_model.py.
#
#   pip install -r requirements-datagen.txt -r requirements-experiments.txt -r backend/requirements.txt
#   python scripts/train_explainer.py
#
# Data: the day-by-day pipeline replay of datagen seeds 1001-1030 (train) and 2001-2030 (check),
# built and cached by experiments/explainer/run_experiment.py (rebuilt here if missing, ~5 min).
# Parameters and thresholds: the Optuna results of that experiment (results/best_params.json).
# Labels (labels/events.csv) are training targets only. Output:
# backend/app/intel/models/explainer-lgbm-1.0.json (LightGBM model strings + thresholds).
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.intel import explainer_model as em  # noqa: E402

VERSION = "explainer-lgbm-1.0"
OUT = ROOT / "backend/app/intel/models/explainer-lgbm-1.0.json"
EXP = ROOT / "experiments/explainer"
# Work-order features are left out: contract C09 / fusion rule F7 say work-order age is not leak
# evidence, and the generator opens a suspected-leak order for 85% of leaks, so a model would learn
# that shortcut (it was the top leak feature with them in). h_score keeps its small work-order part.
EXCLUDE = ["wo_leak_age", "wo_score", "n_wo_open"]
SHORT = {"physical_leak": "leak", "billing_batch_artifact": "billing", "heat_demand_surge": "heat",
         "unverified_complaints": "viral"}


def experiment():
    spec = importlib.util.spec_from_file_location("explainer_exp", EXP / "run_experiment.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def f1(y, p):
    tp = int((y & p).sum()); fp = int((~y & p).sum()); fn = int((y & ~p).sum())
    pr = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / (tp + fn) if tp + fn else 0.0
    return (2 * pr * rc / (pr + rc) if pr + rc else 0.0), pr, rc


def main():
    ex = experiment()
    best = json.loads((EXP / "results/best_params.json").read_text())
    tune = ex.load_set(list(range(1001, 1031)), 180)
    test = ex.load_set(list(range(2001, 2031)), 180)
    feats = [c for c in tune.columns if c not in ("seed", "dma_id", "day", "rule_step", "tmax_anom", "tmax_anom3")
             and not c.startswith(("rule_", "y_")) and c not in EXCLUDE]
    model = {"version": VERSION, "features": feats, "causes": {},
             "trained_on": "datagen seeds 1001-1030, day-by-day pipeline replay (%d DMA-days)" % len(tune),
             "trained_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
             "params_from": "experiments/explainer/results/best_params.json", "excluded_features": EXCLUDE,
             "check": {}}
    X_tu, X_te = tune[feats].to_numpy(float), test[feats].to_numpy(float)
    for c in em.CAUSES:
        b = best["lgbm/" + SHORT[c]]
        y = tune["y_" + SHORT[c]].to_numpy()
        m = ex.make_model("lgbm", b["params"]).fit(X_tu, y)
        p = m.predict_proba(X_te)[:, 1] >= b["thr"]
        score = f1(test["y_" + SHORT[c]].astype(bool).to_numpy(), p)
        model["causes"][c] = {"threshold": b["thr"], "model": m.booster_.model_to_string()}
        model["check"][c] = {"test_f1": round(score[0], 3), "test_precision": round(score[1], 3),
                             "test_recall": round(score[2], 3)}
        print(f"{c:24s} test F1 {score[0]:.3f}  P {score[1]:.3f}  R {score[2]:.3f}  thr {b['thr']:.3f}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(model), encoding="utf-8")
    print("wrote", OUT, "%.1f MB" % (OUT.stat().st_size / 1e6))


if __name__ == "__main__":
    main()
