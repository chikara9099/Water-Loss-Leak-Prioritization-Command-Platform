# Data_Pack audit

**Command:** `python -m datagen audit [--json PATH]`. It is read-only: it never writes to
`Data_Pack/`, and a test checks this by hashing every file. The exit code is 1 only if a
schema, reference or physical-invariant error is found.

**Result for the Data_Pack as shipped:** 0 errors, 13 inconsistencies, 8 gaps, 1 documented quirk.

* Every sample and scenario file validates against its schema (CSV pipe flags become arrays, and
  the literal `null` assignee becomes JSON null).
* Every `dma_id`, `dma_id_hint` and `assignee_role` resolves.
* `night_flow_kl_h < inflow_kl / 24` holds on every metric row, base and scenario.
* Every centroid, critical site, landmark and report coordinate lies inside its DMA polygon
  where one exists.

## Policy

1. **Original values are never changed** (enforced by tests). The judges replay scenarios against
   the original pack, so the platform must handle these issues as shipped.
2. **Gaps are filled in the extended set**, always labelled with `source`.
3. **Inconsistencies get evaluation annotations** (`data/labels/events.csv`, ids `EV-ORIG-###`)
   and/or a **platform rule** in `datagen/resources/ingest_contract.json`. Contract rules are
   enforced by `tests/contract/` against the backend (see the last section).

## Inconsistencies

| Id | Finding | Handling | Rule |
|---|---|---|---|
| I01 | **DMA-GUL-014 leak tagged two days late.** Apparent loss is 35 → 42 → 55 → 72 kL and night flow 18.2 → 21.5 from 11-29, but `physical_leak_onset` appears only on 12-01. | Annotation `EV-ORIG-001`: leak from 2025-11-29 until WO-8831 closes (12-01 20:15Z), +37 kL/day. Score against it, so a detection on 11-29/30 is a true positive. | C07 |
| I02 | **WO-8831 (GUL-014) opened 11-18 and WO-9155 (JTR-002) opened 11-30**, both before the DMA's first metric row, so no metric evidence predates them. | Keep. Work-order age is not evidence of leak duration. | C09 |
| I03 | **SLA budgets can't be derived.** Age at 12-01 16:00Z + `sla_hours_remaining` gives high 356 h, medium 222 h and 82 h, low 170 h. Medium differs 2.7×, and low < high. | Keep the field as given. **Fixed in the extended set:** generated WOs now draw their budget from these implied ranges (high 300–380 h, medium 80–230 h, low 150–240 h) instead of a 72/168/336 h table. | C04 |
| I04 | WO-9100 (meter audit, DHN-003) opened 11-29 14:00, before the billing-batch row of 11-30. | Keep; it's plausible. Don't infer causality from work-order order. | C13 |
| I05 | **`crew_lead_night` belongs to CREW-N1 (acoustic, available) and CREW-N2 (repair, busy).** A work order's role doesn't identify a crew. | Platform resolves role → crew by crew type, status and shift time. | C03 |
| I06a | MDP-007 is tagged `physical_leak_onset` on 3 consecutive days. The tag marks leak *days*, not just the onset. | Evaluate with `events.csv` windows (`EV-ORIG-004`: 11-30 → still running on 12-03). | C07 |
| I06b | **MDP-007 12-03 (scenario D) is tagged only `heat_demand_surge`, but apparent loss is 167 kL** (baseline 10); the leak is still running. | Annotated as a multi-cause day (`EV-ORIG-004` leak + `EV-ORIG-010` heat). Platform must report both. | C08 |
| I07 | The holdout negative control is tagged `ok`; clean rows elsewhere have an empty tag. | `''` and `ok` both mean "no event". Tags are never used at inference. | C06 |
| I08 | **Scenario B's 18:00 overlay disagrees with the daily row** for DHN-003 12-01: consumption 382.0 vs 382.5, inflow 391.5 vs 392.0. Night flow matches. | The daily row is the value of record; the intraday row is a point check. | C02 |
| I09 | **`invalid_ingest.csv` rows share keys with scenario rows** (GUL-014 12-02 = scenario E, MDP-007 12-02 = scenario D). | Reject invalid rows before merging, so they can never overwrite valid ones in any order (tested both orders). | C01 |
| R01 | RPT-1003 ("no water") is `duplicate_of` RPT-1001 ("low pressure"). | Deduplicate by incident (place + time + similarity), not by intent. | C11 |
| R02 | **The `landmark` field is filled even when the text names no place** (RPT-B-0004 "চাপ একদম কম", "pressure very low"). | Ignore the field when evaluating text → DMA mapping; show it only as reporter metadata. | C12 |

## Gaps

| Id | Gap | Filled by |
|---|---|---|
| G01 | Metric history: 4 days for GUL/DHN/MDP-007, 1 day for the other 5 DMAs | `dma_metrics_extended.csv`: 90-day backcast, `source=generated`/`derived_yorkshire` |
| G02 | Polygons for 2 of 8 DMAs | `dma_boundaries_extended.geojson`: originals verbatim, plus synthetic squares of the same size for the other 6 (`source=generated`, `geometry_note`) |
| G03 | No critical sites for BRD-005, MDP-019, MOT-012, UTT-011 | `critical_sites_extended.csv` (OSM or synthetic) |
| G04 | No pressure events or sensors for 5 DMAs | `pressure_events_extended.csv` covers all 8 |
| G05 | No crew shifts for the scenario days 12-02 and 12-03 | `crews_extended.csv`: planned roster for both days (`status` = planned availability) |
| G06 | All 8 landmark coordinates equal the DMA centroid | Documented. Landmarks add no position precision. |
| G07 | SNS-MDP-07B is **offline**, but there is no `offline` flag token; the overlay says only `stale` | Platform reads offline status from `sensors[]` (C05) |
| G08 | WO-9155 (suspected leak, JTR-002) has no supporting metric or pressure signal | A valid verification-first, low-confidence case (C09) |

## Documented quirk (intended)

| Id | Quirk | Rule |
|---|---|---|
| Q01 | RPT-1003 is Bangla script labelled `mixed`; RPT-1010 and RPT-1020 are Banglish labelled `en` | C10: detect language from the text |

Other README quirks are handled by ingest and generation and are not repeated here: partial
`duplicate_of`, literal `null`, missing hints and coordinates, and negative billing apparent loss.

## Evaluation annotations (`data/labels/events.csv`, `EV-ORIG-*`)

| Id | DMA | Event | Window | Basis |
|---|---|---|---|---|
| EV-ORIG-001 | GUL-014 | leak (incipient) | 11-29 → 12-01 20:15Z | apparent loss > 1.15× baseline; WO-8831 closure |
| EV-ORIG-002 | MDP-007 | heat surge | 11-29 | tag; consumption +7.45%, night flow flat |
| EV-ORIG-003 | DHN-003 | billing artifact | 11-30 | flag; apparent loss −129.3 kL |
| EV-ORIG-004 | MDP-007 | leak (abrupt) | 11-30 → still running on 12-03 | apparent loss > 3× baseline |
| EV-ORIG-005/006 | MDP-007 / GUL-014 | feed stale/offline | from `last_live_at` | scenario C `sensors[]` |
| EV-ORIG-007 | DHN-003 | viral report burst | 12-01 17:00–17:18Z | scenario B, metrics flat |
| EV-ORIG-008 | BRD-005 | leak | 12-02 | holdout file |
| EV-ORIG-009 | JTR-002 | billing artifact | 12-02 | scenario A |
| EV-ORIG-010 | MDP-007 | heat surge (multi-cause) | 12-03 | scenario D tag; leak still running |

Magnitudes are computed from the rows; nothing is invented. These are **evaluation-only**:
`load_for_inference` never reads `data/labels/`.

## Platform ingest contract: making sure the backend handles this

`datagen/resources/ingest_contract.json` lists rules C01–C14, each linked to the findings above.
`tests/contract/` turns the testable rules into tests that run against an **adapter** the backend
provides:

```bash
pytest tests/contract                                                      # reference adapter
PLATFORM_ADAPTER=backend.contract_adapter:Adapter pytest tests/contract    # the real backend
```

* The adapter interface is documented at the top of `tests/contract/reference_adapter.py`:
  `ingest_metrics`, `metric_of_record`, `point_checks`, `ingest_feed_status`, `feed_state`,
  `ingest_crews`, `resolve_crew`, `ingest_work_orders`, `apply_work_order_update`, `work_order`,
  `work_order_audit`.
* The in-memory **reference adapter** passes every required test. It proves the suite is
  consistent and shows what each rule means.
* Two tests are **optional until the intelligence layer exists**: C08 `active_patterns`
  (multi-cause day) and C09 `recommended_action` (verification-first). They skip while the
  adapter lacks those methods, and become mandatory once it has them.
* **Coverage guard** (`tests/datagen/test_audit.py`): every audit finding must map to a contract
  rule, and the audit must produce exactly the known set of findings. If the organizers change
  the Data_Pack, this fails on purpose; re-run the audit and update this document and the
  contract.
* Rules C07, C10, C11 and C12 are **evaluation rules**. They apply to how the intelligence roles
  are scored, not to ingest.
