from app.intel import loader
from app.intel.temporal import score_dma

NOW = "2025-12-01T18:00:00Z"


def base_rows():
    return loader.load_base_metrics()


def with_scenario(name):
    return loader.load_base_metrics() + loader.load_scenario_metrics(name)


def test_gul_slow_leak():
    r = score_dma(base_rows(), "DMA-GUL-014", NOW)
    assert r["pattern"] == "leak"
    assert 15 <= r["night_flow_pct"] <= 21
    assert r["excess_loss_kl_day"] > 25
    assert r["score"] > 0.5


def test_gul_leak_is_emerging_on_nov_30():
    r = score_dma(base_rows(), "DMA-GUL-014", "2025-11-30T18:00:00Z")
    assert r["pattern"] == "leak"
    full = score_dma(base_rows(), "DMA-GUL-014", NOW)
    assert r["score"] < full["score"]


def test_dhn_billing_artifact():
    r = score_dma(base_rows(), "DMA-DHN-003", "2025-11-30T18:00:00Z")
    assert r["pattern"] == "billing_artifact"
    assert r["score"] == 0.0


def test_dhn_after_artifact_is_quiet():
    # the artifact day must not bend the baseline for the next day
    r = score_dma(base_rows(), "DMA-DHN-003", NOW)
    assert r["pattern"] == "none"


def test_scenario_a_jtr_billing():
    r = score_dma(with_scenario("a"), "DMA-JTR-002", "2025-12-02T06:00:00Z")
    assert r["pattern"] == "billing_artifact"
    assert r["score"] == 0.0


def test_mdp_heat_day_is_not_a_leak():
    r = score_dma(base_rows(), "DMA-MDP-007", "2025-11-29T18:00:00Z")
    assert r["pattern"] == "demand_surge"
    assert r["score"] == 0.0


def test_mdp_big_leak():
    r = score_dma(base_rows(), "DMA-MDP-007", NOW)
    assert "leak" in r["pattern"]
    assert r["excess_loss_kl_day"] > 120
    assert r["score"] > 0.9


def test_scenario_d_two_causes():
    rows = with_scenario("d")
    r = score_dma(rows, "DMA-MDP-007", "2025-12-03T06:00:00Z")
    assert r["pattern"] == "leak+demand"
    assert r["excess_loss_kl_day"] > 120
    # the new rise on 12-03 is demand, the loss barely moves
    assert r["day_change"]["demand_part"] > 30
    assert abs(r["day_change"]["loss_part"]) < 10


def test_scenario_e_gul_back_to_normal():
    rows = with_scenario("e")
    before = score_dma(rows, "DMA-GUL-014", NOW)
    after = score_dma(rows, "DMA-GUL-014", "2025-12-02T06:00:00Z")
    assert after["pattern"] == "none"
    assert after["score"] < before["score"]


def test_scenario_b_intraday_row_is_not_a_new_day():
    rows = with_scenario("b")
    r = score_dma(rows, "DMA-DHN-003", NOW)
    assert r["day"] == "2025-12-01"
    assert r["obs_ts"] == "2025-12-01T00:00:00Z"
    assert r["pattern"] == "none"


def test_scenario_c_keeps_values_and_adds_flags():
    rows = with_scenario("c")
    r = score_dma(rows, "DMA-GUL-014", NOW)
    assert r["obs_ts"] == "2025-12-01T00:00:00Z"
    assert r["values"]["night_flow_kl_h"] == 21.5
    assert "stale" in r["flags"] and "estimated" in r["flags"]
    assert r["overlay_ts"] == "2025-12-01T18:00:00Z"


def test_holdout_brd_flagged_utt_not():
    rows = base_rows()
    rows = rows + loader.read_holdout(loader.DATA_PACK_DIR / "samples" / "holdout_injection.csv", rows)
    brd = score_dma(rows, "DMA-BRD-005", "2025-12-02T06:00:00Z")
    utt = score_dma(rows, "DMA-UTT-011", "2025-12-02T06:00:00Z")
    assert brd["night_flow_only"] is True
    assert brd["pattern"] == "night_flow_uplift"
    assert 0 < brd["score"] <= 0.6
    assert utt["pattern"] == "none"
    assert utt["score"] == 0.0


def test_quiet_dmas():
    rows = base_rows()
    for dma in ["DMA-UTT-011", "DMA-MOT-012", "DMA-BRD-005", "DMA-MDP-019", "DMA-JTR-002"]:
        r = score_dma(rows, dma, NOW)
        assert r["pattern"] == "none", dma
        assert r["score"] == 0.0, dma


def test_matches_ground_truth_labels():
    # labels are read here only, never inside score_dma
    rows = base_rows()
    labels = loader.read_labels(loader.DATA_PACK_DIR / "samples" / "dma_metrics.csv")
    expected = {
        "physical_leak_onset": "leak",
        "billing_batch_artifact": "billing_artifact",
        "heat_demand_surge": "demand_surge",
    }
    for (dma, ts), tag in labels.items():
        r = score_dma(rows, dma, ts[:10] + "T18:00:00Z")
        assert expected[tag] in r["pattern"], (dma, ts, tag, r["pattern"])


def test_evidence_names_fields():
    r = score_dma(base_rows(), "DMA-GUL-014", NOW)
    text = " ".join(r["evidence"])
    assert "night_flow_kl_h" in text
    assert "inflow_kl" in text
    assert "generated" in text


def test_weekday_baseline_used_on_generated_history():
    r = score_dma(base_rows(), "DMA-MDP-007", "2025-11-29T18:00:00Z")
    assert r["weekday_adjusted"] is True
    assert r["pattern"] == "demand_surge"
    assert r["consumption_jump_pct"] >= 3.0
    assert any("weekday" in line for line in r["evidence"])


def test_no_weekday_profile_on_flat_history():
    # history with no weekday pattern (like the Data_Pack rows): plain 28-day baseline
    rows = []
    for i in range(40):
        day = "2025-10-%02d" % (i + 1) if i < 31 else "2025-11-%02d" % (i - 30)
        rows.append({"dma_id": "DMA-X", "ts": day + "T00:00:00Z", "obs_type": "daily",
                     "metered_consumption_kl": 500.0 + (i % 3), "night_flow_kl_h": 10.0,
                     "inflow_kl": 520.0 + (i % 3), "flags": ["ok"], "is_generated": True, "source": "test"})
    r = score_dma(rows, "DMA-X", "2025-11-09T18:00:00Z")
    assert r["weekday_adjusted"] is False
    assert r["pattern"] == "none"


def test_steady_level_is_not_a_demand_surge():
    # DHN real rows sit above the generated history for days: a seam, not a surge
    r = score_dma(base_rows(), "DMA-DHN-003", NOW)
    assert r["pattern"] == "none"
    assert any("steady level" in line for line in r["evidence"])
