from app.intel import pipeline
from app.intel.ranker import build_queue

NOW = "2025-12-01T18:00:00Z"
BANNED = ["theft", "illegal", "stolen", "fraud", "চুরি", "অবৈধ"]


def item(scenarios, dma_id, now=NOW):
    state = pipeline.build_state(scenarios)
    out = pipeline.run(state, now)
    q = build_queue(out, state)
    it = [i for i in q["items"] if i["dma_id"] == dma_id][0]
    return it, out["dmas"][dma_id]


def test_gul_alert_numbers_match_fields():
    it, roles = item((), "DMA-GUL-014")
    nf = "%+.0f%%" % roles["temporal"]["night_flow_pct"]
    assert nf in it["alert_en"]
    lo, hi = it["nrw_band_kl_day"]
    assert "NRW band %d-%d kL/day" % (lo, hi) in it["alert_en"]
    assert "WO-8831 open 13d" in it["alert_en"]
    assert "PRIORITY CASE: DMA-GUL-014 | Rank #2" in it["alert_en"]
    assert "night_flow_pct" in it["cited_fields"]


def test_gul_bangla_alert():
    it, _ = item((), "DMA-GUL-014")
    assert "বেড়িবাঁধ" in it["alert_bn"]
    assert "১৮% বেশি" in it["alert_bn"]
    assert "আস্থা উচ্চ" in it["alert_bn"]


def test_scenario_c_bangla_says_delay_and_medium():
    it, _ = item(("c",), "DMA-GUL-014")
    assert "৩ ঘণ্টা ২৮ মিনিট দেরি" in it["alert_bn"]
    assert "আস্থা মাঝারি" in it["alert_bn"]
    assert "stale since 2025-12-01T14:32:00Z" in it["alert_en"]
    mdp, _ = item(("c",), "DMA-MDP-007")
    assert "সেন্সর বন্ধ" in mdp["alert_bn"]
    assert "আস্থা কম" in mdp["alert_bn"]


def test_scenario_b_alert_is_verify_first():
    it, _ = item(("b",), "DMA-DHN-003")
    assert "6 distinct reports (10 raw) in 1h, mostly no water" in it["alert_en"]
    assert "Signals disagree" in it["alert_en"]
    assert "Call back reporters" in it["alert_en"]
    assert "আগে অভিযোগগুলো যাচাই" in it["alert_bn"]
    # 8 of the 10 burst reports are social: shown in the alert, both languages, and the evidence
    assert "80% of reports from social media" in it["alert_en"]
    assert "৮০% অভিযোগ সামাজিক মাধ্যম" in it["alert_bn"]
    assert "80% of reports from social media (8 of 10)" in it["evidence"]


def test_scenario_a_alert_says_data_issue():
    it, _ = item(("a",), "DMA-JTR-002", "2025-12-02T06:00:00Z")
    assert "suspected billing data issue" in it["alert_en"]
    assert "পাইপ লিক নয়" in it["alert_bn"]


def test_old_reports_left_out_of_alert():
    it, _ = item(("d",), "DMA-MDP-007", "2025-12-03T06:00:00Z")
    assert "distinct report" not in it["alert_en"]
    assert "the new rise is demand" in it["alert_en"]


def test_safe_wording_everywhere():
    for scen, now in [((), NOW), (("a",), "2025-12-02T06:00:00Z"), (("b", "c"), NOW),
                      (("d",), "2025-12-03T06:00:00Z"), (("e",), "2025-12-02T06:00:00Z")]:
        state = pipeline.build_state(scen)
        q = build_queue(pipeline.run(state, now), state)
        for i in q["items"]:
            text = (i["alert_en"] + " " + i["alert_bn"]).lower()
            for word in BANNED:
                assert word not in text, (i["dma_id"], word)
            assert "excavat" not in i["next_step"]
