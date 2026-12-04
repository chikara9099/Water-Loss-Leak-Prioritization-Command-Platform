import pytest

from app.intel import pipeline
from app.intel import loader
from app.intel.ranker import build_queue

NOW = "2025-12-01T18:00:00Z"


def queue(scenarios=(), now=NOW, disabled=(), sample_crews=False):
    state = pipeline.build_state(scenarios)
    if sample_crews:
        state["crews"] = loader.read_crews(loader.DATA_PACK_DIR / "samples" / "crews.csv")
    return build_queue(pipeline.run(state, now, disabled), state)


def order(q):
    return [i["dma_id"] for i in q["items"]]


def item(q, dma_id):
    return [i for i in q["items"] if i["dma_id"] == dma_id][0]


def test_baseline_order():
    q = queue()
    assert order(q)[:2] == ["DMA-MDP-007", "DMA-GUL-014"]
    # everything else far below the two leaks
    assert q["items"][2]["rank_score"] < 0.1
    assert [i["rank"] for i in q["items"]] == list(range(1, 9))


def test_hospital_alone_does_not_rank_high():
    jtr = item(queue(), "DMA-JTR-002")
    assert jtr["factors"]["critical_sites"] == 1.0
    assert jtr["rank_score"] < 0.1


def test_gul_factors_visible():
    gul = item(queue(), "DMA-GUL-014")
    assert gul["factors"]["critical_sites"] >= 0.9   # given clinic + school, OSM sites add a little
    assert gul["factors"]["loss_volume"] > 0.2
    assert gul["urgency"] > 0.6                       # WO-8831 has 36h SLA left
    total = sum(gul["role_contributions"].values())
    assert abs(total - 1.0) < 0.01
    assert all(v > 0.1 for v in gul["role_contributions"].values())


def test_baseline_crew_suggestions():
    q = queue()
    mdp = item(q, "DMA-MDP-007")
    gul = item(q, "DMA-GUL-014")
    assert mdp["suggested_crew"] == "CREW-N1"
    assert gul["suggested_crew"] == "CREW-N1"
    assert "0 slot(s) left" in gul["crew_note"]
    assigned = [i for i in q["items"] if i["suggested_crew"]]
    assert len(assigned) == 2


def test_crew_limit_respected():
    # take MDP's slot away by pretending CREW-N1 has only one job
    state = pipeline.build_state()
    for c in state["crews"]:
        if c["crew_id"] == "CREW-N1":
            c["max_jobs_per_shift"] = 1
    q = build_queue(pipeline.run(state, NOW), state)
    assert item(q, "DMA-MDP-007")["suggested_crew"] == "CREW-N1"
    gul = item(q, "DMA-GUL-014")
    assert gul["suggested_crew"] is None
    assert "carry to next shift" in gul["crew_note"]


def test_scenario_b_dhn_third_and_no_crew():
    q = queue(["b"])
    assert order(q)[:3] == ["DMA-MDP-007", "DMA-GUL-014", "DMA-DHN-003"]
    dhn = item(q, "DMA-DHN-003")
    gul = item(q, "DMA-GUL-014")
    assert dhn["rank_score"] < gul["rank_score"] / 2
    assert dhn["suggested_crew"] is None
    assert "call centre" in dhn["crew_note"]
    assert dhn["review_required"] is True


def test_reports_role_moves_dhn_in_b():
    without = queue(["b"], disabled=["reports"])
    assert order(without).index("DMA-DHN-003") > 2


def test_temporal_role_changes_order():
    q = queue(disabled=["temporal"])
    assert order(q)[:2] == ["DMA-GUL-014", "DMA-MDP-007"]


def test_scenario_c_keeps_place_lower_score():
    base = queue()
    c = queue(["c"])
    assert set(order(c)[:2]) == {"DMA-MDP-007", "DMA-GUL-014"}
    for dma in ["DMA-MDP-007", "DMA-GUL-014"]:
        assert item(c, dma)["rank_score"] < item(base, dma)["rank_score"]
        assert item(c, dma)["review_required"] is True
    gul = item(c, "DMA-GUL-014")
    assert gul["as_of"] == "2025-12-01T14:32:00Z"
    assert "Review the evidence before dispatch" in gul["crew_note"]
    assert item(c, "DMA-MDP-007")["roles_missing"] == ["hydraulic"]


def test_scenario_a_jtr_stays_low():
    q = queue(["a"], "2025-12-02T06:00:00Z")
    jtr = item(q, "DMA-JTR-002")
    assert jtr["rank"] >= 3
    assert jtr["next_step"] == "data_billing_review"
    assert "billing_artifact" in jtr["patterns"]


def test_no_crew_on_shift_next_morning_with_sample_crews():
    q = queue(["a"], "2025-12-02T06:00:00Z", sample_crews=True)
    assert all(i["suggested_crew"] is None for i in q["items"])
    assert "carry to next shift" in item(q, "DMA-MDP-007")["crew_note"]


def test_next_day_roster_gives_day_crew():
    q = queue(["a"], "2025-12-02T06:00:00Z")
    assert item(q, "DMA-MDP-007")["suggested_crew"] == "CREW-D1"


def test_osm_sites_do_not_fill_the_factor():
    # MOT has only OSM sites (no given site): it must stay below a DMA with a given hospital
    q = queue()
    assert item(q, "DMA-MOT-012")["factors"]["critical_sites"] <= 0.65


def test_scenario_e_gul_drops():
    before = item(queue(), "DMA-GUL-014")
    q = queue(["e"], "2025-12-02T06:00:00Z")
    after = item(q, "DMA-GUL-014")
    assert order(q)[0] == "DMA-MDP-007"
    assert after["rank_score"] < before["rank_score"] / 2


@pytest.mark.xfail(reason="known miss on the generated history (weekday dip + noise): fixed in the R1 weekday step", strict=True)
def test_scenario_d_narrative_in_queue():
    mdp = item(queue(["d"], "2025-12-03T06:00:00Z"), "DMA-MDP-007")
    assert mdp["rank"] == 1
    assert "the new rise is demand" in mdp["narrative"]
    assert mdp["nrw_band_kl_day"][0] > 100


def test_item_has_contract_fields():
    gul = item(queue(), "DMA-GUL-014")
    for key in ["rank", "dma_id", "rank_score", "priority", "confidence", "confidence_band",
                "review_required", "factors", "patterns", "evidence", "conflicts", "caveats",
                "next_step", "alternatives", "suggested_crew", "roles_used", "roles_missing",
                "as_of", "policy_version", "model_version"]:
        assert key in gul, key


def test_scenario_e_gul_goes_to_monitor():
    q = queue(["e"], "2025-12-02T06:00:00Z")
    gul = item(q, "DMA-GUL-014")
    assert gul["next_step"] == "monitor"
    assert gul["urgency"] == 0.0
    assert gul["rank_score"] < 0.1
