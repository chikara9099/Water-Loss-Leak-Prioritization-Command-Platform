from app.intel import pipeline

NOW = "2025-12-01T18:00:00Z"


def fused(scenarios=(), now=NOW, disabled=()):
    out = pipeline.run(pipeline.build_state(scenarios), now, disabled)
    return {d: v["fusion"] for d, v in out["dmas"].items()}


def test_baseline_gul_corroborated_and_high():
    f = fused()["DMA-GUL-014"]
    assert "F6" in f["rules_fired"]
    assert f["likelihood"] > 0.7
    assert f["confidence_band"] == "high"
    assert f["review_required"] is False
    assert f["next_step"] == "acoustic_survey_verify"
    assert "night_flow_uplift" in f["patterns"] and "report_cluster" in f["patterns"]


def test_baseline_quiet_dma():
    f = fused()["DMA-UTT-011"]
    assert f["likelihood"] < 0.05
    assert f["next_step"] == "monitor"
    assert f["rules_fired"] == []


def test_confidence_never_above_generated_cap():
    for f in fused().values():
        assert f["confidence"] <= 0.85


def test_scenario_a_billing_artifact():
    f = fused(["a"], "2025-12-02T06:00:00Z")["DMA-JTR-002"]
    assert "F2" in f["rules_fired"]
    assert f["next_step"] == "data_billing_review"
    assert f["hypotheses"][0]["cause"] == "data_artifact"
    assert f["review_required"] is True
    assert f["confidence"] <= 0.55
    assert f["likelihood"] < 0.1


def test_scenario_b_report_driven_verify_first():
    f = fused(["b"])["DMA-DHN-003"]
    assert "F1" in f["rules_fired"]
    assert f["next_step"] == "call_back_reporters"
    assert f["review_required"] is True
    assert f["confidence_band"] == "medium"
    assert f["confidence"] <= 0.55
    # reports alone stay well below a real leak
    assert f["likelihood"] <= 0.40
    gul = fused(["b"])["DMA-GUL-014"]
    assert f["likelihood"] < gul["likelihood"] / 2


def test_scenario_c_degraded_confidence():
    out = fused(["c"])
    gul = out["DMA-GUL-014"]
    assert "F4" in gul["rules_fired"]
    assert gul["confidence_band"] == "medium"
    assert gul["confidence"] <= 0.60
    assert gul["review_required"] is True
    assert gul["as_of"] == "2025-12-01T14:32:00Z"
    assert any("3h28m" in c for c in gul["caveats"])
    assert "stale_data" in gul["patterns"]

    mdp = out["DMA-MDP-007"]
    assert "F5" in mdp["rules_fired"]
    assert mdp["roles_missing"] == ["hydraulic"]
    assert mdp["confidence_band"] == "low"
    assert mdp["review_required"] is True
    assert any("offline since 2025-12-01T10:05:00Z" in c for c in mdp["caveats"])

    dhn = out["DMA-DHN-003"]
    assert dhn["roles_missing"] == []
    assert "F4" not in dhn["rules_fired"]


def test_scenario_c_lowers_confidence_but_keeps_suspicion():
    base = fused()
    c = fused(["c"])
    for dma in ["DMA-GUL-014", "DMA-MDP-007"]:
        assert c[dma]["confidence"] < base[dma]["confidence"]
        assert c[dma]["likelihood"] > 0.7


def test_b_and_c_together():
    out = fused(["b", "c"])
    assert "F1" in out["DMA-DHN-003"]["rules_fired"]
    assert out["DMA-GUL-014"]["confidence_band"] == "medium"
    assert out["DMA-MDP-007"]["confidence_band"] == "low"


def test_scenario_d_two_cause_narrative():
    f = fused(["d"], "2025-12-03T06:00:00Z")["DMA-MDP-007"]
    assert "F3" in f["rules_fired"]
    assert "the new rise is demand" in f["narrative"]
    causes = [h["cause"] for h in f["hypotheses"] if h["score"] > 0.3]
    assert "physical_loss" in causes and "demand_surge" in causes


def test_scenario_e_gul_settles():
    before = fused()["DMA-GUL-014"]
    after = fused(["e"], "2025-12-02T06:00:00Z")["DMA-GUL-014"]
    assert after["likelihood"] < before["likelihood"] / 2
    assert after["next_step"] != "acoustic_survey_verify"


def test_role_down_is_surfaced():
    f = fused(disabled=["reports"])["DMA-GUL-014"]
    assert f["roles_missing"] == ["reports"]
    assert "F5" in f["rules_fired"]
    assert f["review_required"] is True
    assert any("reports role unavailable" in c for c in f["caveats"])


def test_reports_role_changes_dhn_in_b():
    with_reports = fused(["b"])["DMA-DHN-003"]
    without = fused(["b"], disabled=["reports"])["DMA-DHN-003"]
    assert with_reports["likelihood"] > without["likelihood"] + 0.2


def test_never_suggests_excavation():
    for scen, now in [((), NOW), (("a",), "2025-12-02T06:00:00Z"), (("b", "c"), NOW), (("d",), "2025-12-03T06:00:00Z")]:
        for f in fused(scen, now).values():
            assert "excavat" not in f["next_step"]
            assert all("excavat" not in a for a in f["alternatives"])


def test_unsupported_suspected_leak_is_verify_first():
    # WO-9155 (JTR): suspected leak, but no metric or pressure evidence (contract C09)
    st = pipeline.build_state([])
    out = pipeline.run(st, "2025-12-01T18:00:00Z")
    f = out["dmas"]["DMA-JTR-002"]["fusion"]
    assert "F7" in f["rules_fired"]
    assert f["unsupported_work_order"] == "WO-9155"
    assert f["mode"] == "verify_first"
    assert f["confidence_band"] == "low"
    assert f["auto_dispatch"] is False


def test_supported_suspected_leak_is_not_f7():
    st = pipeline.build_state([])
    out = pipeline.run(st, "2025-12-01T18:00:00Z")
    assert "F7" not in out["dmas"]["DMA-GUL-014"]["fusion"]["rules_fired"]


def test_two_causes_in_active_patterns():
    st = pipeline.build_state(["d"])
    out = pipeline.run(st, "2025-12-03T06:00:00Z")
    assert {"physical_leak", "heat_demand_surge"} <= set(out["dmas"]["DMA-MDP-007"]["fusion"]["active_patterns"])
