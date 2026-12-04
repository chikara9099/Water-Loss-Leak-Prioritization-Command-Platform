"""LLM phrase bank (Claude Opus 5.5) integrity + its use in the report corpus."""
import json
import re

import numpy as np
import pandas as pd

from datagen.calib import Calib
from datagen.io import read_raw_csv
from datagen.reports import BANK_PATH, OTHER_SUB_P, _fill, banglish_vary, load_bank

META = BANK_PATH.with_name("llm_report_bank.meta.json")
LANGS = ("bn", "en", "banglish")
WATER = {"no_water": "no_supply", "low_pressure": "low_pressure", "visible_leak": "visible_leak",
         "dirty_water": "dirty_water"}


def _entries():
    return [json.loads(line) for line in BANK_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


def _is_bn(s):
    return any("ঀ" <= ch <= "৿" for ch in s)


def test_meta_names_the_model():
    meta = json.loads(META.read_text(encoding="utf-8"))
    assert meta["generated_by"]["model_id"] == "claude-opus-5-5"
    assert meta["generated_by"]["model"] == "Claude Opus 5.5"
    assert "prompt" in meta and len(meta["prompt"]) > 100


def test_bank_entries_well_formed():
    E = _entries()
    assert len(E) >= 150
    assert len({e["id"] for e in E}) == len(E)
    for e in E:
        assert set(e) == {"id", "intent", "sub_intent", "lang", "is_water_supply_issue", "text"}
        assert e["lang"] in LANGS
        assert "{lm}" in e["text"], e["id"]
        assert set(re.findall(r"\{(\w+)\}", e["text"])) <= {"lm", "n"}, e["id"]
        assert e["is_water_supply_issue"] == (e["intent"] != "other")
        assert 5 < len(e["text"]) < 200
        # script matches the language label
        assert _is_bn(e["text"]) == (e["lang"] == "bn"), e["id"]


def test_bank_has_no_duplicates_or_pii():
    E = _entries()
    for lang in LANGS:
        texts = [e["text"] for e in E if e["lang"] == lang]
        assert len(set(texts)) == len(texts)
    pii = re.compile(r"01[3-9]\d{8}|\+?880\d{6,}|@\w+\.\w+|https?://|house\s*(no|#)|বাড়ি নং|\d{5,}", re.IGNORECASE)
    assert not [e["id"] for e in E if pii.search(e["text"])]


def test_bank_covers_every_intent_and_language():
    bank = load_bank()
    for intent, sub in WATER.items():
        for lang in LANGS:
            assert len(bank[(intent, sub, lang)]) >= 8, (intent, lang)
    for sub in OTHER_SUB_P:
        for lang in LANGS:
            assert bank.get(("other", sub, lang)), (sub, lang)


def test_every_entry_renders_cleanly():
    calib, rng = Calib(mode="offline"), np.random.default_rng(0)
    for e in _entries():
        s = _fill(e["text"], e["lang"], "Mirpur 10", calib, rng)
        assert "{" not in s and "Mirpur 10".lower() in s.lower()


def test_banglish_variants_never_produce_paneer():
    calib = Calib(mode="offline")
    calib.banglish["pani"] = {"panee": 0.5, "pany": 0.5}  # force the problematic variants
    rng = np.random.default_rng(1)
    for _ in range(200):
        s = banglish_vary("panir chap kom, panite moyla, pani nai", calib, rng)
        assert "paneer" not in s and "panyr" not in s and "paneete" not in s
        assert "panir" in s and "panite" in s


# ---------------------------------------------------------------- use in the build
def test_build_uses_bank_with_provenance(offline_build):
    rep = read_raw_csv(offline_build.generated / "citizen_reports_extended.csv")
    lab = read_raw_csv(offline_build.labels / "report_labels.csv")
    m = rep.merge(lab, on="report_id")
    assert set(rep["source"]) == {"original", "generated", "llm_generated"}
    # row provenance and label provenance agree
    assert ((m["source"] == "llm_generated") == (m["text_origin"] == "llm")).all()
    assert 0.4 < (m["text_origin"] == "llm").mean() < 0.85
    assert not m["text"].str.contains(r"\{|paneer", regex=True).any()


def test_non_supply_complaints_present_and_labelled(offline_build):
    lab = read_raw_csv(offline_build.labels / "report_labels.csv")
    other = lab[lab["intent"] == "other"]
    assert len(other) >= 10
    assert (other["is_water_supply_issue"] == "false").all()
    assert (lab.loc[lab["intent"] != "other", "is_water_supply_issue"] == "true").all()
    assert other["sub_intent"].str.startswith("off_topic").any()
    assert set(other["sub_intent"]) <= set(OTHER_SUB_P)
    rain = lab[lab["kind"] == "rain_linked"]
    assert (rain["sub_intent"] == "waterlogging").all()
    # leak-coupled and viral reports are always genuine supply complaints
    assert (lab.loc[lab["kind"].isin(["coupled", "viral"]), "intent"] != "other").all()


def test_rain_linked_reports_fall_on_heavy_rain_days(tmp_path):
    from datagen.build import run_build
    from datagen.calib import load_calib
    from datagen.metrics import build_metrics
    from datagen.paths import Layout
    from datagen.reports import RAIN_WATERLOGGING_MM
    lay = Layout(tmp_path / "rain")
    run_build(lay, seed=42, days=90, mode="offline")
    weather = build_metrics(42, 90, load_calib(lay, "offline")).weather  # same seed -> same weather
    rep = read_raw_csv(lay.generated / "citizen_reports_extended.csv")
    lab = read_raw_csv(lay.labels / "report_labels.csv")
    days = pd.to_datetime(rep.merge(lab[lab["kind"] == "rain_linked"], on="report_id")["ts"]).dt.floor("D")
    assert (weather.loc[days, "precip"] > RAIN_WATERLOGGING_MM).all()
