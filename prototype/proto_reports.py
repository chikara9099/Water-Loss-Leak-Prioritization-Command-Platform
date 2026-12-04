import csv, sys, math, unicodedata, re
from collections import Counter

pack = sys.argv[1]

BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
BN_SUFFIX = ["ে", "এ", "তে", "র", "য়", "য়"]


def norm(s):
    s = unicodedata.normalize("NFC", s).lower().translate(BN_DIGITS)
    s = re.sub(r"[-_/,.;:!?()\"']", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def read(path):
    return list(csv.DictReader(open(path, encoding="utf-8")))


gaz = read(pack + "/samples/landmark_gazetteer.csv")
aliases = []
for g in gaz:
    for a in g["aliases"].split("|"):
        aliases.append((norm(a), g["dma_id"], g["landmark"]))
aliases.sort(key=lambda x: -len(x[0]))


def match_text(text):
    t = " " + norm(text) + " "
    hits = []
    for a, dma, lm in aliases:
        start = 0
        while True:
            i = t.find(" " + a, start)
            if i < 0:
                break
            end = i + 1 + len(a)
            rest = t[end:]
            ok = rest.startswith(" ") or any(rest.startswith(sfx + " ") for sfx in BN_SUFFIX) or rest.startswith(" এ ")
            if ok:
                hits.append((a, dma))
                t = t[: i + 1] + " " * len(a) + t[end:]
            start = end
    return hits


def ngrams(s, n=3):
    s = " " + s + " "
    return [s[i : i + n] for i in range(len(s) - n + 1)]


def tfidf(docs):
    grams = [Counter(ngrams(d)) for d in docs]
    df = Counter()
    for g in grams:
        for k in g:
            df[k] += 1
    N = len(docs)
    vecs = []
    for g in grams:
        v = {k: c * (math.log((1 + N) / (1 + df[k])) + 1) for k, c in g.items()}
        nrm = math.sqrt(sum(x * x for x in v.values()))
        vecs.append({k: x / nrm for k, x in v.items()})
    return vecs


def cos(a, b):
    return sum(x * b.get(k, 0) for k, x in a.items())


LEX = {
    "WATER": ["পানি", "জল", "pani", "water", "wasa line", "line"],
    "NONE": ["নেই", "নাই", "আসে না", "nai", "no water", "dry", "ase na"],
    "PRESSURE": ["চাপ", "pressure", "chap", "shower"],
    "LOW": ["কম", "low", "kom", "trickle"],
    "FLOOD": ["জলাবদ্ধতা", "waterlogging", "jolaboddhota"],
}


def concepts(text):
    t = norm(text)
    return {c for c, words in LEX.items() if any(w in t for w in words)}


def symptom(text):
    c = concepts(text)
    if "FLOOD" in c:
        return "ambiguous"
    if "NONE" in c:
        return "no_water"
    if "LOW" in c:
        return "low_pressure"
    return "unclear"


def bn_share(text):
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0
    return sum(1 for ch in letters if "ঀ" <= ch <= "৿") / len(letters)


BANGLISH = {"pani", "kom", "nai", "e", "matro", "chap", "ase", "na"}


def lang(text):
    s = bn_share(text)
    if s > 0.8:
        return "bn"
    if s > 0.2:
        return "mixed"
    toks = set(norm(text).split())
    return "banglish" if len(toks & BANGLISH) >= 2 else "en"


base = read(pack + "/samples/citizen_reports.csv")
burst = read(pack + "/scenarios/scenario_b_report_flood/citizen_reports_burst.csv")

print("== location + language + symptom ==")
for r in base + burst:
    hits = match_text(r["text"])
    dmas = sorted({d for _, d in hits})
    lm_hits = sorted({d for _, d in match_text(r["landmark"])})
    print(r["report_id"], "| label", r["language"], "-> detect", lang(r["text"]), "| hint", r["dma_id_hint"] or "-",
          "| text->", dmas or "-", "| landmark->", lm_hits or "-", "|", symptom(r["text"]), "| dup_of", r["duplicate_of"] or "-")

print("\n== ambiguity probes ==")
for t in ["Mirpur e pani nai", "mirpur 12 te pani nai", "Mirpur 10 e pani kom", "মিরপুর ১২ তে পানি নেই", "Mohammadpur beribadh low pressure", "dhanmondi 32 no water", "Kalabagan no water"]:
    print(repr(t), "->", match_text(t))

print("\n== char 3-gram tfidf cosine, scenario B pairs >= 0.45 ==")
docs = [norm(r["text"]) for r in burst]
V = tfidf(docs)
for i in range(len(burst)):
    for j in range(i + 1, len(burst)):
        c = cos(V[i], V[j])
        if c >= 0.45:
            print(burst[i]["report_id"][-2:], burst[j]["report_id"][-2:], round(c, 2), "|", burst[i]["text"], "<>", burst[j]["text"])
print("cross-script check 01 vs 03:", round(cos(V[0], V[2]), 2))

print("\n== text-duplicate groups (explicit dup_of + cosine>=0.8) ==")
parent = {r["report_id"]: r["report_id"] for r in burst}


def find(x):
    while parent[x] != x:
        x = parent[x]
    return x


for i, r in enumerate(burst):
    if r["duplicate_of"]:
        parent[find(r["report_id"])] = find(r["duplicate_of"])
    for j in range(i):
        if cos(V[i], V[j]) >= 0.8:
            parent[find(r["report_id"])] = find(burst[j]["report_id"])
groups = {}
for r in burst:
    groups.setdefault(find(r["report_id"]), []).append(r)
CH = {"social": 0.5, "app": 1.0, "call_center": 1.0, "ward_booth": 1.0}
eff = 0
for g, rows in groups.items():
    best = max(CH[x["channel"]] for x in rows)
    sy = symptom(rows[0]["text"])
    clarity = 0.5 if sy in ("ambiguous", "unclear") else 1.0
    w = best * clarity * (1 + 0.25 * math.log(len(rows)))
    eff += w
    print(g, "size", len(rows), "channels", sorted({x["channel"] for x in rows}), sy, "weight", round(w, 2))
print("raw", len(burst), "-> distinct messages", len(groups), "-> effective weight", round(eff, 2),
      "| social share", round(sum(1 for r in burst if r["channel"] == "social") / len(burst), 2))
sym = Counter(symptom(rows[0]["text"]) for rows in groups.values())
print("symptom clusters:", dict(sym))
