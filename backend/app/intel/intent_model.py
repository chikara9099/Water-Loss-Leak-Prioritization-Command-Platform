# Intent model for citizen reports: TF-IDF char_wb(3,5) on place-masked text + logistic regression.
# Trained with sklearn by scripts/train_intent.py and saved as a JSON file, so running it
# needs only plain Python. If the file is missing the reports role uses the old rules.
import json
import math
import os
import re
from pathlib import Path

MODEL_DIR = Path(__file__).resolve().parent / "models"
MODEL_FILE = Path(os.environ.get("INTENT_MODEL", MODEL_DIR / "intent-tfidf-1.0.json"))

loaded = {"model": None, "tried": False, "error": None}


def char_wb_ngrams(text, low, high):
    # same as sklearn analyzer="char_wb"
    grams = []
    for w in text.split():
        w = " " + w + " "
        for n in range(low, high + 1):
            offset = 0
            grams.append(w[offset:offset + n])
            while offset + n < len(w):
                offset += 1
                grams.append(w[offset:offset + n])
            if offset == 0:
                break
    return grams


def mask_places(text, alias_names, landmark=None):
    # text must already be normalized. Removes place names and numbers, same as the experiment
    t = text
    names = list(alias_names)
    if landmark:
        names.append(landmark)
    for a in sorted(set(names), key=len, reverse=True):
        if a:
            t = t.replace(a, " ")
    t = re.sub(r"\b\d+\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or text


def load(path=None):
    p = Path(path) if path else MODEL_FILE
    try:
        with open(p, encoding="utf-8") as f:
            model = json.load(f)
        loaded["model"] = model
        loaded["error"] = None
    except (OSError, ValueError) as e:
        loaded["model"] = None
        loaded["error"] = str(e)
    loaded["tried"] = True
    return loaded["model"]


def get_model():
    if not loaded["tried"]:
        load()
    return loaded["model"]


def unload():
    # used by tests and the model-down demo
    loaded["model"] = None
    loaded["tried"] = True
    loaded["error"] = "unloaded"


def status():
    m = get_model()
    if m is None:
        return {"loaded": False, "version": None, "fallback": "rules", "error": loaded["error"]}
    return {"loaded": True, "version": m["version"], "classes": m["classes"], "trained_on": m["trained_on"]}


def predict(masked_text):
    m = get_model()
    if m is None:
        return None
    low, high = m["ngram_range"]
    counts = {}
    for g in char_wb_ngrams(masked_text.lower(), low, high):
        if g in m["vocab"]:
            counts[g] = counts.get(g, 0) + 1
    values = {}
    for g, c in counts.items():
        tf = 1 + math.log(c) if m["sublinear_tf"] else c
        values[g] = tf * m["vocab"][g][0]
    size = math.sqrt(sum(v * v for v in values.values())) or 1.0

    scores = list(m["intercept"])
    for g, v in values.items():
        weights = m["vocab"][g][1]
        for k in range(len(scores)):
            scores[k] += weights[k] * v / size
    top = max(scores)
    exps = [math.exp(s - top) for s in scores]
    total = sum(exps)
    probs = {c: e / total for c, e in zip(m["classes"], exps)}
    best = max(probs, key=probs.get)
    return {"intent": best, "probability": round(probs[best], 3),
            "probs": {c: round(p, 3) for c, p in probs.items()}}
