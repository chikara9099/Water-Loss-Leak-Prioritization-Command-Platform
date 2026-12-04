# Benchmark for the citizen-reports role (R3): TF-IDF vs multilingual sentence embeddings.
#
# Tasks, all scored against data/labels/report_labels.csv (evaluation-only labels):
#   T1 intent       5 classes (no_water, low_pressure, visible_leak, dirty_water, other)
#   T2 copies       is this pair the same complaint? (same cluster AND same intent, |dt| <= 6 h)
#   T3 location     DMA of the report (rules vs rules + fuzzy alias match)
#   T4 language     bn / en / banglish
# Baseline = the rule code in backend/app/intel/reports_nlp.py, run as the platform runs it.
#
# Leakage control: every CV split is grouped by cluster_id, so copies of one message never
# sit on both sides. Hyperparameters are picked by an inner grouped CV (nested CV).
#
# Run:  .venv/Scripts/python.exe experiments/reports_nlp/bench.py [--models a,b] [--quick]
import argparse
import json
import math
import re
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from rapidfuzz import fuzz
from sklearn.base import BaseEstimator, TransformerMixin, clone
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, average_precision_score, f1_score,
                             precision_recall_curve, roc_auc_score)
from sklearn.model_selection import GridSearchCV, StratifiedGroupKFold
from sklearn.naive_bayes import ComplementNB
from sklearn.neighbors import KNeighborsClassifier
from sklearn.pipeline import Pipeline
from sklearn.svm import SVC, LinearSVC
from scipy import sparse

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
CACHE.mkdir(exist_ok=True)
sys.path.insert(0, str(ROOT / "backend"))
from app.intel import loader  # noqa: E402
from app.intel import reports_nlp as rn  # noqa: E402

INTENTS = ["no_water", "low_pressure", "visible_leak", "dirty_water", "other"]
SEEDS = (0, 1, 2)
PAIR_WINDOW_H = 6.0

# name -> (hf id, prefix for every text). e5 wants "query: "; Qwen3 takes an instruction.
MODELS = {
    "minilm-l12": ("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", ""),
    "mpnet-base": ("sentence-transformers/paraphrase-multilingual-mpnet-base-v2", ""),
    "distiluse-v2": ("sentence-transformers/distiluse-base-multilingual-cased-v2", ""),
    "labse": ("sentence-transformers/LaBSE", ""),
    "e5-small": ("intfloat/multilingual-e5-small", "query: "),
    "e5-base": ("intfloat/multilingual-e5-base", "query: "),
    "bge-m3": ("BAAI/bge-m3", ""),
    "qwen3-0.6b": ("Qwen/Qwen3-Embedding-0.6B",
                   "Instruct: Identify the water-supply complaint type of this citizen report\nQuery: "),
    "bn-sbert": ("l3cube-pune/bengali-sentence-similarity-sbert", ""),
}


# ---------------------------------------------------------------- data

def load_data():
    r = pd.read_csv(ROOT / "data/generated/citizen_reports_extended.csv")
    lab = pd.read_csv(ROOT / "data/labels/report_labels.csv")
    d = r.merge(lab, on="report_id", how="inner").reset_index(drop=True)
    d["t"] = pd.to_datetime(d["ts"], utc=True)
    for c in ["landmark", "dma_id_hint", "duplicate_of", "true_dma_id"]:
        d[c] = [None if (isinstance(v, float) and math.isnan(v)) else v for v in d[c]]
    return d


# Data_Pack rows have no labels. Hand labels for a small external check (None = genuinely unclear).
EXTERNAL_INTENT = {
    "RPT-1001": "low_pressure", "RPT-1002": "low_pressure", "RPT-1003": "no_water",
    "RPT-1010": "low_pressure", "RPT-1020": "low_pressure",
    "RPT-B-0001": "no_water", "RPT-B-0002": "no_water", "RPT-B-0003": "no_water",
    "RPT-B-0004": "low_pressure", "RPT-B-0005": "no_water", "RPT-B-0006": None,
    "RPT-B-0007": "low_pressure", "RPT-B-0008": "no_water", "RPT-B-0009": None,
    "RPT-B-0010": "no_water",
}
# scenario B: the same "no water at Dhanmondi 27" message in Bangla, English and paraphrase
EXTERNAL_COPY_GROUP = {"RPT-B-0001", "RPT-B-0002", "RPT-B-0003", "RPT-B-0005", "RPT-B-0008", "RPT-B-0010"}


def load_external():
    rows = loader.load_base_reports() + loader.load_burst_reports()
    e = pd.DataFrame(rows)
    e["intent"] = e["report_id"].map(EXTERNAL_INTENT)
    return e


# ---------------------------------------------------------------- text variants

def alias_patterns():
    al = []
    for g in loader.load_gazetteer():
        al.extend(g["aliases"])
    return sorted({rn.normalize(a) for a in al}, key=len, reverse=True)


ALIASES_NORM = alias_patterns()


def mask_places(text, landmark=None):
    # drop gazetteer aliases and the report's own landmark field from the text
    t = rn.normalize(text)
    names = list(ALIASES_NORM)
    if isinstance(landmark, str) and landmark:
        names.append(rn.normalize(landmark))
    for a in sorted(set(names), key=len, reverse=True):
        if a:
            t = t.replace(a, " ")
    t = re.sub(r"\b\d+\b", " ", t)
    return re.sub(r"\s+", " ", t).strip() or rn.normalize(text)


def texts_for(df, variant):
    if variant == "raw":
        return df["text"].tolist()
    if variant == "norm":
        return [rn.normalize(t) for t in df["text"]]
    if variant == "masked":
        return [mask_places(t, lm) for t, lm in zip(df["text"], df["landmark"])]
    raise ValueError(variant)


# ---------------------------------------------------------------- embeddings (cached)

_LOADED = {}


def get_model(key):
    from sentence_transformers import SentenceTransformer
    if key not in _LOADED:
        _LOADED[key] = SentenceTransformer(MODELS[key][0], device="cpu")
    return _LOADED[key]


def embed(key, texts, tag):
    f = CACHE / ("%s__%s.npy" % (key, tag))
    if f.exists():
        e = np.load(f)
        if len(e) == len(texts):
            return e
    m = get_model(key)
    prefix = MODELS[key][1]
    e = m.encode([prefix + t for t in texts], batch_size=32, normalize_embeddings=True,
                 show_progress_bar=False, convert_to_numpy=True)
    np.save(f, e.astype(np.float32))
    return e


def latency_ms(key, texts):
    m = get_model(key)
    prefix = MODELS[key][1]
    m.encode([prefix + texts[0]])  # warm-up
    t = time.perf_counter()
    for x in texts[:40]:
        m.encode([prefix + x], normalize_embeddings=True)
    single = (time.perf_counter() - t) * 1000 / min(40, len(texts))
    t = time.perf_counter()
    m.encode([prefix + x for x in texts], batch_size=32, normalize_embeddings=True)
    batch = (time.perf_counter() - t) * 1000 / len(texts)
    return round(single, 1), round(batch, 2)


# ---------------------------------------------------------------- features on index arrays
# X is always an index array into the global corpus, so TF-IDF is fit on the train fold only
# and embeddings / hybrids share one CV loop.

CORPUS = {}  # "text": {variant: list}, "emb": {name: matrix}


class Feats(BaseEstimator, TransformerMixin):
    def __init__(self, tfidf=None, emb=None, emb_w=1.0, text_variant="norm"):
        self.tfidf = tfidf
        self.emb = emb
        self.emb_w = emb_w
        self.text_variant = text_variant

    def fit(self, idx, y=None):
        idx = np.asarray(idx).ravel()
        if self.tfidf:
            self.vec_ = make_vectorizer(self.tfidf)
            self.vec_.fit([CORPUS["text"][self.text_variant][i] for i in idx])
        return self

    def transform(self, idx):
        idx = np.asarray(idx).ravel()
        parts = []
        if self.tfidf:
            parts.append(self.vec_.transform([CORPUS["text"][self.text_variant][i] for i in idx]))
        if self.emb:
            parts.append(sparse.csr_matrix(CORPUS["emb"][self.emb][idx] * self.emb_w))
        x = sparse.hstack(parts).tocsr()
        return x if self.tfidf else x.toarray()


TFIDF_CONFIGS = {
    "char_wb(1,3)": dict(analyzer="char_wb", ngram_range=(1, 3)),
    "char_wb(2,4)": dict(analyzer="char_wb", ngram_range=(2, 4)),
    "char_wb(2,5)": dict(analyzer="char_wb", ngram_range=(2, 5)),
    "char_wb(3,5)": dict(analyzer="char_wb", ngram_range=(3, 5)),
    "char(2,5)": dict(analyzer="char", ngram_range=(2, 5)),
    "word(1,1)": dict(analyzer="word", ngram_range=(1, 1), token_pattern=r"(?u)\b\w+\b"),
    "word(1,2)": dict(analyzer="word", ngram_range=(1, 2), token_pattern=r"(?u)\b\w+\b"),
    "word(1,2)+char_wb(2,5)": "union",
}


class UnionVec:
    def __init__(self):
        self.w = TfidfVectorizer(**TFIDF_CONFIGS["word(1,2)"], sublinear_tf=True)
        self.c = TfidfVectorizer(**TFIDF_CONFIGS["char_wb(2,5)"], sublinear_tf=True)

    def fit(self, t):
        self.w.fit(t)
        self.c.fit(t)
        return self

    def transform(self, t):
        return sparse.hstack([self.w.transform(t), self.c.transform(t)]).tocsr()


def make_vectorizer(name):
    cfg = TFIDF_CONFIGS[name]
    if cfg == "union":
        return UnionVec()
    return TfidfVectorizer(**cfg, sublinear_tf=True, min_df=1)


# ---------------------------------------------------------------- T1 intent

def classifiers(dense):
    out = {
        "logreg": (LogisticRegression(max_iter=5000, class_weight="balanced"),
                   {"clf__C": [0.3, 1, 3, 10, 30, 100]}),
        "linsvc": (LinearSVC(class_weight="balanced"), {"clf__C": [0.03, 0.1, 0.3, 1, 3]}),
    }
    if dense:
        out["svc_rbf"] = (SVC(class_weight="balanced"), {"clf__C": [1, 3, 10, 30]})
        out["knn"] = (KNeighborsClassifier(metric="cosine", weights="distance"),
                      {"clf__n_neighbors": [1, 3, 5, 9]})
    else:
        out["cnb"] = (ComplementNB(), {"clf__alpha": [0.03, 0.1, 0.3, 1]})
    return out


def nested_cv(make_feats, clf, grid, y, groups, extra_grid=None, seeds=SEEDS):
    # returns macro-F1 and accuracy per seed (predictions pooled over the 5 outer folds)
    n = len(y)
    f1s, accs, chosen = [], [], []
    pipe = Pipeline([("feats", make_feats()), ("clf", clf)])
    g = dict(grid)
    if extra_grid:
        g.update(extra_grid)
    for seed in seeds:
        pred = np.empty(n, dtype=object)
        outer = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=seed)
        idx = np.arange(n).reshape(-1, 1)
        for tr, te in outer.split(idx, y, groups):
            inner = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=seed)
            gs = GridSearchCV(clone(pipe), g, cv=inner, scoring="f1_macro", n_jobs=1)
            gs.fit(idx[tr], y[tr], groups=groups[tr])
            pred[te] = gs.predict(idx[te])
            chosen.append(gs.best_params_)
        f1s.append(f1_score(y, pred, average="macro"))
        accs.append(accuracy_score(y, pred))
    return {"macro_f1": round(float(np.mean(f1s)), 4), "macro_f1_sd": round(float(np.std(f1s)), 4),
            "acc": round(float(np.mean(accs)), 4), "params": most_common(chosen)}


def most_common(dicts):
    seen = {}
    for d in dicts:
        k = json.dumps(d, sort_keys=True, default=str)
        seen[k] = seen.get(k, 0) + 1
    return json.loads(max(seen, key=seen.get))


def rule_intent(text):
    s = rn.symptom_of(text)
    return s if s in ("no_water", "low_pressure", "visible_leak") else "other"


def shift_eval(make_feats, clf, params, y, origin):
    # train on one text origin (template / llm), test on the other: robustness to wording
    out = {}
    for a, b in (("template", "llm"), ("llm", "template")):
        tr, te = np.where(origin == a)[0], np.where(origin == b)[0]
        pipe = Pipeline([("feats", make_feats()), ("clf", clone(clf))]).set_params(**params)
        pipe.fit(tr.reshape(-1, 1), y[tr])
        out["%s->%s" % (a, b)] = round(f1_score(y[te], pipe.predict(te.reshape(-1, 1)), average="macro"), 4)
    return out


# zero-shot: nearest hand-written class description (no training data)
PROTOTYPES = {
    "no_water": ["no water supply at home, the tap is dry", "পানি নেই, লাইনে পানি আসছে না",
                 "pani nai, line e pani ashe na", "water has not come since morning"],
    "low_pressure": ["very low water pressure, only a trickle", "পানির চাপ খুব কম",
                     "pani r chap khub kom", "water does not reach the upper floor"],
    "visible_leak": ["pipe burst, water leaking and flowing on the road", "পাইপ ফেটে রাস্তায় পানি পড়ছে",
                     "pipe fete pani porche, line leak"],
    "dirty_water": ["dirty smelly muddy tap water", "পানি ময়লা, দুর্গন্ধ", "pani moyla, gondho ashe"],
    "other": ["rain waterlogging on the road", "electricity outage", "garbage is not collected",
              "wrong water bill, meter reading", "new water connection request", "gas pressure is low",
              "drain is overflowing", "mosquito problem", "street light is broken",
              "বৃষ্টিতে রাস্তায় পানি জমেছে", "বিদ্যুৎ নেই", "গ্যাসের চাপ নেই"],
}


def zero_shot(key, E, variant_tag):
    labels, protos = [], []
    for c, ps in PROTOTYPES.items():
        labels += [c] * len(ps)
        protos += ps
    P = embed(key, protos, "protos")
    sim = E @ P.T
    labels = np.array(labels)
    out = []
    for row in sim:
        best = {}
        for c in INTENTS:
            best[c] = row[labels == c].max()
        out.append(max(best, key=best.get))
    return np.array(out)


# ---------------------------------------------------------------- T2 copies

def pair_table(d):
    t = d["t"].astype("int64").to_numpy() / 3.6e12
    i, j = np.triu_indices(len(d), 1)
    keep = np.abs(t[i] - t[j]) <= PAIR_WINDOW_H
    i, j = i[keep], j[keep]
    same_cl = d["cluster_id"].to_numpy()[i] == d["cluster_id"].to_numpy()[j]
    same_int = d["intent"].to_numpy()[i] == d["intent"].to_numpy()[j]
    # same cluster but different intent: not a "copy", and text cannot be expected to tell: drop
    keep2 = ~(same_cl & ~same_int)
    i, j = i[keep2], j[keep2]
    y = (same_cl & same_int)[keep2].astype(int)
    lang = d["true_language"].to_numpy()
    cross = lang[i] != lang[j]
    return i, j, y, cross


def pair_scores_tfidf_module(texts):
    v = rn.tfidf_vectors(texts)
    return lambda i, j: np.array([rn.cosine(v[a], v[b]) for a, b in zip(i, j)])


def pair_scores_matrix(M):
    return lambda i, j: np.asarray((M[i].multiply(M[j]).sum(1) if sparse.issparse(M) else (M[i] * M[j]).sum(1))).ravel()


def copy_metrics(scores, y, cross):
    ap = average_precision_score(y, scores)
    auc = roc_auc_score(y, scores)
    p, r, th = precision_recall_curve(y, scores)
    f = 2 * p * r / np.maximum(p + r, 1e-9)
    k = int(np.nanargmax(f[:-1]))
    thr = float(th[k])
    pred = scores >= thr
    xr = pred[(y == 1) & cross].mean() if ((y == 1) & cross).any() else float("nan")
    # recall at precision >= 0.95 (the safe operating point: never merge different complaints)
    ok = p[:-1] >= 0.95
    r95 = float(r[:-1][ok].max()) if ok.any() else 0.0
    return {"ap": round(ap, 4), "auc": round(auc, 4), "best_f1": round(float(f[k]), 4),
            "thr": round(thr, 3), "p": round(float(p[k]), 3), "r": round(float(r[k]), 3),
            "recall_at_p95": round(r95, 3), "crossling_recall": round(float(xr), 3)}


def bcubed(pred_labels, true_labels):
    n = len(pred_labels)
    P = R = 0.0
    for a in range(n):
        same_p = pred_labels == pred_labels[a]
        same_t = true_labels == true_labels[a]
        both = (same_p & same_t).sum()
        P += both / same_p.sum()
        R += both / same_t.sum()
    P, R = P / n, R / n
    return round(P, 4), round(R, 4), round(2 * P * R / (P + R), 4)


def union_find_groups(n, i, j, s, thr):
    parent = list(range(n))

    def root(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, v in zip(i, j, s):
        if v >= thr:
            ra, rb = root(a), root(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    return np.array([root(x) for x in range(n)])


def pairs_all_window(d):
    t = d["t"].astype("int64").to_numpy() / 3.6e12
    i, j = np.triu_indices(len(d), 1)
    keep = np.abs(t[i] - t[j]) <= PAIR_WINDOW_H
    return i[keep], j[keep]


# ---------------------------------------------------------------- T3 location

def fuzzy_locate(text, aliases, cutoff=88):
    # whole-token fuzzy match on Latin aliases, for spelling variants ("Beri Bandh", "dhanmondy")
    t = rn.normalize(text)
    words = t.split()
    hits = set()
    for alias, dma_id, _ in aliases:
        if not alias.isascii() or len(alias) < 5:
            continue
        k = len(alias.split())
        for s in range(len(words) - k + 1):
            if fuzz.ratio(" ".join(words[s:s + k]), alias) >= cutoff:
                hits.add(dma_id)
    return sorted(hits)


def run_location(d):
    gaz, master = loader.load_gazetteer(), loader.load_dma_master()
    aliases = rn.build_alias_list(gaz)
    rows = []
    for r in d.to_dict("records"):
        # pandas 3 keeps missing strings as NaN; the rule code expects None
        rep = {k: (None if pd.isna(r[k]) else r[k]) for k in ["report_id", "text", "landmark", "dma_id_hint", "duplicate_of"]}
        rep["lat"] = None if pd.isna(r["lat"]) else float(r["lat"])
        rep["lon"] = None if pd.isna(r["lon"]) else float(r["lon"])
        loc = rn.locate(rep, aliases, master)
        nohint = dict(rep, dma_id_hint=None)
        loc_t = rn.locate(nohint, aliases, master)
        fz = loc_t["dma_id"]
        if fz is None:
            c = fuzzy_locate(rep["text"], aliases)
            if len(c) == 1:
                fz = c[0]
        # text-first: trust the place named in the text over a conflicting hint
        tf = loc_t["dma_id"] if (loc_t["method"] == "text_alias" and not loc_t["approximate"]) else loc["dma_id"]
        rows.append({"true": None if pd.isna(r["true_dma_id"]) else r["true_dma_id"], "rule": loc["dma_id"], "rule_review": loc["needs_review"],
                     "text_only": loc_t["dma_id"], "text_fuzzy": fz, "text_first": tf,
                     "label_review": bool(r["needs_review"])})
    x = pd.DataFrame(rows)
    has = x["true"].notna()
    out = {}
    for c in ["rule", "text_only", "text_fuzzy", "text_first"]:
        assigned = x[c].notna()
        out[c] = {"coverage": round(float((assigned & has).sum() / has.sum()), 4),
                  "precision_when_assigned": round(float((x[c] == x["true"])[assigned & has].mean()), 4),
                  "accuracy": round(float((x[c] == x["true"])[has].mean()), 4),
                  "wrong_assignments": int(((x[c] != x["true"]) & assigned & has).sum()),
                  "assigned_out_of_coverage": int((assigned & ~has).sum())}
    # review flag vs label
    rv = (x["rule"].isna()) | x["rule_review"]
    out["review_flag"] = {"precision": round(float(x["label_review"][rv].mean()), 4),
                          "recall": round(float(rv[x["label_review"]].mean()), 4)}
    return out


# ---------------------------------------------------------------- T4 language

def run_language(d):
    y = d["true_language"].to_numpy()

    def rule(t):
        lab = rn.detect_language(t)
        if lab == "mixed":
            return "bn" if rn.bangla_share(t) >= 0.5 else "banglish"
        return lab
    rp = np.array([rule(t) for t in d["text"]])
    out = {"rule_acc": round(accuracy_score(y, rp), 4), "rule_macro_f1": round(f1_score(y, rp, average="macro"), 4)}
    res = nested_cv(lambda: Feats(tfidf="char_wb(1,3)", text_variant="raw"),
                    LogisticRegression(max_iter=5000, class_weight="balanced"), {"clf__C": [1, 10, 100]},
                    y, d["cluster_id"].to_numpy())
    out["tfidf_char_lr"] = res
    out["label_column_acc"] = round(float((d["language"].replace({"mixed": "banglish"}) == d["true_language"]).mean()), 4)
    return out


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--quick", action="store_true", help="one seed, fewer configs")
    args = ap.parse_args()
    global SEEDS
    if args.quick:
        SEEDS = (0,)
    models = [m for m in args.models.split(",") if m]

    d = load_data()
    ext = load_external()
    y = d["intent"].to_numpy()
    groups = d["cluster_id"].to_numpy()
    origin = d["text_origin"].to_numpy()
    res = {"n_reports": len(d), "intent_counts": d["intent"].value_counts().to_dict()}

    # corpus = labelled reports then external rows (external never used in CV)
    all_text = pd.concat([d[["text", "landmark"]], ext[["text", "landmark"]]], ignore_index=True)
    n = len(d)
    CORPUS["text"] = {v: texts_for(all_text, v) for v in ("raw", "norm", "masked")}
    CORPUS["emb"] = {}

    # ---- T1 rule baseline
    rp = np.array([rule_intent(t) for t in d["text"]])
    res["t1_rule"] = {"macro_f1": round(f1_score(y, rp, average="macro"), 4), "acc": round(accuracy_score(y, rp), 4)}
    print("T1 rule", res["t1_rule"], flush=True)

    # ---- T1 TF-IDF
    res["t1_tfidf"] = {}
    for variant in ("norm", "masked"):
        for cfg in TFIDF_CONFIGS:
            for cname, (clf, grid) in classifiers(dense=False).items():
                if args.quick and cname != "logreg":
                    continue
                r = nested_cv(lambda cfg=cfg, variant=variant: Feats(tfidf=cfg, text_variant=variant), clf, grid, y, groups)
                key = "%s|%s|%s" % (variant, cfg, cname)
                res["t1_tfidf"][key] = r
                print("T1 tfidf", key, r["macro_f1"], r["acc"], flush=True)
    best_tfidf = max(res["t1_tfidf"], key=lambda k: res["t1_tfidf"][k]["macro_f1"])
    bt_variant, bt_cfg, bt_clf = best_tfidf.split("|")

    # ---- embeddings
    res["t1_emb"], res["latency"], res["zero_shot"], res["t1_hybrid"] = {}, {}, {}, {}
    for key in models:
        try:
            for variant in ("raw", "masked"):
                E = embed(key, CORPUS["text"][variant], variant)
                CORPUS["emb"]["%s:%s" % (key, variant)] = E
        except Exception as ex:  # a model that fails to load is reported, not fatal
            print("SKIP", key, type(ex).__name__, str(ex)[:200], flush=True)
            res["t1_emb"][key] = {"error": str(ex)[:200]}
            continue
        res["latency"][key] = latency_ms(key, CORPUS["text"]["raw"][:64])
        zs = zero_shot(key, CORPUS["emb"]["%s:raw" % key][:n], "raw")
        res["zero_shot"][key] = {"macro_f1": round(f1_score(y, zs, average="macro"), 4), "acc": round(accuracy_score(y, zs), 4)}
        for variant in ("raw", "masked"):
            ek = "%s:%s" % (key, variant)
            for cname, (clf, grid) in classifiers(dense=True).items():
                if args.quick and cname not in ("logreg",):
                    continue
                r = nested_cv(lambda ek=ek: Feats(emb=ek), clf, grid, y, groups)
                res["t1_emb"]["%s|%s|%s" % (key, variant, cname)] = r
                print("T1 emb", key, variant, cname, r["macro_f1"], r["acc"], flush=True)
            # hybrid: best TF-IDF features + embedding, one logistic regression, emb weight tuned
            r = nested_cv(lambda ek=ek: Feats(tfidf=bt_cfg, emb=ek, text_variant=bt_variant),
                          LogisticRegression(max_iter=5000, class_weight="balanced"),
                          {"clf__C": [1, 3, 10, 30]}, y, groups, extra_grid={"feats__emb_w": [0.5, 1, 2, 4]})
            res["t1_hybrid"]["%s+%s|%s" % (best_tfidf, key, variant)] = r
            print("T1 hybrid", key, variant, r["macro_f1"], r["acc"], r["params"], flush=True)
        print("zero-shot", key, res["zero_shot"][key], "latency ms (single, batched)", res["latency"][key], flush=True)

    # ---- T1 robustness + external check for the leaders of each family
    leaders = {"tfidf": best_tfidf}
    emb_ok = {k: v for k, v in res["t1_emb"].items() if "macro_f1" in v}
    if emb_ok:
        leaders["embedding"] = max(emb_ok, key=lambda k: emb_ok[k]["macro_f1"])
    if res["t1_hybrid"]:
        leaders["hybrid"] = max(res["t1_hybrid"], key=lambda k: res["t1_hybrid"][k]["macro_f1"])
    if "minilm-l12" in models and "minilm-l12" not in leaders.get("embedding", ""):
        mk = {k: v for k, v in emb_ok.items() if k.startswith("minilm-l12|")}
        if mk:
            leaders["minilm"] = max(mk, key=lambda k: mk[k]["macro_f1"])
    res["t1_leaders"] = {}
    ext_idx = np.arange(n, n + len(ext))
    ext_lab = ext["intent"].to_numpy()
    has_lab = np.array([v is not None for v in ext_lab])
    for fam, k in leaders.items():
        if fam == "tfidf":
            variant, cfg, cname = k.split("|")
            mf = lambda: Feats(tfidf=cfg, text_variant=variant)
            clf = classifiers(False)[cname][0]
            params = res["t1_tfidf"][k]["params"]
        elif fam in ("embedding", "minilm"):
            key, variant, cname = k.split("|")
            mf = lambda: Feats(emb="%s:%s" % (key, variant))
            clf = classifiers(True)[cname][0]
            params = res["t1_emb"][k]["params"]
        else:
            left, variant = k.rsplit("|", 1)
            key = left.split("+")[-1]
            mf = lambda: Feats(tfidf=bt_cfg, emb="%s:%s" % (key, variant), text_variant=bt_variant)
            clf = LogisticRegression(max_iter=5000, class_weight="balanced")
            params = res["t1_hybrid"][k]["params"]
        shift = shift_eval(mf, clf, params, y, origin)
        pipe = Pipeline([("feats", mf()), ("clf", clone(clf))]).set_params(**params)
        pipe.fit(np.arange(n).reshape(-1, 1), y)
        ep = pipe.predict(ext_idx.reshape(-1, 1))
        res["t1_leaders"][fam] = {"config": k, "shift_macro_f1": shift,
                                  "external_acc": round(float((ep[has_lab] == ext_lab[has_lab]).mean()), 4),
                                  "external_pred": dict(zip(ext["report_id"], ep.tolist()))}
        print("leader", fam, k, shift, res["t1_leaders"][fam]["external_acc"], flush=True)
    rule_ext = np.array([rule_intent(t) for t in ext["text"]])
    res["t1_rule"]["external_acc"] = round(float((rule_ext[has_lab] == ext_lab[has_lab]).mean()), 4)
    tr, te = np.where(origin == "llm")[0], np.where(origin == "template")[0]
    res["t1_rule"]["on_llm_text_macro_f1"] = round(f1_score(y[tr], rp[tr], average="macro"), 4)
    res["t1_rule"]["on_template_text_macro_f1"] = round(f1_score(y[te], rp[te], average="macro"), 4)

    # ---- T2 copy detection
    i, j, yp, cross = pair_table(d)
    res["t2_pairs"] = {"pairs": int(len(yp)), "positives": int(yp.sum()), "cross_lingual_positives": int((yp & cross).sum())}
    res["t2"] = {}
    texts = CORPUS["text"]["raw"][:n]
    sims = {"module_char3_tfidf": pair_scores_tfidf_module(texts)(i, j)}
    for cfg in ("char_wb(2,5)", "char_wb(3,5)", "word(1,2)", "word(1,2)+char_wb(2,5)"):
        v = make_vectorizer(cfg).fit(CORPUS["text"]["norm"][:n])
        M = v.transform(CORPUS["text"]["norm"][:n])
        from sklearn.preprocessing import normalize as l2
        sims["tfidf_" + cfg] = pair_scores_matrix(l2(M))(i, j)
    for key in models:
        ek = "%s:raw" % key
        if ek in CORPUS["emb"]:
            E = CORPUS["emb"][ek][:n]
            sims["emb_" + key] = pair_scores_matrix(E)(i, j)
    tf_best = max((k for k in sims if k.startswith("tfidf_") or k.startswith("module")),
                  key=lambda k: average_precision_score(yp, sims[k]))
    for key in models:
        if "emb_" + key in sims:
            for w in (0.3, 0.5, 0.7):
                sims["hyb%.1f_%s+%s" % (w, tf_best, key)] = w * sims[tf_best] + (1 - w) * sims["emb_" + key]
    for k, s in sims.items():
        res["t2"][k] = copy_metrics(s, yp, cross)
        print("T2", k, res["t2"][k], flush=True)

    # end to end: union-find at each method's best-F1 threshold, B-cubed vs message clusters
    msg_cluster = (d["cluster_id"] + "|" + d["intent"]).to_numpy()
    ia, ja = pairs_all_window(d)
    res["t2_bcubed"] = {}
    pos = {(a, b): k for k, (a, b) in enumerate(zip(i, j))}
    for k, s in sims.items():
        full = np.zeros(len(ia))
        for q, (a, b) in enumerate(zip(ia, ja)):
            if (a, b) in pos:
                full[q] = s[pos[(a, b)]]
            else:  # same cluster, different intent pair: score it too (it is part of the stream)
                full[q] = np.nan
        # nan pairs: recompute directly
        miss = np.isnan(full)
        if miss.any():
            if k == "module_char3_tfidf":
                full[miss] = pair_scores_tfidf_module(texts)(ia[miss], ja[miss])
            elif k.startswith("emb_"):
                E = CORPUS["emb"]["%s:raw" % k[4:]][:n]
                full[miss] = (E[ia[miss]] * E[ja[miss]]).sum(1)
            else:
                full[miss] = 0.0
        thr = res["t2"][k]["thr"]
        g = union_find_groups(n, ia, ja, full, thr)
        res["t2_bcubed"][k] = dict(zip(("P", "R", "F1"), bcubed(g, msg_cluster)))
    res["t2_bcubed"]["module_at_0.8"] = dict(zip(("P", "R", "F1"),
                                              bcubed(union_find_groups(n, i, j, sims["module_char3_tfidf"], 0.8), msg_cluster)))

    # scenario B: which copies does each method link?
    res["t2_scenario_b"] = {}
    b = ext[ext["report_id"].str.startswith("RPT-B")].reset_index(drop=True)
    bi = np.arange(n, n + len(ext))[ext["report_id"].str.startswith("RPT-B").to_numpy()]
    ii, jj = np.triu_indices(len(b), 1)
    truth = np.array([(b.report_id[a] in EXTERNAL_COPY_GROUP) and (b.report_id[c] in EXTERNAL_COPY_GROUP) for a, c in zip(ii, jj)])
    for k in ["module_char3_tfidf"] + ["emb_" + m for m in models if "emb_" + m in sims]:
        if k == "module_char3_tfidf":
            v = rn.tfidf_vectors(b["text"].tolist())
            s = np.array([rn.cosine(v[a], v[c]) for a, c in zip(ii, jj)])
            thr = 0.8
        else:
            E = CORPUS["emb"]["%s:raw" % k[4:]][bi]
            s = (E[ii] * E[jj]).sum(1)
            thr = res["t2"][k]["thr"]
        pr = s >= thr
        g = union_find_groups(len(b), ii, jj, s, thr)
        res["t2_scenario_b"][k] = {"thr": thr, "pair_tp": int((pr & truth).sum()), "pair_fp": int((pr & ~truth).sum()),
                                   "pair_fn": int((~pr & truth).sum()), "distinct_messages": int(len(set(g)))}

    # ---- T3, T4
    if not args.quick:
        res["t3_location"] = run_location(d)
        print("T3", res["t3_location"], flush=True)
        res["t4_language"] = run_language(d)
        print("T4", res["t4_language"], flush=True)

    out = HERE / ("results_quick.json" if args.quick else "results.json")
    out.write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
