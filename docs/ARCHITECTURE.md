# Architecture

Data flow: **ingest → roles → fusion → app → monitoring**. The diagrams below are Mermaid. GitHub
renders them in place. To get a PNG or SVG for slides, paste a block into https://mermaid.live and
export it.

## 1. System overview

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

## 2. Deployment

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
        UIdev["UI: cd ui && npm run dev"]
    end
    subgraph PROD["Live: docker-compose.prod.yml"]
        WEB["web: Caddy<br/>static UI + /api proxy"]
        NOTE["same api, intel, db,<br/>prometheus, grafana"]
    end
    USER --> UIdev --> APIc
    USER -. "sylvan.daftar-e.com" .-> WEB --> NOTE
    APIc --> DBc
    APIc -- "HTTP, 3 s timeout" --> INTc
    PRc -- "scrape every 5 s" --> APIc
    PRc -- "scrape every 5 s" --> INTc
    GRc --> PRc
    K6 -. "load test" .-> APIc
```

The API and intel services share one Docker image and differ only in their start command.
Stopping the `intel` container is how we demo the fallback ranker. The live deploy is described
in `docs/DEPLOY.md`.

## 3. One queue request, and what happens when intel fails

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

## 4. Fusion and ranking inside intel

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

## 5. Case lifecycle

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

## 6. Components and where they live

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
