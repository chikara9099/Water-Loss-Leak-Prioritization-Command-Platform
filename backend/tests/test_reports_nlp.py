from app.intel import loader
from app.intel import reports_nlp as rn
from app.intel import intent_model

NOW = "2025-12-01T18:00:00Z"

GAZ = loader.load_gazetteer()
MASTER = loader.load_dma_master()
ALIASES = rn.build_alias_list(GAZ)


def by_id(reports):
    return {r["report_id"]: r for r in reports}


def run(reports, now=NOW):
    return rn.analyse_reports(reports, GAZ, MASTER, now)


def fake(text, landmark=None, hint=None, lat=None, lon=None):
    return {"report_id": "T", "ts": "2025-12-01T17:00:00Z", "channel": "app", "text": text,
            "language": "en", "landmark": landmark, "dma_id_hint": hint, "lat": lat, "lon": lon,
            "duplicate_of": None}


# ---------- language ----------

def test_banglish_labelled_en_is_caught():
    out = by_id(run(loader.load_base_reports())["reports"])
    assert out["RPT-1010"]["language_detected"] == "banglish"
    assert out["RPT-1010"]["language_label_wrong"] is True
    assert out["RPT-1020"]["language_detected"] == "banglish"


def test_pure_bangla_labelled_mixed_is_caught():
    out = by_id(run(loader.load_base_reports())["reports"])
    assert out["RPT-1003"]["language_detected"] == "bn"
    assert out["RPT-1003"]["language_label_wrong"] is True
    assert out["RPT-1001"]["language_label_wrong"] is False
    assert out["RPT-1002"]["language_detected"] == "en"


# ---------- location ----------

def test_burst_reports_without_hint_are_located():
    out = by_id(run(loader.load_burst_reports())["reports"])
    for rid in ["RPT-B-0005", "RPT-B-0007", "RPT-B-0009"]:
        assert out[rid]["dma_id"] == "DMA-DHN-003", rid
        assert out[rid]["location"]["method"] == "text_alias", rid


def test_mirpur_alone_goes_to_review():
    loc = rn.locate(fake("Mirpur e pani nai"), ALIASES, MASTER)
    assert loc["dma_id"] is None
    assert loc["needs_review"] is True
    assert loc["candidates"] == ["DMA-MDP-007", "DMA-MDP-019"]


def test_mirpur_numbers_must_match():
    assert rn.locate(fake("mirpur 12 te pani nai"), ALIASES, MASTER)["dma_id"] == "DMA-MDP-019"
    assert rn.locate(fake("Mirpur 10 e pani kom"), ALIASES, MASTER)["dma_id"] == "DMA-MDP-007"
    assert rn.locate(fake("মিরপুর ১২ তে পানি নেই"), ALIASES, MASTER)["dma_id"] == "DMA-MDP-019"


def test_landmark_field_used_when_text_has_no_place():
    loc = rn.locate(fake("চাপ একদম কম", landmark="Dhanmondi 27"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-DHN-003"
    assert loc["method"] == "landmark_field"


def test_partial_place_is_approximate():
    loc = rn.locate(fake("dhanmondi 32 no water"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-DHN-003"
    assert loc["approximate"] is True
    assert loc["needs_review"] is True


def test_unknown_place_goes_to_review():
    loc = rn.locate(fake("Kalabagan no water"), ALIASES, MASTER)
    assert loc["dma_id"] is None
    assert loc["needs_review"] is True
    assert loc["candidates"] == []


def test_lat_lon_fallback():
    loc = rn.locate(fake("no water here", lat=23.7565, lon=90.3690), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-GUL-014"
    assert loc["method"] == "nearest_centroid"


def test_hint_not_in_master_is_ignored():
    loc = rn.locate(fake("Beribadh e pani nai", hint="DMA-XXX-999"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-GUL-014"
    assert "ignored" in loc["notes"][0]


# ---------- symptom ----------

def test_symptoms():
    out = by_id(run(loader.load_burst_reports())["reports"])
    assert out["RPT-B-0001"]["symptom"] == "no_water"
    assert out["RPT-B-0003"]["symptom"] == "no_water"
    assert out["RPT-B-0004"]["symptom"] == "low_pressure"
    assert out["RPT-B-0006"]["symptom"] == "ambiguous"
    assert out["RPT-B-0009"]["symptom"] == "unclear"
    base = by_id(run(loader.load_base_reports())["reports"])
    assert base["RPT-1003"]["symptom"] == "no_water"
    assert base["RPT-1020"]["symptom"] == "low_pressure"


def test_latin_words_match_whole_words_only():
    assert rn.symptom_of("night flow is high below the bridge") == "unclear"
    assert rn.symptom_of("low pressure since morning") == "low_pressure"


# ---------- scenario B ----------

def test_scenario_b_flood_is_damped():
    reports = loader.load_base_reports() + loader.load_burst_reports()
    dhn = run(reports)["by_dma"]["DMA-DHN-003"]
    burst = [m for m in dhn["messages"] if m["group_id"].startswith("RPT-B")]
    assert len(burst) == 6
    assert dhn["social_share"] >= 0.7
    assert 0.5 < dhn["score"] < 0.85
    # 10 reports must count far less than 10
    assert dhn["effective_weight"] < 4.5


def test_scenario_b_copies():
    dhn = run(loader.load_burst_reports())["by_dma"]["DMA-DHN-003"]
    assert dhn["raw_count"] == 10
    assert dhn["distinct_count"] == 6
    assert dhn["incident_count"] == 4
    big = [m for m in dhn["messages"] if m["copies"] == 5][0]
    assert sorted(big["report_ids"]) == ["RPT-B-0001", "RPT-B-0002", "RPT-B-0003", "RPT-B-0008", "RPT-B-0010"]


def test_gul_three_reports_two_distinct():
    gul = run(loader.load_base_reports())["by_dma"]["DMA-GUL-014"]
    assert gul["raw_count"] == 3
    assert gul["distinct_count"] == 2


def test_future_reports_are_ignored():
    reports = loader.load_base_reports() + loader.load_burst_reports()
    before = run(reports, "2025-12-01T16:30:00Z")["by_dma"]["DMA-DHN-003"]
    ids = [rid for m in before["messages"] for rid in m["report_ids"]]
    assert not [rid for rid in ids if rid.startswith("RPT-B-")]


def test_reports_older_than_3_days_not_scored():
    reports = loader.load_base_reports()
    dhn = run(reports, "2025-12-01T18:00:00Z")["by_dma"]["DMA-DHN-003"]
    assert dhn["raw_count"] == 0     # RPT-1020 is 78h old


def test_old_reports_fade():
    reports = loader.load_burst_reports()
    fresh = run(reports, NOW)["by_dma"]["DMA-DHN-003"]
    old = run(reports, "2025-12-03T18:00:00Z")["by_dma"]["DMA-DHN-003"]
    assert old["score"] < fresh["score"] / 4


def test_quiet_dma_scores_zero():
    out = run(loader.load_base_reports())["by_dma"]
    assert out["DMA-UTT-011"]["score"] == 0.0
    assert out["DMA-UTT-011"]["raw_count"] == 0


def test_group_keeps_every_symptom():
    gul = run(loader.load_base_reports())["by_dma"]["DMA-GUL-014"]
    group = [m for m in gul["messages"] if "RPT-1003" in m["report_ids"]][0]
    assert group["all_symptoms"] == ["low_pressure", "no_water"]


def test_broad_place_alone_is_approximate():
    loc = rn.locate(fake("low pressure dhanmondi"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-DHN-003"
    assert loc["approximate"] is True
    exact = rn.locate(fake("Dhanmondi 27 no water"), ALIASES, MASTER)
    assert exact["approximate"] is False
    both = rn.locate(fake("Mohammadpur beribadh low pressure"), ALIASES, MASTER)
    assert both["approximate"] is False


# ---------- step 7: text over hint, intent model, other, review ----------

def test_text_place_wins_over_wrong_hint():
    loc = rn.locate(fake("Dhanmondi 27 e pani nai", hint="DMA-MDP-007"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-DHN-003"
    assert loc["method"] == "text_over_hint"
    assert loc["needs_review"] is True and loc["hint_disagrees"] is True


def test_hint_kept_when_text_is_only_broad():
    loc = rn.locate(fake("low pressure dhanmondi", hint="DMA-MDP-007"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-MDP-007"
    assert loc["needs_review"] is True


def test_hint_that_agrees_needs_no_review():
    loc = rn.locate(fake("Dhanmondi 27 e pani nai", hint="DMA-DHN-003"), ALIASES, MASTER)
    assert loc["method"] == "hint" and loc["needs_review"] is False


def test_nearest_centroid_goes_to_review():
    out = run([fake("no water here", lat=23.7565, lon=90.3690)])
    item = out["reports"][0]
    assert "DMA guessed from the nearest centroid" in item["review_reasons"]
    assert item["report_id"] in [x["report_id"] for x in out["needs_review"]]


def test_model_is_used_when_loaded():
    intent_model.load()
    out = run([fake("Mirpur 10 e pipe fete rastay pani porche")])
    assert out["intent_model"]["loaded"] is True
    assert out["reports"][0]["intent"]["method"].startswith("intent-tfidf")


def test_not_water_supply_gets_no_weight():
    intent_model.load()
    out = run([fake("olpo brishtitei Mirpur 12 dube jay", hint="DMA-MDP-019")])
    item = out["reports"][0]
    assert item["symptom"] == "other" and item["is_water_supply"] is False
    mdp = out["by_dma"]["DMA-MDP-019"]
    assert mdp["score"] == 0.0 and mdp["distinct_count"] == 0
    assert mdp["other_count"] == 1 and mdp["other_reports"][0]["report_id"] == "T"


def test_model_cannot_silence_supply_words():
    intent_model.load()
    out = by_id(run(loader.load_base_reports())["reports"])
    r = out["RPT-1020"]
    assert r["symptom"] == "low_pressure"
    assert r["intent"]["unsure"] is True and "intent unsure" in r["review_reasons"]


def test_model_down_falls_back_to_rules():
    intent_model.unload()
    try:
        reports = loader.load_base_reports() + loader.load_burst_reports()
        out = run(reports)
        assert out["intent_model"]["loaded"] is False
        assert all(x["intent"]["method"] == "rules" for x in out["reports"])
        assert out["by_dma"]["DMA-DHN-003"]["distinct_count"] >= 6
    finally:
        intent_model.load()


def test_char_wb_matches_sklearn_rules():
    # sklearn pads each word with spaces and stops once a word is shorter than n
    assert intent_model.char_wb_ngrams("ab", 3, 5) == [" ab", "ab ", " ab "]
    assert intent_model.char_wb_ngrams("a", 3, 5) == [" a "]


def test_broad_text_backed_by_landmark_beats_hint():
    loc = rn.locate(fake("pressure at Mohammadpur is low", landmark="Beribadh", hint="DMA-MDP-007"), ALIASES, MASTER)
    assert loc["dma_id"] == "DMA-GUL-014" and loc["needs_review"] is True
