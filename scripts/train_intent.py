# Train the R3 intent model and save it as JSON for app/intel/intent_model.py.
# Needs sklearn, so run it in the backend image:
#   docker run --rm -v "$PWD":/repo -w /repo/backend nsuhackathon-intel python ../scripts/train_intent.py
# Train = every labelled report except the holdout clusters in data/labels/splits.json.
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score, accuracy_score
from sklearn.model_selection import StratifiedGroupKFold

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.intel import intent_model
from app.intel import loader
from app.intel import reports_nlp as rn

VERSION = "intent-tfidf-1.0"
C = 100
NGRAMS = (3, 5)
OUT = ROOT / "backend/app/intel/models/intent-tfidf-1.0.json"


def read_rows():
    reports = {r["report_id"]: r for r in csv.DictReader(open(ROOT / "data/generated/citizen_reports_extended.csv", encoding="utf-8"))}
    labels = list(csv.DictReader(open(ROOT / "data/labels/report_labels.csv", encoding="utf-8")))
    holdout = set(json.load(open(ROOT / "data/labels/splits.json"))["holdout_report_clusters"])
    rows = []
    for lab in labels:
        r = reports.get(lab["report_id"])
        if r is None:
            continue
        rows.append({"text": r["text"], "landmark": r["landmark"] or None, "intent": lab["intent"],
                     "cluster": lab["cluster_id"], "holdout": lab["cluster_id"] in holdout})
    return rows


def masked(rows, names):
    out = []
    for r in rows:
        lm = rn.normalize(r["landmark"]) if r["landmark"] else None
        out.append(intent_model.mask_places(rn.normalize(r["text"]), names, lm))
    return out


def make():
    vec = TfidfVectorizer(analyzer="char_wb", ngram_range=NGRAMS, sublinear_tf=True, min_df=1)
    clf = LogisticRegression(C=C, max_iter=5000, class_weight="balanced")
    return vec, clf


def main():
    names = sorted({rn.normalize(a) for g in loader.load_gazetteer() for a in g["aliases"]})
    rows = read_rows()
    train = [r for r in rows if not r["holdout"]]
    test = [r for r in rows if r["holdout"]]
    x_train, y_train = masked(train, names), np.array([r["intent"] for r in train])
    groups = np.array([r["cluster"] for r in train])

    # grouped 5-fold CV on the train part, for an honest score
    pred = np.empty(len(train), dtype=object)
    for tr, te in StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=0).split(x_train, y_train, groups):
        vec, clf = make()
        clf.fit(vec.fit_transform([x_train[i] for i in tr]), y_train[tr])
        pred[te] = clf.predict(vec.transform([x_train[i] for i in te]))
    cv_f1 = f1_score(y_train, pred, average="macro")
    cv_acc = accuracy_score(y_train, pred)

    vec, clf = make()
    clf.fit(vec.fit_transform(x_train), y_train)
    idf = vec.idf_
    vocab = {}
    for gram, j in vec.vocabulary_.items():
        vocab[gram] = [round(float(idf[j]), 6), [round(float(w), 6) for w in clf.coef_[:, j]]]
    model = {
        "version": VERSION,
        "classes": [str(c) for c in clf.classes_],
        "intercept": [round(float(b), 6) for b in clf.intercept_],
        "ngram_range": list(NGRAMS),
        "sublinear_tf": True,
        "C": C,
        "trained_on": {"reports": len(train), "holdout_clusters_left_out": len(test),
                       "trained_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        "cv_grouped_5fold": {"macro_f1": round(cv_f1, 4), "accuracy": round(cv_acc, 4)},
        "vocab": vocab,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(model, f, ensure_ascii=False, separators=(",", ":"))

    # the plain python version must give the same answer as sklearn
    intent_model.load(OUT)
    x_all = masked(rows, names)
    sk = clf.predict_proba(vec.transform(x_all))
    worst = 0.0
    for i, t in enumerate(x_all):
        p = intent_model.predict(t)["probs"]
        for k, c in enumerate(clf.classes_):
            worst = max(worst, abs(p[c] - sk[i, k]))
    print("train", len(train), "holdout", len(test))
    print("cv macro-F1 %.3f acc %.3f" % (cv_f1, cv_acc))
    if test:
        y_test = [r["intent"] for r in test]
        p_test = clf.predict(vec.transform(masked(test, names)))
        print("holdout macro-F1 %.3f acc %.3f" % (f1_score(y_test, p_test, average="macro"), accuracy_score(y_test, p_test)))
    print("max prob difference plain python vs sklearn: %.5f" % worst)
    print("vocab", len(vocab), "saved", OUT, "%.0f KB" % (OUT.stat().st_size / 1024))


if __name__ == "__main__":
    main()
