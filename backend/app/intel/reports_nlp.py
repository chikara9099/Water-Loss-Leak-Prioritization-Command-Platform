# R3: Citizen reports role (Bangla / English / Banglish).
# Finds the DMA of each report, its symptom and language, groups copies of the
# same message, and turns what is left into a damped report signal per DMA.
import math
import re
import unicodedata
from datetime import datetime, timezone

from app.intel import intent_model

ROLE_VERSION = "reports-1.2"

BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
# Bangla endings that can stick to a place name: বেড়িবাধে, ২৭-এ, ১২তে
BN_SUFFIXES = ["ে", "এ", "তে", "র", "য়", "য়"]

BANGLISH_WORDS = {"pani", "kom", "nai", "nei", "e", "matro", "chap", "ase", "na", "ashe", "te", "jonno", "khub"}

# symptom words in three scripts
CONCEPTS = {
    "water": ["পানি", "জল", "pani", "water", "wasa line"],
    "none": ["নেই", "নাই", "আসে না", "nai", "nei", "no water", "dry", "ase na"],
    "pressure": ["চাপ", "pressure", "chap", "shower"],
    "low": ["কম", "low", "kom", "trickle"],
    "flood": ["জলাবদ্ধতা", "waterlogging", "jolaboddhota", "flood"],
    "leak": ["লিক", "leak", "pipe fata", "পাইপ ফাটা", "burst"],
}

CHANNEL_WEIGHT = {"social": 0.5, "app": 1.0, "call_center": 1.0, "ward_booth": 1.0}

COPY_SIMILARITY = 0.8      # cosine on char 3-grams to call two texts the same message
INCIDENT_MINUTES = 30      # same DMA + same symptom inside this window = one incident
HALF_LIFE_HOURS = 12.0     # report weight halves every 12 hours
LIST_WINDOW_HOURS = 168.0  # reports of the last 7 days are read, located and listed
SCORE_WINDOW_HOURS = 72.0  # only the last 3 days count in the score; older ones are history
SCORE_SCALE = 2.5
NEAREST_KM = 1.5
UNSURE_PROBABILITY = 0.5   # model answers below this count as unclear (half weight, review)

# big areas that the gazetteer maps to one small DMA. A match on these alone is only approximate.
BROAD_PLACES = ["mohammadpur", "মোহাম্মদপুর", "dhanmondi", "ধানমন্ডি", "uttara"]


def parse_ts(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def normalize(text):
    text = unicodedata.normalize("NFC", text or "")
    text = text.lower().translate(BN_DIGITS)
    text = re.sub(r"[-_/,.;:!?()\"'।]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------- language ----------

def bangla_share(text):
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    bn = sum(1 for ch in letters if "ঀ" <= ch <= "৿")
    return bn / len(letters)


def detect_language(text):
    share = bangla_share(text)
    if share > 0.8:
        return "bn"
    if share > 0.2:
        return "mixed"
    words = set(normalize(text).split())
    if len(words & BANGLISH_WORDS) >= 2:
        return "banglish"
    return "en"


def label_is_wrong(label, detected):
    if detected == "banglish":
        return label != "mixed"
    return label != detected


# ---------- location ----------

def build_alias_list(gazetteer):
    aliases = []
    for g in gazetteer:
        for a in g["aliases"]:
            aliases.append((normalize(a), g["dma_id"], g["landmark"]))
    # longest first, so "mirpur 12" wins over a shorter alias
    aliases.sort(key=lambda x: -len(x[0]))
    return aliases


def ends_cleanly(rest):
    if rest == "" or rest.startswith(" "):
        return True
    for sfx in BN_SUFFIXES:
        if rest.startswith(sfx) and (rest[len(sfx):] == "" or rest[len(sfx):].startswith(" ")):
            return True
    return False


def find_aliases(text, aliases):
    # whole-word matches only, numbers must match exactly
    t = " " + normalize(text) + " "
    hits = []
    for alias, dma_id, landmark in aliases:
        start = 0
        while True:
            i = t.find(" " + alias, start)
            if i < 0:
                break
            end = i + 1 + len(alias)
            if ends_cleanly(t[end:]):
                next_word = t[end:].split()[0] if t[end:].split() else ""
                approximate = next_word.isdigit() or alias in BROAD_PLACES
                hits.append({"alias": alias, "dma_id": dma_id, "landmark": landmark, "approximate": approximate})
                # blank it out so a shorter alias inside it is not matched again
                t = t[:i + 1] + " " * len(alias) + t[end:]
            start = end
    return hits


def ambiguous_words(aliases):
    # first words shared by aliases of different DMAs, like "mirpur"
    owners = {}
    for alias, dma_id, _ in aliases:
        first = alias.split()[0]
        if first != alias:
            owners.setdefault(first, set()).add(dma_id)
    return {w: sorted(d) for w, d in owners.items() if len(d) >= 2}


def distance_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def locate(report, aliases, master):
    notes = []
    text_hits = find_aliases(report["text"], aliases)
    text_dmas = sorted({h["dma_id"] for h in text_hits})
    # approximate only if every place found is broad or partial
    approximate = len(text_hits) > 0 and all(h["approximate"] for h in text_hits)

    hint = report.get("dma_id_hint")
    if hint and hint not in master:
        notes.append("dma_id_hint %s not in master, ignored" % hint)
        hint = None

    if hint:
        if text_dmas and hint not in text_dmas:
            # the experiment showed every wrong DMA came from a hint that disagrees with the text.
            # One exact place in the text wins over the hint, and a person checks it.
            if len(text_dmas) == 1 and not approximate:
                notes.append("text names %s but hint says %s, text used" % (text_dmas[0], hint))
                return {"dma_id": text_dmas[0], "method": "text_over_hint", "approximate": False,
                        "needs_review": True, "hint_disagrees": True, "candidates": sorted([hint, text_dmas[0]]),
                        "notes": notes}
            # a broad place in the text that the landmark field backs up also beats the hint
            lm_dmas = sorted({h["dma_id"] for h in find_aliases(report["landmark"], aliases)}) if report.get("landmark") else []
            if len(text_dmas) == 1 and lm_dmas == text_dmas:
                notes.append("text and landmark say %s but hint says %s, text used" % (text_dmas[0], hint))
                return {"dma_id": text_dmas[0], "method": "text_over_hint", "approximate": False,
                        "needs_review": True, "hint_disagrees": True, "candidates": sorted([hint, text_dmas[0]]),
                        "notes": notes}
            notes.append("text mentions %s but hint says %s" % (",".join(text_dmas), hint))
            return {"dma_id": hint, "method": "hint", "approximate": False, "needs_review": True,
                    "hint_disagrees": True, "candidates": sorted(set(text_dmas + [hint])), "notes": notes}
        return {"dma_id": hint, "method": "hint", "approximate": False, "needs_review": False,
                "hint_disagrees": False, "candidates": [], "notes": notes}

    if len(text_dmas) == 1:
        return {"dma_id": text_dmas[0], "method": "text_alias", "approximate": approximate,
                "needs_review": approximate, "hint_disagrees": False, "candidates": [], "notes": notes}
    if len(text_dmas) > 1:
        return {"dma_id": None, "method": "none", "approximate": False, "needs_review": True,
                "hint_disagrees": False, "candidates": text_dmas, "notes": notes + ["text mentions more than one DMA"]}

    if report.get("landmark"):
        lm_dmas = sorted({h["dma_id"] for h in find_aliases(report["landmark"], aliases)})
        if len(lm_dmas) == 1:
            return {"dma_id": lm_dmas[0], "method": "landmark_field", "approximate": False,
                    "needs_review": False, "hint_disagrees": False, "candidates": [], "notes": notes}

    if report.get("lat") is not None and report.get("lon") is not None:
        best, best_km = None, None
        for dma_id, m in master.items():
            km = distance_km(report["lat"], report["lon"], m["lat"], m["lon"])
            if best_km is None or km < best_km:
                best, best_km = dma_id, km
        if best_km is not None and best_km <= NEAREST_KM:
            # a point near a centroid is only a guess, so a person checks it
            return {"dma_id": best, "method": "nearest_centroid", "approximate": True,
                    "needs_review": True, "hint_disagrees": False, "candidates": [],
                    "notes": notes + ["%.1f km from centroid" % best_km]}

    candidates = []
    words = normalize(report["text"]).split()
    for w, dmas in ambiguous_words(aliases).items():
        if w in words:
            candidates.extend(dmas)
    if candidates:
        notes.append("place name is ambiguous")
    return {"dma_id": None, "method": "none", "approximate": False, "needs_review": True,
            "hint_disagrees": False, "candidates": sorted(set(candidates)), "notes": notes}


# ---------- symptom ----------

def concepts_in(text):
    t = " " + normalize(text) + " "
    found = set()
    for name, words in CONCEPTS.items():
        for w in words:
            if w.isascii():
                # latin words must be whole words: "flow" is not "low"
                if re.search(r"\b" + re.escape(w) + r"\b", t):
                    found.add(name)
            elif w in t:
                # bangla endings stick to the word, so a plain search is fine
                found.add(name)
    return found


def symptom_of(text):
    c = concepts_in(text)
    if "flood" in c:
        return "ambiguous"
    if "leak" in c:
        return "visible_leak"
    if "none" in c:
        return "no_water"
    if "low" in c or "pressure" in c:
        return "low_pressure"
    return "unclear"


def supply_symptom(text):
    # keyword symptom without the flood check: is there any water-supply word at all?
    c = concepts_in(text)
    if "leak" in c:
        return "visible_leak"
    if "none" in c:
        return "no_water"
    if "low" in c or "pressure" in c:
        return "low_pressure"
    return None


def intent_of(report, alias_names):
    # trained model first (TF-IDF + logistic regression on place-masked text), rules when it is missing
    rule = symptom_of(report["text"])
    text = normalize(report["text"])
    landmark = normalize(report["landmark"]) if report.get("landmark") else None
    guess = intent_model.predict(intent_model.mask_places(text, alias_names, landmark))
    if guess is None:
        return {"symptom": rule, "method": "rules", "probability": None, "model_guess": None,
                "unsure": rule in ("ambiguous", "unclear"), "note": None}

    out = {"symptom": guess["intent"], "method": intent_model.get_model()["version"],
           "probability": guess["probability"], "model_guess": guess["intent"], "unsure": False, "note": None}
    if guess["intent"] == "other":
        # the model may not silence a report that has clear water-supply words
        words = supply_symptom(report["text"])
        if words:
            out["symptom"] = "ambiguous" if rule == "ambiguous" else words
            out["unsure"] = True
            out["note"] = "model says not a supply issue, but the text has %s words" % words
        elif guess["probability"] < UNSURE_PROBABILITY:
            out["symptom"] = "unclear"
            out["unsure"] = True
            out["note"] = "model unsure (other %.2f)" % guess["probability"]
    elif guess["probability"] < UNSURE_PROBABILITY:
        out["symptom"] = "unclear"
        out["unsure"] = True
        out["note"] = "model unsure (%s %.2f)" % (guess["intent"], guess["probability"])
    return out


def review_reasons(loc, intent):
    reasons = []
    if loc["dma_id"] is None:
        reasons.append("no DMA found")
        if len(loc["candidates"]) > 1:
            reasons.append("several candidate DMAs")
    if loc.get("hint_disagrees"):
        reasons.append("dma_id_hint disagrees with the text")
    if loc["method"] == "nearest_centroid":
        reasons.append("DMA guessed from the nearest centroid")
    elif loc["approximate"]:
        reasons.append("place is broad or partial")
    if intent["unsure"]:
        reasons.append("intent unsure")
    return reasons


def clarity_of(item):
    if item["symptom"] == "other":
        return 0.0
    if item["intent"]["unsure"] or item["symptom"] in ("ambiguous", "unclear"):
        return 0.5
    return 1.0


# ---------- copies (level 1) ----------

def char_grams(text, n=3):
    t = " " + text + " "
    grams = {}
    for i in range(len(t) - n + 1):
        g = t[i:i + n]
        grams[g] = grams.get(g, 0) + 1
    return grams


def tfidf_vectors(texts):
    grams = [char_grams(normalize(t)) for t in texts]
    doc_freq = {}
    for g in grams:
        for k in g:
            doc_freq[k] = doc_freq.get(k, 0) + 1
    n = len(texts)
    vectors = []
    for g in grams:
        v = {k: c * (math.log((1 + n) / (1 + doc_freq[k])) + 1) for k, c in g.items()}
        size = math.sqrt(sum(x * x for x in v.values())) or 1.0
        vectors.append({k: x / size for k, x in v.items()})
    return vectors


def cosine(a, b):
    return sum(x * b.get(k, 0.0) for k, x in a.items())


def group_copies(reports):
    # explicit duplicate_of first, then near-identical text (same script only works)
    parent = {r["report_id"]: r["report_id"] for r in reports}

    def root(x):
        while parent[x] != x:
            x = parent[x]
        return x

    def join(a, b):
        ra, rb = root(a), root(b)
        if ra != rb:
            # keep the older report as the group id
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for r in reports:
        if r["duplicate_of"] and r["duplicate_of"] in parent:
            join(r["report_id"], r["duplicate_of"])

    vectors = tfidf_vectors([r["text"] for r in reports])
    for i in range(len(reports)):
        for j in range(i):
            if cosine(vectors[i], vectors[j]) >= COPY_SIMILARITY:
                join(reports[i]["report_id"], reports[j]["report_id"])

    groups = {}
    for r in reports:
        groups.setdefault(root(r["report_id"]), []).append(r)
    return groups


# ---------- incidents (level 2) ----------

def group_incidents(messages):
    # messages = one entry per distinct message, already with dma and symptom
    incidents = []
    for m in sorted(messages, key=lambda x: x["first_ts"]):
        placed = False
        for inc in incidents:
            if inc["symptom"] != m["symptom"]:
                continue
            gap = (parse_ts(m["first_ts"]) - parse_ts(inc["first_ts"])).total_seconds() / 60
            if 0 <= gap <= INCIDENT_MINUTES:
                inc["messages"].append(m["group_id"])
                placed = True
                break
        if not placed:
            incidents.append({"symptom": m["symptom"], "first_ts": m["first_ts"], "messages": [m["group_id"]]})
    return incidents


# ---------- main ----------

def analyse_reports(reports, gazetteer, master, now_ts):
    now = parse_ts(now_ts)
    aliases = build_alias_list(gazetteer)
    alias_names = sorted({a for a, _, _ in aliases})

    enriched = []
    for r in reports:
        age_h = (now - parse_ts(r["ts"])).total_seconds() / 3600
        if age_h < 0 or age_h > LIST_WINDOW_HOURS:
            continue
        loc = locate(r, aliases, master)
        detected = detect_language(r["text"])
        item = dict(r)
        item["location"] = loc
        item["dma_id"] = loc["dma_id"]
        intent = intent_of(r, alias_names)
        item["intent"] = intent
        item["symptom"] = intent["symptom"]
        item["is_water_supply"] = intent["symptom"] != "other"
        item["review_reasons"] = review_reasons(loc, intent)
        item["needs_review"] = len(item["review_reasons"]) > 0
        item["language_detected"] = detected
        item["language_label_wrong"] = label_is_wrong(r["language"], detected)
        item["age_hours"] = round(age_h, 1)
        enriched.append(item)

    review = [x for x in enriched if x["age_hours"] <= SCORE_WINDOW_HOURS and x["needs_review"]]

    by_dma = {}
    for x in enriched:
        if x["dma_id"] is not None and x["age_hours"] <= SCORE_WINDOW_HOURS:
            by_dma.setdefault(x["dma_id"], []).append(x)

    results = {}
    for dma_id in master:
        results[dma_id] = score_dma_reports(by_dma.get(dma_id, []), dma_id, now)

    return {"by_dma": results, "needs_review": review, "reports": enriched,
            "intent_model": intent_model.status()}


def other_list(others):
    return [{"report_id": x["report_id"], "ts": x["ts"], "text": x["text"],
             "probability": x["intent"]["probability"]} for x in sorted(others, key=lambda x: x["ts"])]


def score_dma_reports(all_items, dma_id, now):
    # reports that are not about water supply get no weight and never make a message or cluster
    items = [x for x in all_items if x["symptom"] != "other"]
    others = [x for x in all_items if x["symptom"] == "other"]
    if not items:
        return {"role": "reports", "version": ROLE_VERSION, "dma_id": dma_id, "score": 0.0,
                "raw_count": 0, "distinct_count": 0, "incident_count": 0, "effective_weight": 0.0,
                "social_share": 0.0, "messages": [], "incidents": [], "evidence": [],
                "other_count": len(others), "other_reports": other_list(others)}

    groups = group_copies(items)
    messages = []
    weight = 0.0
    for group_id, rows in groups.items():
        rows = sorted(rows, key=lambda x: x["ts"])
        first = rows[0]
        newest_age_h = min((now - parse_ts(x["ts"])).total_seconds() / 3600 for x in rows)
        channel_w = max(CHANNEL_WEIGHT.get(x["channel"], 1.0) for x in rows)
        # if any copy is clear, the message is clear
        clarity = max(clarity_of(x) for x in rows)
        copies_w = 1 + 0.25 * math.log(len(rows))
        fade = 0.5 ** (newest_age_h / HALF_LIFE_HOURS)
        w = channel_w * clarity * copies_w * fade
        weight += w
        messages.append({
            "group_id": group_id,
            "report_ids": [x["report_id"] for x in rows],
            "copies": len(rows),
            "channels": sorted({x["channel"] for x in rows}),
            "symptom": first["symptom"],
            "all_symptoms": sorted({x["symptom"] for x in rows}),
            "intent_probability": first["intent"]["probability"],
            "unsure": clarity < 1.0,
            "text": first["text"],
            "first_ts": first["ts"],
            "weight": round(w, 3),
        })

    incidents = group_incidents(messages)
    social = sum(1 for x in items if x["channel"] == "social") / len(items)
    score = 1 - math.exp(-weight / SCORE_SCALE)

    symptoms = {}
    for m in messages:
        symptoms[m["symptom"]] = symptoms.get(m["symptom"], 0) + 1

    evidence = [
        "%d reports -> %d distinct messages -> %d incidents" % (len(items), len(messages), len(incidents)),
        "%.0f%% from social media" % (100 * social),
        "symptoms: " + ", ".join("%s %d" % (k, v) for k, v in sorted(symptoms.items())),
    ]
    first_ts = min(x["ts"] for x in items)
    last_ts = max(x["ts"] for x in items)
    evidence.append("between %s and %s" % (first_ts, last_ts))
    if others:
        evidence.append("%d other reports not about water supply, not counted" % len(others))

    return {
        "role": "reports",
        "version": ROLE_VERSION,
        "dma_id": dma_id,
        "score": round(score, 3),
        "raw_count": len(items),
        "distinct_count": len(messages),
        "incident_count": len(incidents),
        "effective_weight": round(weight, 2),
        "social_share": round(social, 2),
        "symptoms": symptoms,
        "messages": sorted(messages, key=lambda m: m["first_ts"]),
        "incidents": incidents,
        "evidence": evidence,
        "other_count": len(others),
        "other_reports": other_list(others),
    }
