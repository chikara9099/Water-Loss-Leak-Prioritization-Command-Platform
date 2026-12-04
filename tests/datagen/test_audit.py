"""Audit command + the fixes it motivated + contract coverage guard."""
import hashlib
import json

from datagen.audit import run_audit
from datagen.extras import boundaries_extended, crews_extended, original_event_annotations
from datagen.io import read_original, read_raw_csv
from datagen.paths import DATA_PACK, SAMPLES
from datagen.reports import BANK_PATH

CONTRACT = BANK_PATH.with_name("ingest_contract.json")

# The Data_Pack as shipped produces exactly these findings. If the organizers update the pack,
# this test fails on purpose: re-run the audit, update docs/DATA_PACK_AUDIT.md and the contract.
EXPECTED = {
    "I01-DMA-GUL-014", "I02-WO-8831", "I02-WO-9155", "I03-SLA", "I04-WO-9100", "I05-crew_lead_night",
    "I06a-DMA-MDP-007", "I06b-DMA-MDP-007-2025-12-03", "I07-holdout-ok", "I08-DMA-DHN-003-2025-12-01",
    "I09-invalid-keys", "R01-RPT-1003", "R02-landmark-field", "G01-metric-history", "G02-boundaries",
    "G03-critical-sites", "G04-pressure", "G05-crew-roster", "G06-landmark-coords",
    "G07-offline-DMA-MDP-007", "G08-WO-9155", "Q01-language-labels",
}


def _dp_hash():
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(DATA_PACK.rglob("*")) if p.is_file()}


def test_audit_is_read_only_and_has_no_errors():
    before = _dp_hash()
    F = run_audit()
    assert _dp_hash() == before
    assert not [f for f in F if f.severity == "error"]


def test_audit_finds_exactly_the_known_findings():
    assert {f.id for f in run_audit()} == EXPECTED


def test_every_finding_is_covered_by_a_contract_rule():
    rules = json.loads(CONTRACT.read_text(encoding="utf-8"))["rules"]
    covered = {p for r in rules for p in r["covers"]}
    for f in run_audit():
        prefix = f.id.split("-")[0]
        assert prefix in covered, f"audit finding {f.id} has no rule in ingest_contract.json"
    assert len({r["id"] for r in rules}) == len(rules)


# ---------------------------------------------------------------- the fixes
def test_original_event_annotations_match_signals():
    ev = {(e["dma_id"], e["type"], str(e["start"])[:10]): e for e in original_event_annotations()}
    gul = ev[("DMA-GUL-014", "physical_leak_onset", "2025-11-29")]          # signal, not the 12-01 tag
    assert str(gul["end"]).startswith("2025-12-01 20:15")                   # WO-8831 closure (scenario E)
    assert gul["magnitude"] == 37.0                                          # 72 - 35 kL apparent loss
    mdp = ev[("DMA-MDP-007", "physical_leak_onset", "2025-11-30")]
    assert str(mdp["end"]).startswith("2025-12-04")                          # still running on 12-03
    assert ("DMA-MDP-007", "heat_demand_surge", "2025-12-03") in ev          # multi-cause day
    assert all(e["event_id"].startswith("EV-ORIG-") for e in ev.values())


def test_annotations_in_built_labels(offline_build):
    ev = read_raw_csv(offline_build.labels / "events.csv")
    orig = ev[ev["event_id"].str.startswith("EV-ORIG-")]
    assert len(orig) == len(original_event_annotations())
    assert not ev["event_id"].duplicated().any()


def test_boundaries_extended_keeps_originals_and_covers_all():
    gj = boundaries_extended(42)
    orig = json.loads((SAMPLES / "dma_boundaries.geojson").read_text(encoding="utf-8"))
    for f in orig["features"]:
        assert f in gj["features"]
    ids = sorted(f["properties"]["dma_id"] for f in gj["features"])
    assert ids == sorted(read_original("dma_master")["dma_id"])
    for f in gj["features"]:
        if f["properties"].get("source") == "generated":
            ring = f["geometry"]["coordinates"][0]
            assert ring[0] == ring[-1] and len(ring) == 5


def test_crews_extended_covers_scenario_days():
    c = crews_extended(42)
    orig = read_original("crews")
    kept = c[c["source"] == "original"].drop(columns=["source", "generator_version", "seed"])
    assert (kept.sort_values("crew_id").reset_index(drop=True)
            .equals(orig.sort_values("crew_id").reset_index(drop=True)))
    days = set(c["shift_start"].str[:10])
    assert {"2025-12-02", "2025-12-03"} <= days
    assert not c.duplicated(["crew_id", "shift_start"]).any()


def test_generated_sla_budgets_follow_original_ranges(offline_build):
    wo = read_raw_csv(offline_build.generated / "work_orders_extended.csv")
    gen = wo[(wo["source"] == "generated") & (wo["status"] == "closed")].copy()
    import pandas as pd
    total = (pd.to_datetime(gen["closed_at"]) - pd.to_datetime(gen["opened_at"])) / pd.Timedelta(hours=1) \
        + gen["sla_hours_remaining"].astype(float)
    for prio, (lo, hi) in {"high": (300, 380), "medium": (80, 230), "low": (150, 240)}.items():
        t = total[gen["priority_hint"] == prio]
        assert ((t >= lo - 1) & (t <= hi + 1)).all(), prio
