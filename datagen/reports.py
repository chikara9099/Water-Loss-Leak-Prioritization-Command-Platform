"""Citizen report corpus (Bangla script / English / Banglish) for the NLP role.

Three generating processes:
  * coupled   - Poisson reports whose rate ramps up 3h-48h after a leak onset in that DMA
  * viral     - near-identical social posts within minutes, metrics flat (scenario-B-like)
  * background- low-rate reports across DMAs (diurnal, population-weighted)

Quirks injected on purpose (rates are parameters below and are reported by validate):
  ~10% wrong language labels (Banglish labelled en), ~25% missing lat/lon,
  ~30% missing dma_id_hint, duplicate_of set on only some true duplicates,
  ambiguous ("Mirpur") and unknown landmarks whose correct handling is review.
Text is generic: no names, phone numbers or addresses.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import GENERATOR_VERSION
from .calib import Calib
from .io import fmt, read_original
from .metrics import DAY, MetricsResult, ts
from .rng import stream

INTENTS = ["no_water", "low_pressure", "visible_leak", "dirty_water", "other"]
BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")

P_MISSING_COORDS = 0.25
P_MISSING_HINT = 0.22
P_WRONG_HINT = 0.02
P_DUP_LINKED = 0.35       # share of true duplicates that carry duplicate_of
P_AMBIGUOUS = 0.07
P_UNKNOWN_LM = 0.06
LANG_MIX = {"bn": 0.40, "banglish": 0.32, "en": 0.28}
P_BANGLISH_AS_EN = 0.25   # -> ~10% of the corpus mislabelled (measured over 8 seeds)
P_BN_AS_MIXED = 0.05
P_LLM = 0.6               # share of water-intent reports whose text comes from the LLM phrase bank
RAIN_WATERLOGGING_MM = 20  # heavy-rain days trigger waterlogging (non-supply) reports
RAIN_WATERLOGGING_RATE = 0.35  # expected reports per DMA per heavy-rain day

# 'other' intent breakdown (all are NOT water-supply problems; labelled via sub_intent)
OTHER_SUB_P = {"billing": 0.20, "new_connection": 0.08, "meter_issue": 0.08, "waterlogging": 0.14,
               "drainage": 0.12, "off_topic_electricity": 0.10, "off_topic_garbage": 0.08,
               "off_topic_road": 0.07, "off_topic_gas": 0.07, "off_topic_mosquito": 0.03,
               "off_topic_streetlight": 0.03}
BANK_PATH = Path(__file__).resolve().parent / "resources" / "llm_report_bank.jsonl"


@lru_cache(maxsize=1)
def load_bank() -> dict:
    """LLM phrase bank (Claude Opus 5.5, see resources/llm_report_bank.meta.json),
    indexed by (intent, sub_intent, lang)."""
    bank: dict = {}
    with open(BANK_PATH, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                e = json.loads(line)
                bank.setdefault((e["intent"], e["sub_intent"], e["lang"]), []).append(e)
    return bank

T_BN = {
    "no_water": ["{lm} এলাকায় সকাল থেকে পানি নেই", "{lm}-এ গতকাল রাত থেকে পানি আসছে না",
                 "{lm} এ {n} দিন ধরে লাইনে পানি নাই", "আমাদের বাসায় পানি নেই, {lm}",
                 "{lm} এ পানি আসে না পুরো রাত"],
    "low_pressure": ["{lm}-এ পানির চাপ খুব কম", "{lm} এলাকায় পানির প্রেশার একদম কম, উপরের তলায় পানি উঠছে না",
                     "{lm} এ পানি আসে কিন্তু চাপ নাই", "{lm} এ {n} দিন ধরে পানির চাপ কম"],
    "visible_leak": ["{lm} রাস্তায় পাইপ ফেটে পানি পড়ছে", "{lm} মোড়ে পানির লাইন লিক, রাস্তায় পানি জমে আছে",
                     "{lm}-এ মাটির নিচ থেকে পরিষ্কার পানি বের হচ্ছে"],
    "dirty_water": ["{lm} এ ময়লা পানি আসছে, গন্ধ", "{lm} এলাকায় পানি ঘোলা ও দুর্গন্ধযুক্ত"],
}
T_EN = {
    "no_water": ["No water supply in {lm} since morning", "{lm}: taps dry for {n} days",
                 "No water at {lm} area since last night", "WASA line dry {lm}"],
    "low_pressure": ["Very low water pressure near {lm}", "Low pressure in {lm}, water not reaching upper floors",
                     "Pressure is weak at {lm} WASA line", "low pressure {lm}"],
    "visible_leak": ["Pipe burst near {lm}, water flowing on the road", "Water leaking from underground line at {lm}",
                     "Leak at {lm} junction, road wet with clean water"],
    "dirty_water": ["Dirty water coming at {lm}", "Muddy, smelly water supply in {lm}"],
}
T_BL = {
    "no_water": ["{lm} e sokal theke {pani} {nai}", "{lm} e {n} din dhore {pani} {ashe} na",
                 "basay {pani} {nai} {lm}", "{lm} e shower e {pani} {nai}"],
    "low_pressure": ["{lm} e {panir} {chap} khub {kom}", "{lm} {pani} {ashe} kintu {chap} {nai}",
                     "{lm} e pressure {kom}, upore {pani} uthe na", "{lm} e shower e {pani} {kom}"],
    "visible_leak": ["{lm} er rastay pipe fete {pani} porche", "{lm} mor e line leak, rasta te {pani} jome ache"],
    "dirty_water": ["{lm} e {moyla} {pani} {ashe}, gondho", "{lm} e {pani} gola {ashe}"],
}
VIRAL_SUFFIX = ["", "", "", " !!", " plz share", " #WASA", " ...", "!!!"]
UNKNOWN_LM = [("Shyamoli", "শ্যামলী"), ("Kallyanpur", "কল্যাণপুর"), ("Farmgate", "ফার্মগেট"), ("Lalbagh", "লালবাগ"),
              ("Badda", "বাড্ডা"), ("Rampura", "রামপুরা"), ("Khilgaon", "খিলগাঁও"), ("Tejgaon", "তেজগাঁও"),
              ("Azimpur", "আজিমপুর"), ("Banasree", "বনশ্রী")]
AMBIGUOUS = [("Mirpur", "মিরপুর", ["DMA-MDP-007", "DMA-MDP-019"])]


def _is_bn(s: str) -> bool:
    return any("ঀ" <= ch <= "৿" for ch in s)


class Gaz:
    def __init__(self):
        g = read_original("landmark_gazetteer")
        self.by_dma: dict[str, list] = {}
        for r in g.itertuples():
            aliases = r.aliases.split("|")
            self.by_dma.setdefault(r.dma_id, []).append(
                {"landmark": r.landmark, "bn": [a for a in aliases if _is_bn(a)],
                 "lat": [a for a in aliases if not _is_bn(a)], "lat0": float(r.lat), "lon0": float(r.lon)})
        self.all_aliases = {a.lower() for r in g.itertuples() for a in r.aliases.split("|")}


def _variant(word: str, calib: Calib, rng) -> str:
    w = calib.banglish[word]
    keys = sorted(w)
    p = np.array([w[k] for k in keys], dtype=float)
    return keys[int(rng.choice(len(keys), p=p / p.sum()))]


def _possessive(base_variant: str, canon: str, suffix: str) -> str:
    # 'panee'+'r' would read 'paneer'; rare variants keep the canonical stem before a suffix
    if base_variant.endswith(("ee", "y")):
        return canon + suffix
    return base_variant + suffix


_BL_TOKEN = re.compile(r"(?<![a-z])(pani|chap|nai|kom|moyla|ashe)(r|te)?(?![a-z])", re.IGNORECASE)


def banglish_vary(text: str, calib: Calib, rng) -> str:
    """Swap canonical Banglish tokens (and possessive/locative forms) for spelling variants."""
    def sub(m):
        canon, suffix = m.group(1).lower(), (m.group(2) or "")
        if canon not in calib.banglish:
            return m.group(0)
        v = _variant(canon, calib, rng)
        return _possessive(v, canon, suffix) if suffix else v
    return _BL_TOKEN.sub(sub, text)


def _fill(t: str, lang: str, lm: str, calib: Calib, rng) -> str:
    n = int(rng.integers(2, 6))
    if lang == "bn":
        nstr = str(n).translate(BN_DIGITS) if rng.random() < 0.7 else str(n)
        return t.replace("{lm}", lm).replace("{n}", nstr)
    s = t.replace("{lm}", lm).replace("{n}", str(n))
    if lang == "banglish":
        s = banglish_vary(s, calib, rng)
        return s.lower() if rng.random() < 0.4 else s
    return s.lower() if rng.random() < 0.25 else s


def render(intent: str, lang: str, lm: str, calib: Calib, rng, sub: str | None = None):
    """Returns (text, origin, sub_intent). origin = 'llm' (phrase bank) or 'template'."""
    bank = load_bank()
    if intent == "other":
        keys = sorted(OTHER_SUB_P)
        sub = sub or keys[int(rng.choice(len(keys), p=np.array([OTHER_SUB_P[k] for k in keys])))]
        entries = bank[("other", sub, lang)]
        return _fill(entries[int(rng.integers(len(entries)))]["text"], lang, lm, calib, rng), "llm", sub
    sub = {"no_water": "no_supply"}.get(intent, intent)
    if rng.random() < P_LLM:
        entries = bank[(intent, sub, lang)]
        return _fill(entries[int(rng.integers(len(entries)))]["text"], lang, lm, calib, rng), "llm", sub
    if lang == "bn":
        t = T_BN[intent][int(rng.integers(len(T_BN[intent])))]
        return _fill(t, lang, lm, calib, rng), "template", sub
    if lang == "en":
        t = T_EN[intent][int(rng.integers(len(T_EN[intent])))]
        return _fill(t, lang, lm, calib, rng), "template", sub
    t = T_BL[intent][int(rng.integers(len(T_BL[intent])))]
    slots = {k: _variant(k, calib, rng) for k in calib.banglish}
    slots["panir"] = _possessive(slots["pani"], "pani", "r")
    s = t.replace("{lm}", "\x00").format(n=int(rng.integers(2, 6)), **slots).replace("\x00", lm)
    return (s.lower() if rng.random() < 0.4 else s), "template", sub


def build_reports(seed: int, mr: MetricsResult, calib: Calib):
    rng = stream(seed, "reports")
    gaz = Gaz()
    master = read_original("dma_master").set_index("dma_id")
    pops = {d: float(master.loc[d, "population_est"]) for d in master.index}
    langs = list(LANG_MIX)
    lang_p = np.array([LANG_MIX[k] for k in langs])
    unknown_pool = list(UNKNOWN_LM)
    if calib.osm_places:  # public mode: real OSM neighbourhood names not covered by the gazetteer
        for p in calib.osm_places:
            if p["name_en"].lower() not in gaz.all_aliases and p.get("name_bn"):
                unknown_pool.append((p["name_en"], p["name_bn"]))
        unknown_pool = sorted(set(unknown_pool))

    def diurnal_time(day):
        # local peaks 06-09 and 17-21 (UTC+6)
        local_h = rng.choice([7, 8, 9, 12, 15, 18, 19, 20, 21, 22],
                             p=[0.13, 0.13, 0.1, 0.07, 0.07, 0.12, 0.13, 0.12, 0.08, 0.05])
        return day + pd.Timedelta(hours=int((local_h - 6) % 24), minutes=int(rng.integers(0, 60)))

    recs = []

    def make(dma, t, intent, kind, cluster, coupled="", channel=None, force_lang=None, text=None, lm_choice=None,
             sub=None, origin=None):
        lang = force_lang or langs[int(rng.choice(3, p=lang_p))]
        mode = "normal"
        r = rng.random()
        if lm_choice is not None:
            mode, lm_canon, lm_text, true_dma = lm_choice
        elif r < P_AMBIGUOUS and dma in AMBIGUOUS[0][2]:
            mode = "ambiguous"
            en, bn, _ = AMBIGUOUS[0]
            lm_canon, lm_text, true_dma = "", (bn if lang == "bn" else en), dma
        elif r < P_AMBIGUOUS + P_UNKNOWN_LM:
            mode = "unknown"
            en, bn = unknown_pool[int(rng.integers(len(unknown_pool)))]
            lm_canon, lm_text = "", (bn if lang == "bn" else en)
            true_dma = dma if rng.random() < 0.5 else ""  # half are outside every DMA
        else:
            cand = gaz.by_dma[dma][int(rng.integers(len(gaz.by_dma[dma])))]
            pool = cand["bn"] if lang == "bn" and cand["bn"] else cand["lat"]
            lm_text = pool[int(rng.integers(len(pool)))]
            lm_canon, true_dma = cand["landmark"], dma
        if text:
            body = text
        else:
            body, origin, sub = render(intent, lang, lm_text, calib, rng, sub)
        if channel is None:
            channel = ["app", "call_center", "social", "ward_booth"][int(rng.choice(4, p=[0.35, 0.3, 0.2, 0.15]))]
        label = {"bn": "mixed" if rng.random() < P_BN_AS_MIXED else "bn",
                 "en": "en", "banglish": "en" if rng.random() < P_BANGLISH_AS_EN else "mixed"}[lang]
        geo_dma = true_dma or dma
        has_coords = rng.random() >= (P_MISSING_COORDS * (1.8 if channel == "social" else 0.75))
        if has_coords and true_dma:
            lat = float(master.loc[geo_dma, "centroid_lat"]) + rng.normal(0, 0.0018)
            lon = float(master.loc[geo_dma, "centroid_lon"]) + rng.normal(0, 0.0018)
        elif has_coords:  # out-of-coverage: 2-4 km away from the reporting DMA
            ang = rng.uniform(0, 2 * np.pi)
            dist = rng.uniform(0.02, 0.035)
            lat = float(master.loc[dma, "centroid_lat"]) + dist * np.sin(ang)
            lon = float(master.loc[dma, "centroid_lon"]) + dist * np.cos(ang)
        else:
            lat = lon = None
        hint = ""
        if mode == "normal" and rng.random() >= P_MISSING_HINT:
            hint = true_dma
            if rng.random() < P_WRONG_HINT:
                others = [d for d in sorted(pops) if d != true_dma]
                hint = others[int(rng.integers(len(others)))]
        recs.append(dict(t=t, dma=dma, true_dma=true_dma, intent=intent, lang=lang, label=label, text=body,
                         channel=channel, landmark=lm_canon if rng.random() < 0.75 else "", hint=hint,
                         lat=lat, lon=lon, kind=kind, cluster=cluster, coupled=coupled,
                         needs_review=mode in ("ambiguous", "unknown"), lm_mode=mode,
                         sub=sub, origin=origin))
        return recs[-1]

    # ---- coupled reports
    for lk in mr.leaks:
        s = mr.series[lk["dma_id"]]
        lag = pd.Timedelta(hours=float(rng.uniform(3, 48)))
        t = lk["onset"] + lag
        end = min(lk["repair"] + pd.Timedelta(hours=12), s.dates[-1] + DAY)
        scale = pops[lk["dma_id"]] / 45000
        p_int = np.array([0.30, 0.45, 0.20, 0.05])
        while t < end:
            age_d = (t - lk["onset"] - lag) / DAY
            rate = max(0.05, 1.6 * (lk["peak_frac"] / 0.08) * scale * min(1.0, 0.35 + age_d / 2))  # per day
            t = t + pd.Timedelta(days=float(rng.exponential(1 / rate)))
            if t >= end:
                break
            local_h = (t.hour + 6) % 24
            if 1 <= local_h < 6 and rng.random() < 0.7:  # fewer reports at night
                continue
            make(lk["dma_id"], t.floor("min"), INTENTS[int(rng.choice(4, p=p_int))], "coupled",
                 f"CL-{lk['event_id']}", coupled=lk["event_id"])

    # ---- viral bursts on DMAs with flat metrics (no active leak +-5 days)
    dmas = sorted(mr.series)
    n_bursts = 4
    for b in range(n_bursts):
        for _ in range(100):
            d = dmas[int(rng.integers(len(dmas)))]
            s = mr.series[d]
            n = len(s.dates)
            lo = int(n * 0.8) if b == n_bursts - 1 else 5  # one burst inside the holdout period
            i = int(rng.integers(lo, n - 2))
            if not s.leak_kl[max(0, i - 5): i + 6].any():
                break
        day = s.dates[i]
        t0 = day + pd.Timedelta(hours=int(rng.integers(10, 16)), minutes=int(rng.integers(0, 60)))
        intent = ["no_water", "low_pressure"][int(rng.integers(2))]
        lang = ["bn", "banglish", "en"][int(rng.choice(3, p=[0.5, 0.25, 0.25]))]
        cand = gaz.by_dma[d][0]
        pool = cand["bn"] if lang == "bn" and cand["bn"] else cand["lat"]
        lm_text = pool[0]
        base, base_origin, base_sub = render(intent, lang, lm_text, calib, rng)
        cluster = f"CL-VIRAL-{b + 1:02d}"
        size = int(rng.integers(8, 26))
        span = float(rng.uniform(20, 60))
        offs = np.sort(rng.uniform(0, span, size))
        offs[0] = 0
        for k, off in enumerate(offs):
            r = rng.random()
            if r < 0.6 or k == 0:
                text = base
            elif r < 0.9:
                text = base + VIRAL_SUFFIX[int(rng.integers(len(VIRAL_SUFFIX)))]
                if lang == "bn" and rng.random() < 0.5:
                    text = text.translate(BN_DIGITS)
            else:
                text = None  # different phrasing, same intent
            make(d, (t0 + pd.Timedelta(minutes=float(off))).floor("min"), intent, "viral", cluster,
                 channel="social" if rng.random() < 0.85 else "app", force_lang=lang if text else None,
                 text=text, lm_choice=("normal", cand["landmark"], lm_text, d) if text else None,
                 sub=base_sub if text else None, origin=base_origin if text else None)
        mr.events.append({"event_id": f"EV-VIRAL-{b + 1:03d}", "dma_id": d, "type": "viral_report_burst",
                          "start": t0, "end": t0 + pd.Timedelta(minutes=span), "magnitude": size,
                          "params": {"posts": size, "minutes": round(span, 1), "intent": intent,
                                     "language": lang, "metrics_flat": True}})

    # ---- background
    for d in dmas:
        s = mr.series[d]
        lam = 0.16 * pops[d] / 45000
        for day in s.dates:
            for _ in range(int(rng.poisson(lam))):
                intent = INTENTS[int(rng.choice(5, p=np.array([calib.intent_prior[k] for k in INTENTS])))]
                rec = make(d, diurnal_time(day), intent, "background", "")
                rec["cluster"] = ""

    # ---- heavy rain -> waterlogging complaints (contain "pani" but are NOT supply problems)
    if getattr(mr, "weather", None) is not None:
        for d in dmas:
            s = mr.series[d]
            for day in s.dates:
                if float(mr.weather.loc[day, "precip"]) > RAIN_WATERLOGGING_MM:
                    for _ in range(int(rng.poisson(RAIN_WATERLOGGING_RATE))):
                        rec = make(d, diurnal_time(day), "other", "rain_linked", "", sub="waterlogging")
                        rec["cluster"] = ""

    # ---- ids, duplicates
    recs.sort(key=lambda r: (r["t"], r["dma"], r["text"]))
    for j, r in enumerate(recs, 1):
        r["id"] = f"RPT-G-{j:05d}"
        if not r["cluster"]:
            r["cluster"] = f"CL-{r['id']}"
    roots: dict[str, str] = {}
    rows, labels = [], []
    for r in recs:
        root = roots.setdefault(r["cluster"], r["id"])
        is_dup = root != r["id"]
        dup_of = root if is_dup and rng.random() < P_DUP_LINKED else ""
        rows.append({"report_id": r["id"], "ts": ts(r["t"]), "channel": r["channel"], "text": r["text"],
                     "language": r["label"], "landmark": r["landmark"], "dma_id_hint": r["hint"],
                     "lat": fmt(r["lat"], 4) if r["lat"] is not None else "",
                     "lon": fmt(r["lon"], 4) if r["lon"] is not None else "",
                     "duplicate_of": dup_of, "source": "llm_generated" if r["origin"] == "llm" else "generated",
                     "generator_version": GENERATOR_VERSION, "seed": str(seed)})
        labels.append({"report_id": r["id"], "true_dma_id": r["true_dma"], "intent": r["intent"],
                       "cluster_id": r["cluster"], "is_duplicate": str(is_dup).lower(),
                       "coupled_event_id": r["coupled"] or "null", "kind": r["kind"],
                       "true_language": r["lang"], "language_label_correct": str(
                           (r["lang"] == "bn" and r["label"] == "bn") or (r["lang"] == "en" and r["label"] == "en")
                           or (r["lang"] == "banglish" and r["label"] == "mixed")).lower(),
                       "landmark_mode": r["lm_mode"], "needs_review": str(r["needs_review"]).lower(),
                       "sub_intent": r["sub"], "is_water_supply_issue": str(r["intent"] != "other").lower(),
                       "text_origin": r["origin"]})
    return pd.DataFrame(rows), pd.DataFrame(labels)
