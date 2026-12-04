"""Platform ingest contract: datagen/resources/ingest_contract.json, as executable tests.
Each test names the rule (Cxx) and the audit finding it guards (docs/DATA_PACK_AUDIT.md).
Inputs are the ORIGINAL Data_Pack files (read-only)."""
import pandas as pd
import pytest

from conftest import ROOT
from datagen.paths import DATA_PACK

S = DATA_PACK / "samples"
SC = DATA_PACK / "scenarios"
GEN = ROOT / "data" / "generated"


# ---------------------------------------------------------------- C01 (I09)
def test_invalid_rows_rejected_and_logged(adapter):
    adapter.ingest_metrics(S / "dma_metrics.csv")
    res = adapter.ingest_metrics(S / "invalid_ingest.csv")
    assert res["accepted"] == 0
    assert len(res["rejected"]) == 6
    assert all(r["reason"] for r in res["rejected"])


@pytest.mark.parametrize("invalid_first", [True, False])
def test_invalid_never_overwrites_valid(adapter, invalid_first):
    adapter.ingest_metrics(S / "dma_metrics.csv")
    files = [SC / "scenario_e_case_closure/dma_metrics_normalize.csv",
             SC / "scenario_d_combined_stress/dma_metrics_overlay.csv"]
    order = [S / "invalid_ingest.csv", *files] if invalid_first else [*files, S / "invalid_ingest.csv"]
    for f in order:
        adapter.ingest_metrics(f)
    assert adapter.metric_of_record("DMA-GUL-014", "2025-12-02")["metered_consumption_kl"] == 707.0
    assert adapter.metric_of_record("DMA-MDP-007", "2025-12-02")["metered_consumption_kl"] == 562.0
    assert adapter.metric_of_record("DMA-DHN-003", "2025-12-02") is None  # 'unknown_flag' row rejected


# ---------------------------------------------------------------- C02 (I08)
def test_intraday_overlay_is_point_check(adapter):
    adapter.ingest_metrics(S / "dma_metrics.csv")
    adapter.ingest_metrics(SC / "scenario_b_report_flood/dma_metrics_overlay.csv")
    rec = adapter.metric_of_record("DMA-DHN-003", "2025-12-01")
    assert (rec["metered_consumption_kl"], rec["inflow_kl"]) == (382.5, 392.0)  # daily row wins
    pts = adapter.point_checks("DMA-DHN-003", "2025-12-01")
    assert len(pts) == 1 and pts[0]["metered_consumption_kl"] == 382.0


# ---------------------------------------------------------------- C03 (I05)
def test_role_resolves_to_one_crew(adapter):
    adapter.ingest_crews(S / "crews.csv")
    at = "2025-12-01T18:00:00Z"
    assert adapter.resolve_crew("crew_lead_night", at, "acoustic_survey") == "CREW-N1"
    assert adapter.resolve_crew("crew_lead_night", at, "excavation_repair") is None  # CREW-N2 busy
    assert adapter.resolve_crew("crew_lead_night", at) == "CREW-N1"
    assert adapter.resolve_crew("crew_lead_day", at) is None  # off shift


# ---------------------------------------------------------------- C04 (I03)
def test_work_order_update_preserves_owner_and_audits(adapter):
    adapter.ingest_work_orders(S / "work_orders.csv")
    assert adapter.work_order("WO-8831")["sla_hours_remaining"] == 36  # stored as given
    assert adapter.work_order("WO-9100")["assignee_role"] is None      # literal 'null'
    adapter.apply_work_order_update(SC / "scenario_e_case_closure/work_order_update.json")
    wo = adapter.work_order("WO-8831")
    assert wo["status"] == "closed" and wo["assignee_role"] == "crew_lead_night"
    assert wo["closed_at"] == "2025-12-01T20:15:00Z" and wo["resolution_code"] == "leak_repaired"
    change = [a for a in adapter.work_order_audit("WO-8831") if a.get("event") == "status_change"]
    assert change and change[-1]["from"] == "open" and change[-1]["to"] == "closed"


# ---------------------------------------------------------------- C05 (G07)
def test_feed_status_and_retained_values(adapter):
    adapter.ingest_metrics(S / "dma_metrics.csv")
    adapter.ingest_feed_status(SC / "scenario_c_stale_pressure/pressure_feed_status.json")
    assert adapter.feed_state("DMA-GUL-014") == "stale"
    assert adapter.feed_state("DMA-MDP-007") == "offline"  # from sensors[], no flag token exists
    assert adapter.feed_state("DMA-DHN-003") == "live"
    gul = adapter.metric_of_record("DMA-GUL-014", "2025-12-01")
    assert gul["ts"] == "2025-12-01T00:00:00Z"                       # original observation time kept
    assert (gul["metered_consumption_kl"], gul["night_flow_kl_h"], gul["inflow_kl"]) == (706.0, 21.5, 778.0)
    assert {"stale", "estimated"} <= set(gul["data_quality_flags"])
    assert "stale" in adapter.metric_of_record("DMA-MDP-007", "2025-12-01")["data_quality_flags"]


# ---------------------------------------------------------------- C06 (I07)
def test_ground_truth_never_exposed(adapter):
    adapter.ingest_metrics(S / "dma_metrics.csv")
    rec = adapter.metric_of_record("DMA-GUL-014", "2025-12-01")
    assert "ground_truth_tag" not in rec
    assert isinstance(rec["data_quality_flags"], list)


# ---------------------------------------------------------------- C08 (I06b) optional
def test_multi_cause_day(adapter):
    if not hasattr(adapter, "active_patterns"):
        pytest.skip("adapter has no active_patterns() yet (required once the intelligence layer exists)")
    for f in (S / "dma_metrics.csv", SC / "scenario_d_combined_stress/dma_metrics_overlay.csv"):
        adapter.ingest_metrics(f)
    pats = adapter.active_patterns("DMA-MDP-007", "2025-12-03")
    assert {"heat_demand_surge", "physical_leak"} <= set(pats)


# ---------------------------------------------------------------- C09 (G08) optional
def test_unsupported_suspected_leak_is_verification_first(adapter):
    if not hasattr(adapter, "recommended_action"):
        pytest.skip("adapter has no recommended_action() yet (required once ranking exists)")
    adapter.ingest_metrics(S / "dma_metrics.csv")
    adapter.ingest_work_orders(S / "work_orders.csv")
    act = adapter.recommended_action("WO-9155")
    assert act["mode"] == "verify_first" and act["confidence"] in ("low", "review_required")
    assert not act.get("auto_dispatch", False)


# ---------------------------------------------------------------- C14 (G01-G06)
def test_extended_sources_labelled():
    if not GEN.exists():
        pytest.skip("run `python -m datagen build` first")
    for f in ("dma_metrics_extended.csv", "critical_sites_extended.csv", "crews_extended.csv",
              "pressure_events_extended.csv"):
        df = pd.read_csv(GEN / f, dtype=str, keep_default_na=False)
        assert "source" in df.columns and (df["source"] != "").all(), f
    import json
    gj = json.loads((GEN / "dma_boundaries_extended.geojson").read_text(encoding="utf-8"))
    synth = [f for f in gj["features"] if f["properties"].get("source") == "generated"]
    assert synth and all("geometry_note" in f["properties"] for f in synth)
