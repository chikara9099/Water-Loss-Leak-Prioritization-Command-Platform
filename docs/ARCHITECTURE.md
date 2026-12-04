# Architecture

How the platform turns meter, pressure, work-order and citizen-report data into a ranked queue that a
control room can act on safely. This is the overview. Each section links to the document with the details.

Data flow: **ingest → roles → fusion → app → monitoring**. The diagrams are Mermaid: GitHub draws
them in place. For a PNG or SVG (slides), paste a block into https://mermaid.live and export it.

## 1. The operational problem

A water utility loses a large share of what it pumps (non-revenue water, NRW) to leaks, theft and
metering error. The control room has more alarms than crews, and the signals it gets are unreliable
in specific ways:

| What the control room sees | Why it can mislead | How the platform handles it |
|---|---|---|
| Night flow and inflow−consumption ("loss") rising in a DMA | Also caused by a billing batch, a heat spell (demand), or estimated or interpolated readings | R1 compares each DMA with its own weekday-aware baseline, labels billing and demand patterns separately, and skips flagged rows |
| Pressure drops and events | The SCADA feed goes stale or offline, so "quiet" can mean "not measuring" | R2 tracks feed freshness per DMA; fusion lowers confidence or drops the role (F4, F5) |
| Citizen complaints | Duplicated, viral on social media, in Bangla, English and Banglish, with vague places | R3 removes copies, groups incidents, maps landmarks to a DMA, and caps what reports alone can do |
| Old suspected-leak work orders | Age is not evidence; orders stay open after repair | Fusion F7: an order with no metric or pressure support goes verification-first, with low confidence |
| A few crews for many DMAs | Hospitals and schools need water first; SLAs run out | R4 ranks by likely loss, consequence (critical sites, population) and urgency, then suggests crews within shift limits |

The design goal: **put the most likely, most consequential problem first, say how sure we are and
why, and never act without a person.**

## 2. Components

```mermaid
flowchart LR
    subgraph SRC["Data sources"]
        DP["Data_Pack samples<br/>8 entity CSVs + geojson"]
        GEN["Extended history<br/>data/generated (90 days, labelled)"]
        SCN["Scenario replays A-E, H<br/>Data_Pack/scenarios"]
        UP["Upload API<br/>POST /api/v1/ingest/{entity}"]
    end

    subgraph API["API service (FastAPI :8000)"]
        ING["Ingest + validation<br/>JSON schema per entity, quirk fixes"]
        REJ["Rejects table + log + metric"]
        CASES["Case workflow + audit<br/>assign / ack / start / escalate / close"]
        FB["Fallback rule ranker<br/>all items review_required"]
        QAPI["Queue / DMA / context / system routes"]
    end

    DB[("PostgreSQL 16<br/>SQLite fallback")]

    subgraph INTEL["Intel service (FastAPI :8001)"]
        R1["R1 Temporal / NRW anomaly<br/>night flow, loss vs own baseline"]
        R2["R2 Hydraulic / stress<br/>pressure vs demand, WO age"]
        R3["R3 Citizen reports NLP<br/>language, dedup, landmark to DMA, intent"]
        MC["Advisory model check<br/>LightGBM per cause + TreeSHAP"]
        FUS{{"Fusion policy fusion-1.2<br/>rules F1-F9, confidence,<br/>review_required"}}
        R4["R4 Impact ranker<br/>likelihood x consequence,<br/>crew limits"]
        EXP["Explanation<br/>EN + Bangla templates,<br/>cited fields only"]
    end

    subgraph UI["Operator UI (React + MapLibre)"]
        Q["Ranked queue + factors"]
        MAP["DMA map"]
        WHY["Why panel: evidence,<br/>conflicts, alternatives"]
        CW["Case drawer: owner, status, audit"]
    end

    subgraph OBS["Monitoring"]
        PROM["Prometheus + alert rules"]
        GRAF["Grafana dashboard"]
        LOGS["JSON logs<br/>(PII masked)"]
    end

    DP --> ING
    GEN --> ING
    SCN --> ING
    UP --> ING
    ING -- "invalid rows" --> REJ
    ING -- "valid rows" --> DB
    DB --> QAPI
    QAPI -- "POST /score" --> R1 & R2 & R3
    R1 --> FUS
    R2 --> FUS
    R3 --> FUS
    MC -. "advisory only" .-> FUS
    FUS --> R4 --> EXP
    EXP -- "ranked queue" --> QAPI
    QAPI -. "intel down / timeout" .-> FB
    FB --> QAPI
    QAPI --> Q & MAP & WHY
    CW <--> CASES
    CASES --> DB

    API -- "/metrics" --> PROM
    INTEL -- "/metrics" --> PROM
    PROM --> GRAF
    API --> LOGS
    INTEL --> LOGS
```

| Service (compose) | What it does | Code |
|---|---|---|
| `db` | Postgres 16. The API falls back to SQLite when run without Docker | `backend/app/api/db.py` |
| `api` | Ingest, validation, scenarios, sim clock, queue cache, fallback ranker, cases and audit | `backend/app/api/` |
| `intel` | Roles R1–R3, fusion, ranker, explanation. Stateless: the API sends the state, intel returns the queue | `backend/app/intel/` |
| `web` | Built UI, with `/api`, `/health`, `/ready` and `/grafana` proxied | `ops/web/`, `ui/` |
| `prometheus`, `grafana` | Scrape both services every 5 s, alert rules, dashboard | `ops/prometheus/`, `ops/grafana/` |
| `k6` (profile `load`) | Load test | `ops/k6/load.js` |

`api` and `intel` are one image with two start commands. Splitting them means stopping the `intel`
container exercises the fallback path for real.

### Deployment

```mermaid
flowchart TB
    USER(["Operator browser"])
    subgraph LOCAL["Local: docker compose up --build"]
        APIc["api<br/>uvicorn app.api.main :8000"]
        INTc["intel<br/>uvicorn app.intel.main :8001"]
        DBc[("db<br/>postgres:16-alpine")]
        PRc["prometheus :9090"]
        GRc["grafana :3000"]
        K6["k6 (profile: load)<br/>ops/k6/load.js"]
        WEBl["web: Caddy :8080<br/>built UI + /api proxy"]
        UIdev["UI dev server (optional)<br/>cd ui && npm run dev"]
    end
    subgraph PROD["Live: docker-compose.prod.yml"]
        WEB["web: Caddy<br/>static UI + /api proxy"]
        NOTE["same api, intel, db,<br/>prometheus, grafana"]
    end
    USER --> WEBl --> APIc
    USER -.-> UIdev -.-> APIc
    USER -. "sylvan.daftar-e.com" .-> WEB --> NOTE
    APIc --> DBc
    APIc -- "HTTP, 3 s timeout" --> INTc
    PRc -- "scrape every 5 s" --> APIc
    PRc -- "scrape every 5 s" --> INTc
    GRc --> PRc
    K6 -. "load test" .-> APIc
```

Locally, `docker compose up --build` also starts the `web` container, which serves the built UI on
http://localhost:8080 and proxies `/api`. For UI work with hot reload, `cd ui && npm run dev`. The live
deploy (`docker-compose.prod.yml`, Caddy in front) is described in [DEPLOY.md](DEPLOY.md).

## 3. Data flow, step by step

1. **Ingest.** Every source goes through the same path: the seed on first start, a file upload
   (`POST /api/v1/ingest/{entity}`) or a scenario replay. Two source types are accepted: CSV
   (metrics, reports, work orders, crews, sites) and JSON (pressure feed status, work-order updates).
   Each row is checked against the Data_Pack JSON schema and the quirk rules in
   [DATA_PACK_AUDIT.md](DATA_PACK_AUDIT.md). Bad rows are rejected *before* anything is merged; they
   are stored in `ingest_rejects`, logged, and counted in `ingest_rows_rejected_total`. Report text
   is never logged.
2. **Simulated clock.** `SIM_NOW` starts at 2025-12-01 18:00Z. An ingest moves it forward to the
   newest timestamp in the batch (never back). Every role sees only data from before `now`, so
   replays are causal.
3. **State to intel.** On a queue request the API builds the state from Postgres and calls
   `intel /score` (3 s timeout). The result is cached by *data version* (last ingest run, last case
   change, sim clock), so scoring runs once per change, not once per request.
4. **Roles, fusion, ranking, explanation** run in intel (section 4).
5. **Queue to UI.** The API adds case status, owner and rank change, and the UI polls every 10 s.
6. **Cases.** A person opens, reviews, assigns, acknowledges, starts, escalates or closes a case.
   Each step is a server-side transition with an append-only audit row (section 5).

**One queue request, and what happens when intel fails:**

```mermaid
sequenceDiagram
    autonumber
    participant UI as Operator UI
    participant API as API :8000
    participant DB as Database
    participant IN as Intel :8001
    participant FB as Fallback ranker

    UI->>API: GET /api/v1/queue
    API->>DB: load state (metrics, reports, WOs, pressure, feed status)
    API->>IN: POST /score {state, now}
    alt intel healthy
        IN->>IN: R1, R2, R3 (+ advisory model check)
        IN->>IN: fusion F1-F9: confidence, review_required
        IN->>IN: R4 rank within crew limits, explain (EN + BN)
        IN-->>API: items, policy_version, ranker_version
        API-->>UI: queue (source = intel)
    else intel down, timeout or error
        API->>API: mark intel down for a short window
        API->>FB: score with rules only
        FB-->>API: items, all review_required = true
        API-->>UI: queue (source = fallback, fallback_reason)
    end
    Note over API: Prometheus counts api_queue_responses_total by source
```

Extended history is labelled on every row: `source` is `original`, `generated`,
`derived_yorkshire`, `llm_generated` or `osm`, and the database keeps `is_generated`. Fusion caps
confidence when a DMA's baseline is mostly generated. See [DATA_NOTE.md](DATA_NOTE.md).

## 4. Intelligence: roles and fusion

| Role | Technique (CPU only) | Output used by fusion | Details |
|---|---|---|---|
| R1 Temporal / NRW | Weekday-aware 28-day baseline; z-score (21 d) and CUSUM (56 d) vote on night flow and loss; demand and billing rules | score, pattern (leak, leak+demand, demand_surge, billing_artifact, …), history length | [EXPERIMENT_TEMPORAL.md](EXPERIMENT_TEMPORAL.md) (z-score, CUSUM, Isolation Forest, STL, ensembles compared) |
| R2 Hydraulic / stress | Pressure events with decay, open work orders weighted by type and age, feed freshness; weights tuned with Optuna | score, pressure score, feed status, open orders | [EXPERIMENT_HYDRAULIC.md](EXPERIMENT_HYDRAULIC.md) (rule, logreg, gradient boosting, LightGBM compared) |
| R3 Citizen reports | Text normalisation (3 scripts); TF-IDF char 3-gram copy grouping; 30-min incident grouping; gazetteer/landmark → DMA; intent by TF-IDF + logistic regression, with a rules fallback | damped report score, social share, review reasons | [VALIDATION.md](VALIDATION.md#citizen-reports-r3) |
| R4 Impact ranker | Multi-criteria: priority = likelihood × consequence (critical sites, loss volume, population) + SLA urgency; `rank_score = priority × (0.6 + 0.4 × confidence)`; crew suggestion within shift and skill limits | rank, factors, suggested crew | `backend/app/intel/ranker.py` |
| Advisory model check | LightGBM per cause with TreeSHAP drivers. Advisory only: it can lower confidence (F9), never raise a rank | p per cause, drivers | [EXPERIMENT_EXPLAINER.md](EXPERIMENT_EXPLAINER.md), [FUSION_POLICY.md](FUSION_POLICY.md#5a-advisory-model-check-explainer-role-f9) |
| Explanation | Bangla and English templates filled only from stored fields; each alert lists the fields it cites | text, `cited_fields` | [EXPERIMENT_EXPLAINER.md](EXPERIMENT_EXPLAINER.md) |

**Fusion** ([FUSION_POLICY.md](FUSION_POLICY.md)) is a dedicated policy layer, not a global score:

* **Likelihood**: noisy-OR over the available roles. Reports alone cannot push it above 0.40.
* **Conflict rules**: F1 reports spike while meters and pressure are flat → verify first, call back
  reporters. F2 billing artifact. F3 leak and demand together. F4 stale feed. F5 role or feed
  missing. F6 all roles agree. F7 suspected-leak work order with no evidence. F8 leak hidden
  behind a billing batch. F9 the advisory model check clearly disagrees with the rules → confidence
  lowered and capped, review required, next step unchanged.
* **Confidence** = min(data quality, evidence certainty), from a calibrated `p_leak`. Bands are
  high, medium and low.
* **`review_required`** is true on a low band, any conflict, a stale or offline feed, or a missing
  role. `auto_dispatch` is always false.
* **Next step**: the gentlest action that fits, from monitor up to an acoustic survey. Never
  excavation, valve control or billing changes.

```mermaid
flowchart LR
    R1["R1 temporal score<br/>+ pattern: leak / billing /<br/>demand / leak+demand"]
    R2["R2 hydraulic score<br/>+ pressure feed state"]
    R3["R3 report score<br/>effective weight after dedup"]
    MC["Model check p per cause"]

    R1 & R2 & R3 --> LIK["Likelihood<br/>(weighted roles)"]
    LIK --> CAL["Calibrated P(leak)<br/>isotonic fit"]
    R1 & R2 & R3 --> RULES{"Rules F1-F8<br/>conflicts, stale, missing,<br/>billing, two causes"}
    MC --> F9{"F9: model and rules<br/>clearly disagree?"}
    RULES --> DQ["Data quality<br/>caps and factors"]
    F9 --> DQ
    CAL --> CERT["Evidence certainty"]
    DQ --> CONF["confidence = min(data quality, certainty)<br/>band: high / medium / low"]
    CERT --> CONF
    CONF --> REV{"low band, conflict,<br/>stale, offline or<br/>missing role?"}
    REV -- yes --> VF["review_required = true<br/>mode = verify_first"]
    REV -- no --> AR["mode = assign_after_review"]
    LIK --> STEP["Next step on action ladder<br/>monitor, billing review, call back,<br/>pressure survey, acoustic verify"]
    VF & AR & STEP --> RANK["R4: rank = likelihood x consequence<br/>(critical sites, SLA, NRW volume)<br/>suggested crew within limits"]
    RANK --> OUT["Queue item:<br/>rank, factors, evidence, conflicts,<br/>alternatives, humans_decide,<br/>auto_dispatch = false"]
```

Every role affects the rank: removing any one of them changes the result (ablation in
[VALIDATION.md](VALIDATION.md)).

## 5. Case workflow

```mermaid
stateDiagram-v2
    [*] --> new: case opened from a queue item
    new --> acknowledged: acknowledge
    new --> assigned: assign (review tick first if review_required)
    acknowledged --> assigned: assign
    escalated --> assigned: assign
    assigned --> acknowledged: acknowledge (crew lead accepts) / unassign
    acknowledged --> in_progress: start (409 without an owner)
    assigned --> in_progress: start
    new --> escalated: escalate
    acknowledged --> escalated: escalate
    assigned --> escalated: escalate
    in_progress --> escalated: escalate
    new --> closed: close + resolution code
    acknowledged --> closed: close
    assigned --> closed: close
    in_progress --> closed: close
    escalated --> closed: close
    closed --> [*]
```

Closing needs a resolution code: `leak_repaired`, `no_leak_found`, `billing_corrected`,
`duplicate`, `false_alarm`, `monitoring_only` or `other`. Closing a case also closes its work order
(merged by `wo_id`, owner kept). A `note` action adds to the audit without changing the status.

Every transition writes an audit row (actor, from, to, time, note). Export it with
`GET /api/v1/audit.csv`. Scenario E closes WO-8831 through the same path with `actor: replay`.

* The system **suggests**; a person decides. Assigning a case that needs review is refused
  (HTTP 409) until someone ticks the review box. The UI disables the button too.
* A crew that is not available cannot be assigned. Role views in the UI ("Acting as"
  coordinator, crew lead or analyst) show only the actions that role can take.
* Every transition and note goes to `case_audit` (append-only) and the JSON log, and increments
  `case_transitions_total`.

## 6. Resilience and safe behaviour

| Failure | What happens |
|---|---|
| Pressure feed stale for a DMA | That DMA only: pressure frozen at its last live time, confidence capped at 0.60, review required (F4). Other DMAs are not affected |
| Feed offline or a role switched off | Fusion works on the remaining roles, says so, confidence × 0.7, review required (F5) |
| Intel down or slow | The API keeps serving the last intel queue while the data has not changed. When the data changes, the **fallback ranker** answers: night-flow rise × population, every item `review_required`, `source: "fallback"`. Intel is marked down for 10 s, and only one request at a time retries it, so requests don't each wait for the timeout. The UI shows "down · fallback" |
| Intent model missing | R3 uses keyword rules; the dashboard shows RULES |
| Database down | `/ready` returns 503 ("database not reachable"); `/health` stays up for liveness |
| API unreachable from the UI | The UI switches to bundled snapshot data and says so ("Snapshot" pill) |

Wording is limited to "suspected", "unusual", "needs verification" and "suggested"
(`ui/src/labels.ts`). The UI never says a leak is confirmed.

## 7. Observability and load

* `/health` (liveness) and `/ready` (database and seed) on the API; `/health` on intel.
* Prometheus metrics on both services: latency per route (`api_request_duration_seconds`),
  errors, queue source (`api_queue_responses_total{source}`), `queue_fallback_active`, fusion
  rules fired, roles up, ingest accepted and rejected, `case_transitions_total`.
  [OBSERVABILITY.md](OBSERVABILITY.md) lists every metric.
* Grafana dashboard "NRW Command Platform", and alert rules for intel down, fallback in use, a role
  disabled, 5xx above 1 % and queue p95 above 1 s.
* Structured JSON logs with free text masked.
* Load tests with k6 against the compose stack, including a run with intel stopped. Method and
  measured results: [LOAD_TEST_REPORT.md](LOAD_TEST_REPORT.md).

## 8. Key assumptions

* **Everything is synthetic.** The Data_Pack has 4 days per DMA; we extended it to 90 days with a
  seeded generator calibrated on public data (Yorkshire Water, Istanbul). Generated rows are
  labelled, and labels in `data/labels/` are read only by the evaluation scripts.
* **The DMA is the unit of decision.** All scoring, ranking and cases are per DMA; we do not
  locate a leak within a DMA.
* **Night flow is the main leak signal.** Inflow−consumption is used when both exist; otherwise
  the DMA is judged on night flow only, with lower confidence.
* **Daily metrics, scored at the operator's time.** The queue is built as at `SIM_NOW`, with only
  data known by then.
* **Crews and critical sites** come from the extended roster and an OSM-derived site list, with
  approximate sites weighted lower.
* **Language.** Reports may be Bangla, English or Banglish; places are matched against the
  gazetteer and a small alias list.

## 9. Limitations

* **Synthetic evaluation.** All accuracy numbers come from one generator. Real networks will be
  harder; [VALIDATION.md](VALIDATION.md#known-limits) shows where.
* **Few events.** 10 leaks in the scored period (2 in the holdout), so one leak moves recall by 0.1.
  The model-selection experiments (308 test leaks over 30 seeds) are the stronger evidence.
* **Small leaks** (under 3 % of inflow) are close to daily noise and are found less reliably.
* **Report texts are template- and LLM-generated.** Cross-style tests drop intent macro-F1 to about
  0.60, so real complaints will score lower.
* **Hydraulic runs the tuned rule, not LightGBM.** LightGBM scored higher in the experiment, but the
  rule is transparent and its signal in the generator is optimistic. The ablation shows the queue
  leans mainly on R1.
* **Ranker weights are set by hand**, then checked on queue metrics (Hit@1 0.95), not learned.
* **Scale.** One uvicorn worker per service. On a laptop, 20 operators get a 15 ms queue p95 and
  50 get about 0.6 s, with no errors. More workers need a multiprocess metrics collector first.

## 10. Where to read more

| Topic | Document |
|---|---|
| Setup and demo | [README.md](../README.md) |
| API endpoints | [BACKEND_API.md](BACKEND_API.md), [INTEL_API.md](INTEL_API.md), [UI_WIRING.md](UI_WIRING.md) |
| Fusion policy | [FUSION_POLICY.md](FUSION_POLICY.md) |
| Accuracy, scenario checks, limits | [VALIDATION.md](VALIDATION.md) |
| Model selection | [EXPERIMENT_TEMPORAL.md](EXPERIMENT_TEMPORAL.md), [EXPERIMENT_HYDRAULIC.md](EXPERIMENT_HYDRAULIC.md), [EXPERIMENT_EXPLAINER.md](EXPERIMENT_EXPLAINER.md) |
| Data generation, assumptions, licences | [DATA_NOTE.md](DATA_NOTE.md), [DATA_SOURCES.md](DATA_SOURCES.md), [schema_extensions.md](schema_extensions.md) |
| Data_Pack issues and quirk rules | [DATA_PACK_AUDIT.md](DATA_PACK_AUDIT.md) |
| Metrics, dashboard, load test | [OBSERVABILITY.md](OBSERVABILITY.md), [LOAD_TEST_REPORT.md](LOAD_TEST_REPORT.md) |
| Server deploy | [DEPLOY.md](DEPLOY.md) |
| Original plan | [ROADMAP.md](ROADMAP.md), [PHASE_PLAN.md](PHASE_PLAN.md) |

### Components and where they live

| Component | Code | Doc |
|---|---|---|
| Ingest + validation, rejects | `backend/app/api/ingest.py`, `backend/app/common/schema.py` | `docs/BACKEND_API.md`, `docs/schema_extensions.md` |
| Scenario replay (API + CLI) | `backend/app/api/replay.py`, `backend/app/api/scenarios.py` | `docs/BACKEND_API.md` |
| R1 Temporal / NRW | `backend/app/intel/temporal.py`, `detectors.py` | `docs/EXPERIMENT_TEMPORAL.md` |
| R2 Hydraulic / stress | `backend/app/intel/hydraulic.py` | `docs/EXPERIMENT_HYDRAULIC.md` |
| R3 Citizen reports NLP | `backend/app/intel/reports_nlp.py`, `intent_model.py` | `docs/VALIDATION.md` |
| Fusion policy | `backend/app/intel/fusion.py` | `docs/FUSION_POLICY.md` |
| R4 Impact ranker | `backend/app/intel/ranker.py` | `docs/VALIDATION.md` |
| Explanation + model check | `backend/app/intel/explain.py`, `explainer_model.py` | `docs/EXPERIMENT_EXPLAINER.md` |
| Fallback ranker | `backend/app/common/fallback.py`, `backend/app/api/intel_link.py` | `docs/OBSERVABILITY.md` |
| Cases + audit | `backend/app/api/cases.py` | `docs/BACKEND_API.md` |
| Operator UI | `ui/src/` | `ui/README.md`, `docs/UI_WIRING.md` |
| Metrics, alerts, dashboards, load test | `backend/app/common/metrics.py`, `ops/` | `docs/OBSERVABILITY.md` |
| Human review boundaries | (across the above) | `docs/RESPONSIBLE_DESIGN.md` |
| CI | `.github/workflows/test.yml` | |
