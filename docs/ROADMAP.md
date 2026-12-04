# NeuraHack 2026 Final: Water Loss & Leak Prioritization Command Platform

Roadmap v2 for a 7-hour build, CPU only.

## 0. What changed from v1

v1 was checked against the data with two small prototypes (kept in `prototype/`). The checks found real problems, all fixed below:

| # | Problem in v1 | Fix in v2 |
|---|---|---|
| 1 | The additive ranking formula **failed scenario B**: DHN-003 (10 reports) stayed *behind* JTR-002, which has no signal at all, only a hospital | New formula: likelihood × consequence (section 5). Prototype gives the right order in all scenarios |
| 2 | The confidence formula gave "low" for GUL in scenario C, but the plan promised "medium" | Confidence is now per role and weighted by evidence. Prototype: GUL medium, MDP-007 low |
| 3 | Char n-gram TF-IDF was supposed to link Bangla and English duplicates. Measured similarity is **0.05**, so it can't | Two-level dedup: text duplicates inside one script, then incident grouping by DMA + symptom + time |
| 4 | Holdout fill rule raised inflow only for the leak row. That uses the answer to build the input | Same blind rule for both rows: night flow only, inflow left empty |
| 5 | "7 of 10 social" in scenario B | It is 8 of 10 |
| 6 | Fuzzy landmark matching could turn "Mirpur 12" into "Mirpur 10" | Exact token match, numbers must match exactly |
| 7 | Sim clock, intraday rows and feed staleness rules were vague | Written down in section 4 |
| 8 | Data extension was generator only | Section 6 now has four online sources, each one tested |

---

## 1. The task in short

Build a decision-support platform for a water utility control room. It has to:

- read imperfect signals (DMA metrics, pressure, work orders, citizen reports)
- run **at least 3 named intelligence roles** that all change the rank
- pass them through a **fusion policy** that handles conflicts and gives `confidence` / `review_required`
- show a **ranked queue with visible factors**, evidence and explanations
- support a **human-owned case**: assign → act → resolve/escalate, with an audit trail
- **degrade safely** (stale feed, model down, bad rows) and never show high confidence on stale data
- be **deployed with one command**, observable, and load tested
- replay **scenarios B and C** live (the judge picks one) and handle A, D and E too

Must not: claim theft, change billing, control valves, or dispatch on its own.

Rubric: Intelligence + fusion **25**, App + case workflow **20**, Ingest + scenarios **15**, Resilience **15**, Deploy/observe/load **15**, Docs **10**.

---

## 2. Data pack analysis

### 2.1 Inventory

| File | Rows | Notes |
|---|---|---|
| `dma_master.csv` | 8 DMAs | GUL-014, DHN-003, MDP-007, UTT-011, JTR-002, BRD-005, MOT-012, MDP-019 |
| `dma_metrics.csv` | 16 | 4 days (11-28 → 12-01) for GUL/DHN/MDP-007, **1 day** for the other 5 |
| `citizen_reports.csv` | 5 | Bangla, English, Banglish; RPT-1003 has no lat/lon |
| `work_orders.csv` | 4 | `assignee_role` is the literal string `null` twice |
| `pressure_events.csv` | 3 | PE-4401 (GUL) is **still open** (no `ts_end`), 142 kPa, since 14:00Z |
| `critical_sites.csv` | 5 | 2 in GUL (clinic + school), 1 in DHN, MDP-007 and JTR-002 |
| `crews.csv` | 5 | On the evening of 12-01 **only CREW-N1 (acoustic, max 2 jobs)** is available |
| `landmark_gazetteer.csv` | 8 | One landmark per DMA, pipe-separated aliases |
| `dma_boundaries.geojson` | 2 polygons | Only GUL-014 and MDP-007 |
| `invalid_ingest.csv` | 6 bad rows | Must be rejected and logged |
| `holdout_injection.csv` | 2 | BRD-005 leak onset; UTT-011 negative control. **Night flow only** |

### 2.2 What the metrics say (computed)

Apparent loss = inflow − metered consumption.

| DMA | Day | Cons | Inflow | Loss | Loss % | Night flow | Story |
|---|---|---|---|---|---|---|---|
| GUL-014 | 11-28 | 700 | 735 | 35 | 4.8 | 18.2 | normal |
| | 11-29 | 705 | 747 | 42 | 5.6 | 19.1 | creeping up |
| | 11-30 | 704 | 759 | 55 | 7.2 | 19.8 | creeping up |
| | 12-01 | 706 | 778 | **72** | 9.3 | **21.5** | **slow leak (+18% NF, loss 2x)** |
| | 12-02 (E) | 707 | 745 | 38 | 5.1 | 18.9 | back to normal after repair |
| DHN-003 | 11-28/29 | 380 | 390 | 10 | 2.5 | 12.4 | flat |
| | 11-30 | **520.8** | 391.5 | **−129** | −33 | 12.5 | **billing artifact** (cons up only) |
| | 12-01 (+B 18:00) | 382 | 392 | 9.5 | 2.4 | 12.4 | flat, even during the report flood |
| MDP-007 | 11-28 | 510 | 520 | 10 | 1.9 | 15.0 | normal |
| | 11-29 | 548 | 558 | 10 | 1.8 | 15.2 | **heat surge** (both up, loss same, NF flat) |
| | 11-30 | 552 | **708** | **155** | 22 | **22.8** | **big leak onset** (inflow +150, NF +50%) |
| | 12-01 | 555 | 715 | 160 | 22.4 | 23.4 | leak ongoing |
| | 12-02 (D) | 562 | 725 | 163 | 22.5 | 24.1 | leak ongoing |
| | 12-03 (D) | 598 | 765 | 167 | 21.8 | 24.3 | **leak + heat at once** |
| JTR-002 | 12-01 | 445 | 460 | 15 | 3.3 | 14.1 | only one day of history |
| | 12-02 (A) | **612** | 462 | **−150** | −32 | 14.1 | **billing artifact** |
| UTT-011, BRD-005, MOT-012, MDP-019 | 12-01 | | | 7 to 22 | 1.7 to 5.5 | | only one day each |

Three signatures. Rules on these come first, ML second:

| Signature | Consumption | Inflow | Apparent loss | Night flow |
|---|---|---|---|---|
| Physical leak | flat | **up** | **widens** | **up** |
| Billing artifact | **up** | flat | **negative** | flat |
| Demand surge (heat) | up | up | about the same | flat |

Two things to know about these numbers:

- **MDP-007's consumption never goes back down** after the 11-29 surge (510 → 548 → 552 → 555 → 562 → 598). So "leak or surge" is the wrong question for this DMA. The right output is a split: *how much of the extra inflow is demand, how much is loss*.
- **The pack's noise is tiny** (DHN night flow: 12.4, 12.3, 12.5, 12.4). A z-score alone will flag a 3% wiggle. Every detector needs a minimum effect size as well.

### 2.3 Citizen reports

Base file:
- RPT-1001/1002/1003 = GUL Beribadh low pressure / no water, 16:05 to 16:14Z on 12-01. 1003 has `duplicate_of=RPT-1001` and no lat/lon. It is labelled `mixed` but is pure Bangla.
- RPT-1010 "Mirpur 10 e shower e pani kom" and RPT-1020 "Dhanmondi road e matro trickle" are **Banglish labelled `en`**.

Scenario B burst (DHN-003, 10 reports in 18 minutes, 17:00 to 17:18Z):
- **8 of 10 are `social`**. One is `app`, one is `call_center`.
- Only 4 have `duplicate_of`. B-0001, 0002, 0008 and 0010 are the same Bangla text.
- B-0003 "Dhanmondi 27 no water" is marked as a duplicate of the Bangla B-0001. Text similarity between them is 0.05, so this link can only come from `duplicate_of` or from meaning.
- B-0005, 0007 and 0009 have **no `dma_id_hint`**. All three resolve through the gazetteer (tested).
- B-0004 "চাপ একদম কম" has no place in the text. Only the `landmark` field says Dhanmondi 27.
- B-0006 mentions জলাবদ্ধতা (waterlogging), so the symptom is ambiguous. B-0009 "help dhanmondi water" is vague.
- DHN metrics stay flat during the burst and there is **no open pressure event** for DHN.

Prototype result: **10 raw → 6 distinct messages → effective weight 3.7**.

### 2.4 Operations context (the "busy evening" is 2025-12-01 around 18:00Z, midnight local)

- **WO-8831** (GUL, suspected leak, high, opened 11-18 = **13 days open**, SLA 36h, `crew_lead_night`). Matches the example in the statement.
- WO-9012 (MDP-007, pressure survey, assigned). WO-9100 (DHN, meter audit, unassigned). WO-9155 (JTR, suspected leak, unassigned, 48h SLA).
- Only **CREW-N1** (acoustic, base GUL, 2 jobs) can act tonight.
- Scenario C: GUL sensor **stale since 14:32Z**. MDP-007 **offline since 10:05Z**. DHN live. Global status `degraded`.

### 2.5 Invalid rows (6)

| # | Row | Reject reason |
|---|---|---|
| 1 | GUL-014, consumption −50 | negative value |
| 2 | GUL-014, `not-a-timestamp` | bad timestamp |
| 3 | DMA-XXX-999 | DMA not in master |
| 4 | DHN-003, flag `unknown_flag` | flag not in enum |
| 5 | MDP-007, consumption `abc` | not a number |
| 6 | empty `dma_id` | required field missing |

### 2.6 Holdout

- BRD-005 12-02: night flow 8.5 → **14.2 (+67%)**. UTT-011 12-02: 11.2 → 11.1.
- The file has only night flow. `metered_consumption_kl` is required by the schema, `inflow_kl` is not.
- **Fill rule, the same for both rows:** consumption = last known value with flag `estimated`, inflow left empty. The temporal role then runs in "night flow only" mode with lower confidence.
- Prototype result: BRD-005 flagged, UTT-011 not flagged.

### 2.7 Quirk → how we handle it

| Quirk | Handling |
|---|---|
| `data_quality_flags` string vs array | split on `\|`, check each token against the enum |
| literal `null` string | turn `"null"` and `""` into real null at ingest |
| `ground_truth_tag` | moved to a separate `validation_labels` table at ingest. **Ranking code never reads it** |
| partial `duplicate_of` | level 1: explicit link or near-identical text. Level 2: same DMA + same symptom + within 30 minutes = one incident |
| wrong language labels | detect from script share (Bangla Unicode) + a small Banglish word list. Tested: 1010 and 1020 come out as Banglish, 1003 as Bangla |
| missing lat/lon / hint | hint → text alias → `landmark` field → lat/lon nearest centroid → else `needs_review` |
| alias matching | NFC normalise, lowercase, Bangla digits → ASCII, allow Bangla suffixes (ে, এ, তে). **Whole tokens only, numbers exact.** "Mirpur" alone matches nothing → review. "Dhanmondi 32" matches the plain "Dhanmondi" alias → mark as approximate |
| Scenario C overlay has flags only | keep last values **and their original `ts`**. Store the flags with `flags_applied_at` |
| Scenario B overlay at 18:00Z | it is an intraday check of the same day, not a new day. Store with `obs_type=intraday_check`, never as a second daily point |
| `inflow_kl` can be missing | night-flow-only mode, lower confidence |
| billing batch → negative loss | label as artifact. Never call it a leak or a "gain" |
| same key arrives twice | metrics key = (dma, ts, obs_type), reports key = report_id. Keep the first, log the second. Makes replays safe to re-run |

### 2.8 Gaps we have to fill

1. **History is too short** → section 6.
2. **Map** has 2 polygons → draw the other 6 as approximate cells around the centroids, labelled.
3. **Time** → simulation clock (section 4).

---

## 3. Expected result per scenario (acceptance tests)

Numbers in the last column are from `prototype/proto_rank.py`. The real build must reproduce the **order and the confidence bands**, not the exact decimals.

| ID | What the platform must show | Prototype |
|---|---|---|
| Baseline | #1 MDP-007 (150 kL/day loss, biggest volume), #2 GUL-014 (slow leak, most corroboration: 3 reports, open pressure event, 13-day WO, clinic + school). Everything else far below. CREW-N1's 2 slots suggested for these two, waiting for a human | MDP 0.83, GUL 0.76, next is 0.03 |
| **A** | JTR-002: "billing artifact, suspected data issue". Leak evidence not raised. Next step = meter/billing data review. JTR does not move up. `review_required` | JTR stays #3 at 0.03, confidence medium |
| **B** | DHN-003 moves up to #3 but stays far below GUL and MDP. "10 reports → 6 distinct, 80% social". Rule F1 fires: reports high, metrics flat, no pressure event → **verify first**. Confidence medium at most, `review_required`. Next step is a call-back / pressure check, not an acoustic crew | DHN #3 at 0.18, confidence 0.55. **Live build:** DHN #3 at 0.23 (baseline 0.03), confidence 0.53 medium, F1, verify_first, call_back_reporters, 80% social shown |
| **C** | Banner "Ingest degraded". GUL: "stale since 14:32Z (3h28m)", hydraulic factor frozen at 14:32, confidence medium. MDP-007: "offline since 10:05Z", hydraulic role missing, confidence **low**, `review_required`. Both keep their place, with lower scores. Readings shown with their original timestamps. DHN unchanged | MDP 0.62 (conf 0.44 low), GUL 0.61 (conf 0.49 medium) |
| **B + C** | Both effects at once, on the same baseline | same numbers as above, combined |
| **D** | MDP-007 split: suspected loss about +150 kL/day since 11-30, steady. On 12-03 demand jumps while loss and night flow stay flat → "the new rise is demand, the leak is unchanged" | loss part +153 → +157, demand part +53 → +89 |
| **E** | WO-8831 merged, owner `crew_lead_night` kept, audit rows for status, `closed_at`, `resolution_code`, notes. GUL pattern cleared and score drops by more than half. Case closed, "monitor 48h" | GUL 0.76 → 0.31 |
| Holdout | BRD-005 flagged, UTT-011 not | z = 45 vs −0.3 |
| Ablation | Each role, when switched off, changes the order somewhere | no temporal: GUL and MDP swap. No reports in B: DHN falls to #4. No hydraulic: #4 changes. **Live build:** no reports in B drops DHN from 0.23 to 0.03 but it stays #3, just above JTR-002 (0.029) |

Write these as pytest tests first.

---

## 4. Architecture

```
 Data_Pack files / upload API / replay CLI
            │
            ▼
 ┌──────────────────────┐   rejected rows → ingest_rejects table + log + metric
 │ INGEST + VALIDATION  │   (jsonschema per entity, quirk fixes)
 └─────────┬────────────┘
           ▼
     PostgreSQL  (metrics, reports, WOs, pressure, feed_status, cases, audit, validation_labels)
           │
           ▼
 ┌──────────────── INTEL SERVICE (own container) ─────────────────────┐
 │ R1 Temporal/NRW   R2 Hydraulic/stress   R3 Citizen reports NLP     │
 │        └──────────────┬───────────────────────┘                    │
 │              FUSION POLICY (likelihood, conflicts, confidence)     │
 │                       ▼                                            │
 │        R4 Impact ranker + crew-limit assignment                    │
 │                       ▼                                            │
 │        Explanation (EN + Bangla templates, cite fields)            │
 └───────────────────────┬────────────────────────────────────────────┘
                         ▼
 API (FastAPI)  — queue, DMA detail, cases, scenarios, health, /metrics
   │  if intel is down → fallback rule ranker + review_required on everything
   ▼
 Operator UI (React + Leaflet)      Prometheus → Grafana      JSON logs
```

### Stack

| Part | Choice | Note |
|---|---|---|
| API + intel | Python 3.12, FastAPI, pandas, scikit-learn. **One Docker image, two services** (different start command) | one build instead of two. Stopping the `intel` container demos the fallback |
| DB | PostgreSQL 16 (alpine) | stopping it demos the read-only snapshot |
| UI | React + Vite + Leaflet + Recharts, built to static files and served by nginx | Leaflet needs internet for map tiles. Polygons must still draw on a plain background when offline |
| Observability | prometheus_client, Prometheus, Grafana (dashboard from a JSON file), JSON logs | in a compose profile `monitoring`, so the core can run alone on a small laptop |
| Load test | k6 (`grafana/k6` image) | no install |
| Deploy | `docker compose --profile monitoring up --build` | one command |

Develop and test **inside the containers** (`docker compose run --rm api pytest`). The laptop's own Python is 3.14 and has no scikit-learn.

### Repo layout

```
nrw-command/
  docker-compose.yml   .env.example   Makefile   README.md
  backend/    app/api/ (routes, ingest, cases, fallback, clock)   app/intel/ (temporal, hydraulic, reports_nlp, fusion, ranker, explain)   tests/
  ui/         src/ (Queue, DmaDetail, MapView, Cases, System)
  data/       generator.py   external/ (weather, complaints, SOURCES.md)   generated/
  ops/        prometheus.yml  grafana/  k6/queue.js
  docs/       architecture.png  DATA_NOTE.md  RESPONSIBLE_DESIGN.md  VALIDATION.md  LOADTEST.md  DEMO_SCRIPT.md
```

### Time rules

- `SIM_NOW` starts at `2025-12-01T18:00:00Z`. The header of the UI shows it.
- Every ingest moves the clock forward to the latest timestamp in the batch (never backwards). A, D and E move it to 12-02 / 12-03.
- **Feed staleness comes from the feed status messages** (`feed_status`, `last_live_at`), not from comparing the clock with the last reading. Otherwise every sensor turns stale the moment a replay moves the clock.
- Report weight fades with age (half-life 12h), so old reports drop out on their own.

### API contract (agree on this first so the UI can start on mock JSON)

```
GET  /api/v1/queue                 → ranked items (below)
GET  /api/v1/dma/{id}              → series + baseline band + role outputs + reports + evidence
GET  /api/v1/cases, POST /api/v1/cases/{id}/transition {to, actor, note}
GET  /api/v1/cases/{id}/audit, GET /api/v1/audit/export.csv
POST /api/v1/ingest/{entity}       (CSV or JSON upload)
POST /api/v1/scenarios/{a|b|c|d|e|c_recover}/apply,  POST /api/v1/reset
GET  /api/v1/system                → feed status, role status, sim clock, versions
GET  /health  /ready  /metrics
```

Queue item:
```json
{
  "rank": 2, "dma_id": "DMA-GUL-014", "rank_score": 0.61, "priority": 0.77,
  "confidence": 0.49, "confidence_band": "medium", "review_required": true,
  "likelihood": 0.92, "consequence": 0.60, "urgency": 0.70,
  "factors": {"temporal": 1.00, "hydraulic": 0.74, "reports": 0.44, "critical_sites": 0.90, "loss_volume": 0.25, "population": 0.69},
  "role_confidence": {"temporal": 0.48, "hydraulic": 0.40, "reports": 0.67},
  "patterns": ["night_flow_uplift", "loss_widening", "report_cluster"],
  "hypotheses": [{"cause": "physical_loss", "score": 0.92}, {"cause": "demand", "score": 0.05}, {"cause": "data_artifact", "score": 0.02}],
  "nrw_band_kl_day": [30, 44],
  "evidence": ["night_flow_kl_h 21.5 vs baseline 18.2 (+18%)", "3 reports → 2 distinct", "WO-8831 open 13d"],
  "conflicts": [], "caveats": ["Pressure feed stale since 14:32Z, hydraulic factor frozen"],
  "next_step": "acoustic_survey_verify", "alternatives": ["monitor", "pressure_survey"],
  "suggested_crew": "CREW-N1", "roles_used": ["temporal", "hydraulic", "reports", "impact"], "roles_missing": [],
  "as_of": "2025-12-01T14:32:00Z", "policy_version": "fusion-1.0", "model_version": "temporal-1.0"
}
```

---

## 5. Intelligence design (25 points)

Each role is its own file, with its own output object, its own `role_up{role=...}` metric and its own tab on the DMA page.

### R1: Temporal / NRW anomaly

- Per-DMA **robust baseline**: median + MAD over the previous 28 days, for night flow, consumption, inflow and apparent loss.
- A change counts only if it passes **both** gates: z ≥ 3 **and** a minimum size (night flow ≥ +5%, loss ≥ +2% of baseline inflow, consumption ≥ +5%). The score grows with size, so GUL shows as "emerging" on 11-29/11-30 and full on 12-01.
- **CUSUM** on night flow for slow creep (GUL).
- **Split of the inflow change**: `Δinflow = Δconsumption (demand part) + Δloss (loss part)`, against the baseline and against yesterday. This is what makes scenario D explainable.
- **Signature**: leak / billing artifact / demand surge / leak + demand / none. A `billing_batch` flag forces "artifact".
- **NRW band**: excess loss ± baseline spread, in kL/day.
- Inflow missing → night-flow-only mode, score capped, confidence lower.
- Optional second opinion: IsolationForest on the z-vectors.

### R2: Hydraulic / stress

- Pressure events: severity (low 0.3, medium 0.6, high 1.0). Open events count fully, ended events fade (half-life 24h).
- Work-order stress: type (suspected leak 1.0, pressure survey 0.6, meter audit 0.3) × age (full at 14 days). Closed orders count zero.
- `score = 0.6 × pressure + 0.4 × work order`.
- Feed status per sensor. `stale` → the score is frozen at its last live value with an `as_of` time. `offline` → the role reports itself unavailable for that DMA.
- Stretch: learn the 0.6 / 0.4 weights with logistic regression on generated history.

### R3: Citizen reports NLP (BN / EN / Banglish)

1. Normalise text (section 2.7).
2. Detect language again. Keep the original label next to it.
3. Location: hint → alias match → landmark field → lat/lon → `needs_review`.
4. Symptom: concept word list in three scripts (পানি / pani / water, নেই / nai / no / dry, চাপ / chap / pressure, কম / kom / low, জলাবদ্ধতা / waterlogging) → `no_water, low_pressure, ambiguous, unclear`.
5. **Relevance filter** (ML part): TF-IDF + LogisticRegression trained on the public BanglaPSG complaints (section 6) to tell water complaints from other civic complaints. Keyword fallback if the model file is missing.
6. **Dedup level 1**: explicit `duplicate_of`, or cosine ≥ 0.8 on char 3-grams (same script only).
7. **Dedup level 2**: distinct messages with the same DMA + symptom within 30 minutes form one incident.
8. **Weight**: per distinct message = channel weight (social 0.5, others 1.0) × clarity (0.5 if ambiguous/unclear) × (1 + 0.25·ln(copies)) × age fade. `score = 1 − exp(−effective_weight / 2.5)`.
- Output: raw count, distinct count, incidents, effective weight, social share, reports needing review.

### Fusion policy (`fusion.py`, version `fusion-1.0`)

**Likelihood** that something physical is wrong. Each role can raise suspicion on its own, and agreement raises it further:

```
likelihood = 1 − (1 − 0.85·temporal) × (1 − 0.50·hydraulic) × (1 − 0.40·reports)
```

Reports alone can never push likelihood above 0.40. That is the "a viral post is not the truth" rule, built into the maths.

**Rules** (each one that fires is logged and shown in the UI):

| # | Condition | Effect |
|---|---|---|
| F1 | reports high AND temporal quiet AND no pressure event | `report_driven_suspicion`, next step = **verify first**, conflict |
| F2 | billing artifact | temporal score set to 0, next step = meter/billing data review, conflict |
| F3 | leak + demand together | two-cause narrative with the split numbers |
| F4 | feed stale | hydraulic factor frozen at `last_live_at`, caveat with the age |
| F5 | feed offline / a role is down | role left out of the likelihood, listed in `roles_missing` |
| F6 | all three roles agree | "corroborated" tag |
| F7 | whole intel service down (handled in the API) | fallback rule ranker, everything `review_required`, banner |

**Confidence** (how much to trust this assessment):

```
role confidence
  temporal  : min(1, history_days/28) × 0.6 if 'stale' × 0.8 if 'estimated' × 0.7 if inflow missing
  hydraulic : live 1.0 | stale 0.4 | offline = role unavailable
  reports   : 1 − 0.5 × social_share

confidence = Σ (w·score + 0.05) × role_confidence  ÷  Σ (w·score + 0.05)
             (the roles that drive the rank also drive the confidence)
then:  a role is missing        → × 0.7
       any conflict (F1, F2)    → × 0.75 each, and never above 0.55
       any stale/offline input  → never above 0.60
       baseline mostly generated→ never above 0.85

band: ≥ 0.70 high | 0.45–0.70 medium | < 0.45 low
review_required = band is low OR any conflict OR any stale/offline OR any role missing
```

**Action ladder** (safest first): `monitor → data/billing review → call back reporters → pressure survey → acoustic survey (verify) → excavation`. The system never recommends excavation. That needs a confirmed acoustic result and a human.

### R4: Impact ranker + crew limit

```
consequence = 0.4 × critical_sites + 0.4 × loss_volume + 0.2 × population
   critical_sites : hospital 1.0, clinic 0.8, school 0.6, +0.1 per extra site
   loss_volume    : excess loss as a share of baseline inflow, full at 20%
   population     : share of the largest DMA
urgency     = 1 − SLA hours left / 120   (open work orders only)

priority    = likelihood × (0.4 + 0.6 × consequence) + 0.1 × urgency
rank_score  = priority × (0.6 + 0.4 × confidence)
```

- A hospital with no signal no longer ranks high: consequence only multiplies real suspicion.
- All weights live in one YAML file. The UI shows them and the contribution of each factor.
- **Crew assignment**: walk down the ranked list, match next step to crew type, respect `max_jobs_per_shift` and shift hours. Result tonight: "CREW-N1: MDP-007, GUL-014. No crew tonight for the rest." Suggestions only. A human confirms each one, and low-confidence items need the review tick first.

### Explanation

Templates only. Every number comes from a stored field and the UI shows which one. EN + Bangla. Bangla template:

```
{landmark_bn} এলাকায় গত {hours} ঘণ্টায় {symptom_bn} {n_distinct}টি আলাদা অভিযোগ এসেছে।
{dma_id} এলাকায় রাতের প্রবাহ স্বাভাবিকের চেয়ে {nf_pct}% বেশি।
{caveat_bn}
তাই এই মূল্যায়নের ওপর আস্থা {confidence_bn}। পরবর্তী নিরাপদ পদক্ষেপ: {next_step_bn}।
```

Wording everywhere: "suspected loss", "needs verification", "unusual pattern". Never "theft" or "illegal".

### Validation (`docs/VALIDATION.md`)

- Acceptance tests A–E, B + C, holdout (section 3).
- **Ablation table**: queue order with each role switched off.
- Injected events in generated history → precision, recall, days-to-detect, and a leak / artifact / surge confusion matrix.
- Dedup on B: found duplicates vs the `duplicate_of` links.
- Relevance filter: accuracy on a held-out part of BanglaPSG.
- Stretch: R1 on the public BattLeDIM benchmark (section 6).
- State plainly that models trained on our own generated data only prove the code works, not real-world accuracy.

---

## 6. Data extension plan

### 6.1 What is generated and what comes from online

No public dataset has these 8 invented DMAs, and the statement allows generated history. So:

- **The per-DMA history is generated.** This is the required part.
- **Online data is used around it**: to shape the generator, to train the report model on real Bangla text, and to test the detector on data we did not make ourselves.

### 6.2 Generator (`data/generator.py`, seed 42)

- 35 days before each DMA's first real row. For the 5 one-day DMAs this fills up to 11-30.
- Each DMA is anchored on its own first real row.
- Generate **consumption** and **loss** separately, then `inflow = consumption + loss`. (Independent noise on inflow and consumption would make loss jump around, which the pack never does.)
- Noise matched to the pack's quiet rows: consumption ±1.5%, loss ±5%, night flow ±1.5%. Friday/Saturday consumption −4%.
- Consumption gets a small weather term from real Dhaka temperature (+0.8% per °C above 30, an assumption, documented).
- Labelled injected events for validation: a billing batch per DMA, 1 or 2 demand surges, one past leak + repair in 2 DMAs, one stale window. Kept **outside the last 28 days** before 11-28 so they don't bend the live baseline.
- Background reports from our own BN / EN / Banglish templates, 2 to 5 a week per DMA.
- Every generated row: `is_generated=true, source='synthetic_v1', seed=42`. Original rows are never changed. The chart shades generated points.

### 6.3 Online sources (each one was tested on 2026-12-04)

| Source | What I verified | Licence | Use | Cost | Do it? |
|---|---|---|---|---|---|
| **Open-Meteo archive API** | Call works without a key. Got daily max/min temperature and rain for Dhaka, 2025-10-20 → 12-03 | CC BY 4.0, needs the credit line "Weather data by Open-Meteo.com" | Weather term in the generator. Rain/temperature context strip on the DMA chart | 20 min | **Yes** |
| **BanglaPSG** (Mendeley Data, 2026) | Downloaded (643 KB xlsx). About 5,500 rows of real Bangla civic complaints from social media, 6 categories, about 5,100 with a clean label. **798 are water complaints** with Low/Medium/High severity. No phone-like numbers found in the water rows. All Bangla script, no Banglish | CC BY 4.0 | Train the relevance filter (water vs other topics). Real noisy text for NLP tests. **Not shown in the demo UI** | 40 min | **Yes** |
| **BattLeDIM / L-Town** (Zenodo 10.5281/zenodo.4017659) | Record and file list read from the Zenodo API. `2018_SCADA_Flows.csv` 4 MB, `2018_Leakages.csv` 6 MB, same for 2019. 5-minute data with labelled leaks | CC BY 4.0 | Independent test of R1: turn the flows into daily inflow + night minimum, run our detector, compare with the leak start times. Never mixed into the DMA tables | 60 min | Stretch |
| **OpenStreetMap** | Overpass query returned 40 schools/hospitals within 800 m of the GUL centroid | ODbL, credit "© OpenStreetMap contributors" | Map background tiles. Optional extra critical sites, tagged `source=osm` | 30 min | Tiles yes, sites optional |

Three warnings from the checks:

1. **Real weather does not match the pack's "heat" days.** Dhaka on 2025-11-29 was 29.3 °C and on 12-03 was 27.7 °C, cooler than the weeks before. The pack is synthetic, so its heat surges are too. Weather is context only. It must **never** be used to confirm or reject a demand surge on pack days, and the data note has to say so.
2. **Pack geography is invented.** The real places around the "Mohammadpur Beribadh" centroid are Lalmatia schools and Ibn Sina Hospital. Don't grow the gazetteer from OSM automatically. Add aliases by hand.
3. **BanglaPSG labels are messy** (`High` and `High ` with a trailing space, some blank rows). Strip the labels and drop blanks on load. Its text is real social media, so train on it but don't display it.

Not planned: the "Battle of Water Demand Forecasting" DMA dataset. I could not confirm where to download it.

Context numbers for the data note (read the source before quoting): news reports put Dhaka WASA's NRW near 20%, and an ADB presentation gives about 5% loss inside established DMAs, which is in line with the pack's 2–6% normal loss.

### 6.4 Rules for external data

- One folder per source under `data/external/`, with the raw file, a small fetch script, and a line in `SOURCES.md`: URL, licence, date fetched, what we changed.
- Commit the small snapshots (weather JSON, complaints xlsx). The demo must run with no internet.
- External rows never go into the same table as original rows without a `source` column.
- `docs/DATA_NOTE.md` covers: generator method and parameters, each external source and its use, assumptions (weather term, holdout fill, approximate map cells, sim clock), limitations (synthetic, short real history, weather mismatch, models trained on generated data).

---

## 7. Operator UI (20 points)

| Screen | Contents |
|---|---|
| **Queue** (home) | rank, DMA, pattern chips, likelihood × consequence bars with factor breakdown, confidence badge, `review_required` tag, caveat, "as of" time, suggested crew. Banner when degraded. Sim clock in the header |
| **DMA detail** | chart of night flow + apparent loss with baseline band (generated points shaded), demand/loss split, evidence list (each line names its field), one tab per role, **"Signals disagree"** panel, **hypotheses / alternatives**, **"Humans still decide"** box, EN/Bangla alert, report incidents with raw vs distinct counts |
| **Map** | 2 real polygons + 6 approximate cells coloured by rank score, report pins, critical sites, crew base |
| **Cases** | table by status, owner, next step, SLA. Transition buttons. Audit timeline. CSV export |
| **System** | role status, feed status per sensor, ingest log with rejected rows and reasons, versions, scenario buttons + reset |

Role switcher at the top (Coordinator / Crew lead / NRW analyst). No real login needed.

---

## 8. Case workflow

```
new → assigned → acknowledged → in_progress → resolved → closed
                     └──────────────┴──→ escalated → assigned
analyst can mark: false_positive (billing_artifact | demand_surge | duplicate_reports | other)
```

- A case is made from a queue item, or from an existing work order (WO-8831 becomes a case at seed time).
- Each case: owner, sent-to (crew), next step, status, linked WO, and a frozen copy of the evidence at creation.
- **Gate**: when `review_required` is true, "Assign crew" needs a ticked "I reviewed the evidence" box and a note.
- Audit table is append-only: `case_id, ts, actor, role, from, to, note, policy_version`.
- Scenario E uses the same code path (actor = `wo_feed`).

---

## 9. Resilience (15 points)

| Failure | Trigger in the demo | Behaviour |
|---|---|---|
| Intel service down | `docker compose stop intel` | API uses `fallback.py` (loss vs baseline + report count + critical sites). Everything `review_required`. Banner "Fallback ranker, manual review" |
| One role down | `POST /api/v1/admin/roles/reports/disable` | fusion leaves it out, `roles_missing` shown, confidence lower, order changes (ablation) |
| Invalid ingest | upload `invalid_ingest.csv` | 6 rejected with reasons on the System screen + log + counter |
| Stale feed | scenario C | per-DMA degraded mode |
| **Recovery** | `c_recover` (a small file we write ourselves, documented) | sensors back to live → confidence returns, banner clears |
| DB down | `docker compose stop db` | last cached queue served read-only, banner "Read-only, data as of …" |
| Low confidence | any | no auto-dispatch, human gate |

---

## 10. Deploy, observability, load test (15 points)

**Deploy**: `cp .env.example .env && docker compose --profile monitoring up --build`. A one-shot `seed` service loads samples + generated history (safe to run twice). README: prerequisites, ports, health check (`curl localhost:8000/ready`), replay (`make scenario-b`, UI button, or CLI). Test on a fresh clone.

**Observe**:
- `/health` and `/ready` (DB + intel reachable)
- Metrics: `http_request_duration_seconds`, `ingest_rows_total{entity,status}`, `fusion_rules_fired_total{rule}`, `case_transitions_total{to}`, `role_up{role}`, `feed_staleness_seconds{dma}`, `queue_review_required`
- Grafana dashboard loaded from a JSON file
- JSON logs: `ingest_reject`, `fusion_decision`, `case_transition`. **Report text and long digit runs are masked in logs**
- `policy_version` and `model_version` in every response

**Load test** (`ops/k6/queue.js`): `GET /api/v1/queue` at 10 → 25 → 50 virtual users, 2 minutes each, plus one run at 25 with intel stopped. Report p50 / p95 / p99, requests per second, error % in `docs/LOADTEST.md`. Target p95 < 300 ms and errors < 1% at 25 users. Cache the queue per data version.

**Hygiene**: secrets only in `.env`, validation on every input. Optional: a GitHub Actions file that runs pytest and builds the images.

---

## 11. Build plan

Phases in order. Each has a check that says it is done. Times assume 4 people working in parallel (A backend, B intelligence, C UI, D ops + docs).

| Phase | Time | Work | Done when |
|---|---|---|---|
| **P0 Setup** | 0:00–0:30 | repo, compose (db, api, intel, ui), API contract + mock JSON, sim clock, acceptance test file (all failing) | `docker compose up` → `/health` answers on api and intel |
| **P1 Ingest + data** (A) | 0:30–1:45 | models from schemas, quirk fixes, reject log, seed loader, generator, external snapshots | 8 sample files loaded, 6 invalid rows rejected with reasons, every DMA has ≥ 28 days marked generated |
| **P2 Roles** (B) | 0:30–2:15 | R1, R2, R3 as plain functions with unit tests. Port from `prototype/` | signature tests pass, B gives 6 distinct, alias probes pass |
| **P3 Fusion + ranker** (B) | 2:15–3:15 | likelihood, rules F1–F6, confidence, R4, crew assignment, explanations | **section 3 tests green** |
| **P4 API + replay** (A) | 1:45–3:15 | queue / DMA / system endpoints, replay API + CLI, reset | `make scenario-b` then `scenario-c` changes `/queue` as expected, reset restores |
| **P5 UI** (C) | 0:30–4:30 | Queue and DMA detail on mock JSON first, then live. Then Cases, System, Map | demo script B and C clickable end to end |
| **P6 Cases + audit** (A) | 3:15–4:15 | transitions, review gate, audit, CSV export, scenario E merge | GUL case: assign → acknowledge → close with audit rows. E merges WO-8831 |
| **P7 Resilience + observability** (D) | 2:00–5:00 | metrics, Grafana JSON, fallback ranker, DB-down snapshot, role disable, `c_recover` | each row of section 9 works on demand |
| **P8 Load test + docs** (D, then all) | 4:30–6:15 | k6 runs, LOADTEST, architecture diagram, DATA_NOTE, RESPONSIBLE_DESIGN, VALIDATION, README | fresh clone runs with the README alone |
| **Feature freeze** | **5:30** | | |
| **P9 Rehearsal** | 6:15–7:00 | B, C, and B + C twice each. Backup video. Final commit | |

**Cut order if late** (drop from the top): BattLeDIM test → IsolationForest / learned weights → OSM sites → Grafana (plain `/metrics` + logs is the minimum) → Map → weather strip. Never cut: reject log, fusion rules, review gate, B and C replay, load-test numbers, data note.

**Before the clock, if the rules allow it**: pull the Docker images (postgres, python-slim, node, nginx, prometheus, grafana, k6), download the three external snapshots, and warm the pip/npm caches. Venue internet may be slow.

---

## 12. Rubric → where the points come from

| Rubric (weight) | Shown by |
|---|---|
| Intelligence + fusion (25) | 4 role files + role tabs, likelihood formula, fired-rule log, confidence + `review_required` on every item, ablation table |
| App + case workflow (20) | Queue with factor bars, DMA evidence, cases with owner/status/transitions/audit, CSV export |
| Ingest + scenarios (15) | 8 entity types, schema validation, 6 rejects logged, replay API/CLI/buttons, generated and external rows labelled |
| Resilience (15) | scenario C per-DMA degraded mode + recovery, intel-down fallback, human gate, safe wording |
| Deploy/observe/load (15) | one command, `/ready`, Grafana, k6 report |
| Docs (10) | README, architecture diagram, DATA_NOTE, RESPONSIBLE_DESIGN, VALIDATION, LOADTEST |

---

## 13. Demo script (about 5 minutes each)

**Opening (1 minute)**: queue at 18:00Z. MDP-007 #1 (loss about 150 kL/day), GUL-014 #2. Open GUL: night flow +18% vs 28-day baseline, loss doubled, 3 reports → 2 distinct, PE-4401 open, WO-8831 13 days, clinic + school. CREW-N1 has 2 slots, suggested for these two.

**Scenario B**
1. Click "Apply B". Report counter +10.
2. DHN-003 jumps from score 0.03 to 0.23 and from P3 to P2. It already sat at #3 in the baseline (barely above JTR-002), so point at the score, not the rank. Evidence: "10 reports -> 6 distinct messages -> 4 incidents" and "80% of reports from social media (8 of 10)".
3. "Signals disagree" panel: reports high, night flow 12.4 = baseline, no pressure event → rule F1 → **verify first**, `review_required`, confidence medium (0.53).
4. DHN is far below GUL (0.62) and MDP (0.81), and its next step is "Call back reporters", with no field crew suggested. CREW-N1 stays on GUL and MDP.
5. Switch the reports role off (System screen, or `POST /api/v1/roles/reports/disable`) → DHN's score collapses from 0.23 to 0.03. Switch it on again. (Shows the reports role is what raised DHN.)
6. Open DHN's case (CASE-0003): try to assign → refused until the review is ticked → tick review → assign to `call_centre` → the audit shows open, review, assign. If Grafana is running, show the F1 counter (`intel_fusion_rules_fired_total{rule="F1"}`).

**Scenario C**
1. Click "Apply C". Banner "Ingest degraded".
2. GUL: "stale 3h28m", hydraulic factor frozen at 14:32Z, confidence drops from high to medium, readings keep their 12-01 00:00Z timestamps.
3. MDP-007: "offline since 10:05Z", hydraulic role missing, confidence low. The assign button asks for the review tick.
4. DHN: live, unchanged.
5. Bangla alert for GUL says confidence is medium because the sensor is late.
6. System screen → "Recover feeds" (`POST /api/v1/feeds/recover`): banner clears, every sensor live, the pressure caveats go away, and confidence rises (live build: MDP 0.44 → 0.60, GUL 0.49 → 0.60). Both stay **medium**, because the readings are still flagged stale until fresh data arrives: no false certainty. Then `docker compose stop intel` (or stop the intel process) → fallback banner, every item low confidence and review required → start again. The first fallback queue takes about 4–5 s while the intel call times out.

---

## 14. Deliverables checklist

- [ ] Working end-to-end app
- [ ] README: prerequisites, one command, load Data_Pack, check health, replay scenarios
- [ ] Architecture diagram: ingest → roles → fusion → app → monitoring
- [ ] Evidence for ≥3 roles + VALIDATION.md (with ablation table)
- [ ] Operator UI: queue, map, cases, explanations
- [ ] DATA_NOTE.md (generator + external sources + limits) and RESPONSIBLE_DESIGN.md
- [ ] Observability: Grafana screenshot + log samples
- [ ] Resilience demo (intel down, scenario C + recovery, invalid ingest)
- [ ] LOADTEST.md with method, p50/p95/p99, errors
- [ ] Case: owner, status, at least one transition, audit
- [ ] ≥2 risk patterns with evidence
- [ ] Safe wording pass
- [ ] Fresh-clone deploy test passed
- [ ] Backup demo video

---

## 15. Traps to avoid

1. **Wall clock instead of sim clock.** And don't derive staleness from the clock (section 4).
2. **Reading `ground_truth_tag` anywhere in ranking**, including when filling the holdout rows.
3. **Calling a billing batch a "negative loss" or a "gain".**
4. **Counting 10 viral reports as 10.** Always show raw vs distinct.
5. **Trusting text similarity across scripts.** Bangla and English copies of one message score near zero.
6. **Fuzzy matching place names with numbers** ("Mirpur 10" vs "Mirpur 12").
7. **Scenario C overwriting values or timestamps**, or scenario B's 18:00Z row becoming a second daily point.
8. **Scenario E creating a new work order** instead of merging by `wo_id`.
9. **Replays that can't run twice.** Judges may run B and C together on one baseline.
10. **Using real weather to judge the pack's heat days.** It disagrees with the pack.
11. **Showing BanglaPSG text in the demo.** It is real social-media text. Train on it only.
12. **z-scores without a minimum size.** The baseline is so quiet that everything looks significant.
13. **Docs in the last 15 minutes.** They are 10 points plus parts of every other dimension.
