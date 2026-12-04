# Intel Service API

The intel service runs the three roles (temporal, hydraulic, reports), fusion and the ranker, and returns the ranked queue. It runs on port **8001**.

```
docker compose up --build intel
curl localhost:8001/health
curl "localhost:8001/queue?scenarios=b,c"
```

## Endpoints

| Method | Path | Use |
|---|---|---|
| GET | `/health` | status, versions, disabled roles, intent model status |
| GET | `/queue?scenarios=b,c&now=...` | queue built from the files: generated extended data (`data/generated/*_extended.csv`, falls back to the Data_Pack samples) plus the Data_Pack scenario files. `scenarios` is any of `a,b,c,d,e`, and `h` adds the completed holdout rows. `now` is optional; by default the clock moves to the newest real timestamp (generated rows are ignored for this) |
| POST | `/score` | queue built from a state you send (backend → intel). See below |
| GET | `/roles` | which roles are up |
| POST | `/roles/{temporal\|hydraulic\|reports}/disable` | switch a role off (role-down demo). `/enable` switches it back |
| POST | `/models/intent/unload` | reports role uses its keyword rules (model-down demo). `/load` loads the model file again |
| POST | `/models/explainer/unload` | drop the advisory LightGBM model check; fusion runs as before, alerts say "rules only". `/load` loads it again |
| GET | `/metrics` | Prometheus text: requests, errors, rules fired (incl. F9), role up, intent and explainer model loaded, review count |

## For the backend: `POST /score`

Send everything from the database in the row format of `backend/app/common/schema.py`:

```json
{
  "now": "2025-12-01T18:00:00Z",
  "state": {
    "metrics":         [ {"dma_id", "ts", "obs_type", "metered_consumption_kl", "night_flow_kl_h", "inflow_kl", "flags": [], "is_generated", "source"} ],
    "reports":         [ {"report_id", "ts", "channel", "text", "language", "landmark", "dma_id_hint", "lat", "lon", "duplicate_of"} ],
    "pressure_events": [ {"event_id", "dma_id", "ts_start", "ts_end", "severity", "pressure_kpa", "sensor_id", "feed_status"} ],
    "work_orders":     [ {"wo_id", "dma_id", "opened_at", "type", "status", "priority_hint", "sla_hours_remaining", "assignee_role", "closed_at", "resolution_code", "notes"} ],
    "feed":            {"global_ingest_status": "degraded", "sensors": [ {"sensor_id", "dma_id", "feed_status", "last_live_at"} ]},
    "master":          [ {"dma_id", "name", "zone_code", "lat", "lon", "population_est", "pipe_km_est"} ],
    "gazetteer":       [ {"landmark_id", "landmark", "aliases": ["..."], "dma_id", "lat", "lon"} ],
    "critical_sites":  [ {"site_id", "name", "site_type", "dma_id", "lat", "lon"} ],
    "crews":           [ {"crew_id", "crew_name", "crew_type", "assignee_role", "shift", "shift_start", "shift_end", "status", "base_zone_code", "max_jobs_per_shift"} ]
  }
}
```

Rules:
- `null` means a real null. Never send the string `"null"`.
- `flags` is a list, for example `["stale", "estimated"]`.
- `obs_type` is `daily`, `intraday_check` (scenario B's 18:00 row) or `flags_only` (scenario C overlay, no values).
- `feed` can be `null` when there is no feed status file.
- `master` can be a list or an object keyed by `dma_id`.
- **Never send `ground_truth_tag`.**
- Generated history rows must be in `metrics` with `is_generated: true`. The temporal role needs 28 days before the latest day.
- Work orders may carry `source`; generated ones never move the clock.
- Critical sites may carry `dma_assignment`. Only `given` sites count fully; OSM (`approximate`) sites count half and add at most 0.15 together.
- Reports: the last 7 days are listed, only the last 3 days are scored and sent to review.
- A pressure event with no end counts fully for 48h, then fades with a 24h half-life.
- A missing key gives a 400 error naming the key.

When intel is down, the backend uses its own fallback ranker and marks every item `review_required`.

## For the UI: queue item fields

Real outputs for every scenario are in `ui/mock/queue_*.json` (baseline, a, b, c, b_c, d, e, h).

| Field | Show it as |
|---|---|
| `rank`, `dma_id`, `name` | queue row |
| `rank_score`, `priority`, `likelihood`, `consequence`, `urgency` | score bars |
| `confidence`, `confidence_band` (high / medium / low) | badge |
| `data_quality`, `evidence_certainty`, `p_leak` (fusion output, fusion-1.2) | the two parts of the confidence: "data is fresh and complete" vs "evidence is clear-cut" |
| `review_required` | "Review required" tag. The assign button needs a review tick |
| `factors` | factor bars: temporal, hydraulic, reports, critical_sites, loss_volume, population, urgency |
| `role_contributions` | share of the likelihood from each role (adds up to 1) |
| `patterns` | chips (night_flow_uplift, loss_widening, billing_artifact, demand_surge, report_cluster, pressure_event, stale_data) |
| `hypotheses` | "Alternatives considered" (physical_loss, demand_surge, data_artifact, unverified_complaints) |
| `evidence` | evidence list, each line names its field |
| `conflicts` | "Signals disagree" panel |
| `caveats` | warning lines (stale feed, offline, generated baseline) |
| `narrative` | two-cause text (scenario D) |
| `next_step`, `alternatives` | recommended action + other options |
| `mode` | `verify_first` (review needed) or `assign_after_review`. `auto_dispatch` is always `false` |
| `active_patterns` | every cause active on the day, e.g. `["physical_leak", "heat_demand_surge"]` (scenario D) |
| `unsupported_work_order` | a suspected-leak WO with no metric or pressure evidence (rule F7, e.g. WO-9155) |
| `model_check` | advisory: `{available, version, causes: {cause: {p, threshold, flagged}}, evidence: {cause: [{field, label, value, contribution}]}}`. Show as "Model check" with the top fields per flagged cause. `available: false` + `reason` when unloaded or a role is disabled |
| `model_notes` | demand-surge disagreements between the model check and the rules (no forced review) |
| `humans_decide` | "Humans still decide" box |
| `suggested_crew`, `crew_note` | crew suggestion (never automatic) |
| `nrw_band_kl_day` | NRW band, kL/day |
| `as_of` | "rank frozen at" time when the feed is stale |
| `roles_used`, `roles_missing` | role status |
| `alert_en`, `alert_bn` | alert text, with an EN / বাংলা toggle |
| `cited_fields` | which stored field each number came from |
| `policy_version`, `model_version`, `ranker_version` | footer |

Top level: `now` (sim clock for the header), `global_ingest_status` (show a banner when it isn't `ok`), `reports_needing_review`, `disabled_roles`, `versions`, `intent_model` (`loaded`, `version`; `fallback: "rules"` when it is off).

## Model notes (versions in `/health`)

- **R1 temporal-1.2:** leak alarm = Z-score OR CUSUM vote, tuned in the teammate's experiment
  (`docs/EXPERIMENT_TEMPORAL.md`): Z-score on a 21-day baseline (mean z of night flow and loss
  ≥ 1.65 for 2 days), CUSUM on a 56-day baseline (sum ≥ 2.27). The CUSUM alarm also needs today's
  effect ≥ 0.65%, so a repaired leak stops alarming. Weekday-aware consumption baseline; demand
  surge needs inflow to rise too and a fresh jump of ≥ 3%. Small effects (< 3%) lower confidence.
- **R2 hydraulic-1.3:** re-tuned weights from `docs/EXPERIMENT_HYDRAULIC.md`: pressure 0.89, work
  orders 0.11, 12 h fade, full work-order weight at 3.3 days, audits ≈ 0.04. SLA counted down from
  the snapshot 2025-12-01T12:00Z. A work order is closed only from its `closed_at`.
  hydraulic-1.4: a feed snapshot (and `global_ingest_status`) from after `now` is ignored, so
  replaying or validating an earlier day never sees scenario C's 12-01 feed.
  hydraulic-1.5: with no feed file, the feed status comes from the **latest** pressure event (it
  was the first one), and a stale / offline status on an event counts for 24 h only. Before this,
  a DMA whose first known event said `stale` crashed fusion (`stale_minutes` was `None`), which
  `POST /score` would have returned as a 500. Found by the explainer experiment's day-by-day replay.
- **R4 ranker:** no change. Queue ranking with all scenarios loaded: Hit@1 0.95, Hit@3 1.00, against
  0.30 / 0.61 for a random order (`docs/VALIDATION.md`, method from `experiments/impact_ranker`).
- **R3 reports-1.2:**
  - **Intent:** `intent-tfidf-1.0` = TF-IDF char_wb(3,5) on text with place names and numbers
    removed, plus a logistic regression (C 100, balanced classes). This was the best no-download model
    in the teammate's benchmark (`experiments/reports_nlp/results/ROUGH_SCORES.md`). It is trained by
    `scripts/train_intent.py` (sklearn, run in the backend image) on the labelled reports, leaving
    out the holdout clusters, and saved as plain JSON in `backend/app/intel/models/`. The service runs
    it in plain Python, so it gives the same answers as sklearn (difference < 0.001).
    Classes: no_water, low_pressure, visible_leak, dirty_water, other.
  - **Guards:**
    - a probability under 0.5 counts as `unclear`, at half weight, and the report goes to review
    - the model cannot zero a report that contains water-supply words (low / pressure / no water /
      leak); such a report keeps the keyword symptom, marked unsure
  - **`other`** (waterlogging, billing, gas, garbage...) gets zero weight. It is listed per DMA in
    `other_reports` and never forms a message or cluster on its own.
  - **Model down:** if the file is missing or unloaded, the old keyword rules run, and every report
    says `intent.method: "rules"`.
  - **Location:** when the text names exactly one place, it wins over a `dma_id_hint` that
    disagrees. A broad place backed by the landmark field also wins over the hint. Either way the
    report goes to review. Wrong DMAs on the labelled reports drop from 5 to 0.
  - **Review flag** (`review_reasons` on each report):
    - no DMA, or several candidate DMAs
    - the hint disagrees with the text
    - the DMA was guessed from the nearest centroid
    - the place is broad or partial
    - the intent is unsure

    Recall against the label is 1.00 (was 0.41), precision 0.71.
  - **Upgrade path, not used:** adding e5-small embeddings to the same regression scored macro-F1
    0.87 against 0.85 in the benchmark, but needs torch (about 1 GB) and a model download. Copy
    grouping stays on char TF-IDF, which the benchmark found as good as embeddings.
- **Fusion-1.1:** rule F7 (contract C09) caps confidence at 0.40 and sets `verify_first` for a
  suspected-leak WO without metric or pressure support.
- **Fusion-1.2** (`docs/EXPERIMENT_EXPLAINER.md` section 8, `experiments/fusion_policy/`):
  - `confidence = min(data_quality, evidence_certainty)`. `data_quality` is the old confidence
    (history, stale, estimated, conflicts, missing roles, F7). `evidence_certainty = max(p, 1 − p)`
    with `p_leak` = calibrated P(leak | likelihood), an isotonic fit on seeds 1001–1030
    (`calibration_version`). The old number did not separate right from wrong field calls
    (ROC-AUC 0.47 on unseen seeds). All three numbers are on the fusion output.
  - Acoustic crew from likelihood **0.30** when R1 says leak (was 0.50).
  - **F8:** billing batch (F2) but night flow up by R1's own test (z ≥ 3 and ≥ +5%): next step
    `pressure_survey` (alternatives `data_billing_review`, `monitor`), `physical_leak` is added to
    `active_patterns`, and a "Signals disagree" line says billing cannot move night flow.
  - F1 now says the meters "do not show it yet": on unseen seeds most F1 days were early real leaks.
  - **F9 + advisory model check** (`explainer-lgbm-1.0`, `app/intel/explainer_model.py`, trained by
    `scripts/train_explainer.py`): one LightGBM per cause on the stored role outputs (no work-order
    features, contract C09), with per-item TreeSHAP evidence. It never changes causes, step or rank.
    A clear disagreement with the rules (p ≥ 0.90 / ≤ 0.10, for leak, billing or complaints) adds a
    conflict and forces review. Needs `lightgbm` (+ `libgomp1` in the image); without it, "rules only".
    Details: `docs/FUSION_POLICY.md` §5a.
- Validation: `docs/VALIDATION.md` (`python scripts/validate.py --write`).
