# Phase Plan and Tech Stack

Build plan for the 7-hour final, split across 3 team members. The full design (formulas, scenario expectations, data sources) is in [ROADMAP.md](ROADMAP.md). This file covers who does what, when, and with which tools.

---

## Team roles

| Member | Area | Owns |
|---|---|---|
| **A** | Backend + Data + DevOps | ingest, database, generator, replay, cases, Docker, monitoring, load test |
| **B** | Intelligence | 4 roles, fusion, ranking, explanations, report NLP, validation |
| **C** | Frontend + Docs | all screens, map, Bangla alert, architecture diagram, demo script |

---

## Phase 0: Setup (0:00 – 0:30), all together

- **Everyone:**
  - Agree on the queue item JSON and the endpoint list ([ROADMAP.md](ROADMAP.md) section 4).
  - Agree on the simulation clock start: `2025-12-01T18:00:00Z`.
  - Write the scenario acceptance tests ([ROADMAP.md](ROADMAP.md) section 3) as failing pytest tests.
- **A:** repo skeleton, `docker-compose.yml` (db, api, intel, ui), `.env.example`, `/health`
- **B:** start the intel code from the logic in `prototype/`
- **C:** Vite + React app, plus `mock_queue.json` built from the agreed contract

**Done when:** `docker compose up` runs and `/health` answers on api and intel.

---

## Phase 1: Foundations (0:30 – 2:00), each person works alone

| A: ingest and data | B: three signal roles | C: main screens |
|---|---|---|
| Validation from the provided schemas, with quirk fixes (`null` string, pipe flags, NFC text, Bangla digits) | **R1 Temporal:** 28-day median/MAD baseline, z-score plus minimum size, CUSUM, demand/loss split, signature labels | Header with sim clock, degraded banner, role switcher |
| `ingest_rejects` table + log. All 6 rows of `invalid_ingest.csv` rejected with reasons | **R2 Hydraulic:** pressure events (open vs fading), work-order age and type, feed status (stale = freeze, offline = unavailable) | **Queue screen:** rank, pattern chips, factor bars, confidence badge, review tag, caveat |
| Seed loader for the 8 sample files. `ground_truth_tag` goes to a separate table | **R3 Reports:** language re-detection, alias matching (numbers exact), symptom words, 2-level dedup, channel weighting | **DMA detail screen:** chart with baseline band, evidence list, one tab per role |
| `generator.py`: 35 days per DMA, labelled `is_generated`, weather term from the Open-Meteo snapshot, injected test events | Unit tests: signatures, scenario B gives 6 distinct, Mirpur probes | All on mock JSON |

**Done when:**
- A: every DMA has 28+ days of history and the 6 rejects are logged.
- B: role unit tests pass.
- C: Queue and Detail screens look right on mock data.

---

## Phase 2: Fusion + API (2:00 – 3:15)

| A | B | C |
|---|---|---|
| Endpoints: `/queue`, `/dma/{id}`, `/system`, ingest upload | **Fusion:** likelihood (noisy-OR), rules F1–F6, per-role confidence, caps, `review_required` | Switch the UI from mock data to the real API |
| Replay API + CLI for scenarios A–E, plus `reset`. Running a replay twice is safe | **R4 Ranker:** likelihood × consequence + urgency, crew assignment (CREW-N1, 2 jobs) | Demand/loss split on the chart, "Signals disagree" panel, alternatives, "Humans still decide" box |
| Prometheus metrics in api + intel | Explanation templates (EN + Bangla), each number tied to its field | Scenario replay buttons on the System screen |

**Sync at 3:15:** run `scenario-b` then `scenario-c` and check the queue against [ROADMAP.md](ROADMAP.md) section 3.

**Done when:** the section 3 acceptance tests pass.

---

## Phase 3: Cases + safety (3:15 – 4:30)

| A | B | C |
|---|---|---|
| Case workflow: transitions, append-only audit, CSV export | BanglaPSG relevance filter (TF-IDF + LogisticRegression), with a keyword fallback | **Cases screen:** status table, transition buttons, audit timeline, review-tick gate |
| WO → case at seed time. Scenario E merges by `wo_id` and keeps the owner | Validation script: ablation table, holdout result, precision/recall on injected events | **System screen:** feed status, role status, rejected rows, versions |
| Fallback ranker when intel is down. Cached read-only snapshot when the DB is down | Role disable endpoint, plus the `c_recover` scenario file | Bangla/English alert toggle on the detail screen |

**Done when:**
- The GUL case can go assign → acknowledge → close, with audit rows.
- Stopping intel shows the fallback banner.

---

## Phase 4: Integration + polish (4:30 – 5:30)

| A | B | C |
|---|---|---|
| Grafana dashboard JSON, JSON logs with text masking | Tune weights only if a section 3 test fails | **Map:** 2 real polygons + 6 approximate cells, report pins, critical sites |
| k6 runs at 10/25/50 users, plus one run with intel down. Save the results | Write `VALIDATION.md` and the fusion part of the docs | Safe-wording pass across the UI ("suspected", "needs verification") |
| | Stretch: BattLeDIM detector test | Architecture diagram |

**Everyone at 5:15:** run A, B, C, D, E and B + C end to end.

**5:30: feature freeze.** Only bug fixes after this.

---

## Phase 5: Docs (5:30 – 6:15)

- **A:** README (prerequisites, one command, health check, replay steps), `LOADTEST.md`, fresh-clone test on another laptop
- **B:** `DATA_NOTE.md` (generator, external sources and licences, assumptions, limitations), `RESPONSIBLE_DESIGN.md`
- **C:** screenshots (UI + Grafana), `DEMO_SCRIPT.md`, final UI fixes

---

## Phase 6: Rehearsal (6:15 – 7:00), all together

- Demo B twice, C twice, and B + C together once. Use the [ROADMAP.md](ROADMAP.md) section 13 script.
- Record a backup video.
- Final commit.
- **Demo roles:**
  - C drives the UI.
  - B explains the roles and fusion.
  - A runs the terminal parts (replay CLI, `docker compose stop intel`, Grafana).

---

## If we fall behind

Drop work in this order:

1. BattLeDIM test
2. Learned weights / IsolationForest
3. Map
4. Grafana (plain `/metrics` + logs are the minimum)
5. Weather strip

Never drop: the reject log, fusion rules, review gate, B and C replay, load-test numbers, data note.

## Load balance

- **A** has the most tasks, but most are routine.
- **B** has the hardest part (fusion), and it carries the most marks. If B finishes early, B takes the k6 runs.
- **C** has the most visible work. If React gets slow, simplify the map first.

---

# Tech Stack

## Backend + intelligence (A, B)

| Need | Pick | Why |
|---|---|---|
| Language | **Python 3.12** (`python:3.12-slim`) | Every ML library has ready-made packages for it. Don't develop on the laptop's own Python 3.14 |
| Local environment | **uv** (`uv venv --python 3.12`) | Sets up 3.12 in seconds, so tests run without rebuilding Docker |
| API | **FastAPI** + **Uvicorn** | Quick to write, automatic `/docs` page, async |
| Validation | **Pydantic v2** for API input, **jsonschema** against the provided schema files | The rubric asks for schema validation |
| Data work | **pandas** + **numpy** | Baselines, median/MAD, daily series |
| ML | **scikit-learn** | TF-IDF + LogisticRegression (report filter), IsolationForest (stretch) |
| Stats | plain numpy | CUSUM is about 10 lines, no statsmodels needed |
| Database | **PostgreSQL 16** (`postgres:16-alpine`) | Can be stopped in the demo to show the read-only snapshot |
| DB access | **SQLAlchemy 2.0 Core** + **psycopg 3** | Simple SQL-style code, no heavy ORM |
| Retry | **tenacity** | Retry with backoff when the DB is down |
| Cache | plain Python dict holding the last queue snapshot | Enough for the DB-down demo |
| Calls from api to intel | **httpx**, 2-second timeout | On timeout the API switches to the fallback ranker |
| Logs | **python-json-logger** | JSON logs with little code |
| Metrics | **prometheus-fastapi-instrumentator** + **prometheus_client** | Request latency comes free. Add custom counters for rules fired, rejects and case transitions |
| Tests | **pytest** + FastAPI `TestClient` | Scenario acceptance tests |
| Excel | **openpyxl** | Reads the BanglaPSG xlsx |

One Docker image, run as two services: `api` and `intel`. Stopping `intel` demos the fallback.

### requirements.txt to start with

```
fastapi
uvicorn[standard]
pydantic
jsonschema
sqlalchemy
psycopg[binary]
pandas
numpy
scikit-learn
openpyxl
httpx
tenacity
python-json-logger
prometheus-client
prometheus-fastapi-instrumentator
python-multipart
pytest
```

Pin exact versions after the first good install (`uv pip freeze`).

## Frontend (C)

| Need | Pick | Why |
|---|---|---|
| Framework | **React 18 + Vite** (Node 22) | Fast start, hot reload |
| Language | **JavaScript** | TypeScript costs time in 7 hours |
| Styling | **Tailwind CSS** | Badges, bars and tables quickly |
| Charts | **Recharts** | Line chart + shaded baseline band (`Area`) |
| Map | **react-leaflet** + OSM tiles | GeoJSON polygons in a few lines. Polygons must still draw offline |
| Data fetching | plain `fetch` + 5-second polling | Nothing extra to learn. The queue refreshes on its own after a replay |
| Routing | **react-router** | 5 screens |
| Serving | `npm run build` → **nginx:alpine** | Small container. nginx forwards `/api` to the backend, so there are no CORS problems |

## DevOps + monitoring (A)

| Need | Pick |
|---|---|
| Deploy | **Docker Compose v2** with a `monitoring` profile |
| Metrics store | **Prometheus** (`prom/prometheus`) |
| Dashboard | **Grafana** (`grafana/grafana`), datasource and dashboard loaded from files |
| Load test | **k6** (`grafana/k6` image) |
| Shortcuts | **Makefile**: `make up`, `make seed`, `make scenario-b`, `make test`, `make loadtest` |
| CI (optional) | GitHub Actions: pytest + `docker compose build` |
| Diagram | Mermaid in the README, or draw.io exported as PNG |

## Not using, and why

| Tool | Reason |
|---|---|
| LLMs / LangChain | CPU only, internet may be slow, and the rules punish invented numbers. Templates are safer |
| Kubernetes | Compose meets the rule with no setup time |
| Redis, Kafka, Celery | Extra containers not needed at this data size |
| Streamlit | Weak for case workflow and roles. Risks looking "notebook-like" |
| LightGBM / deep learning | Not enough real labels |
| rapidfuzz | Fuzzy matching mixes up "Mirpur 10" and "Mirpur 12". We use exact alias matching |

## Resources

All 7 containers together (db, api, intel, ui, prometheus, grafana, plus k6 while it runs) use roughly 1.2–1.5 GB of RAM. During development, run without `--profile monitoring` if memory is tight.

## Pre-pull (only if the event rules allow it)

```
docker pull python:3.12-slim postgres:16-alpine node:22-alpine nginx:alpine prom/prometheus grafana/grafana grafana/k6
```

---

# Rules check

## Allowed by the problem statement

- Any language or framework. The statement only asks for CPU-only work.
- Docker Compose, which is named as a deploy option.
- Prometheus/Grafana and CI/CD, which are recommended.
- Template explanations, which are named as an option.
- Open-Meteo weather and OSM data, explicitly allowed with citation.
- Generated history, which is required and must be labelled.

## Grey area

**BanglaPSG** (real social-media complaints):
- Use it to train the report filter only.
- Never show its text in the UI.
- Cite it, and mention it in the data note.
- Drop it if the organisers object. The keyword fallback still works.

## Must follow

- No auto-dispatch, no billing changes, no valve control, no theft claims.
- `ground_truth_tag` is for validation only and is never read by ranking.
- No hard-coded secrets. Redact PII in logs.
- The operator UI must be a working app, not a notebook.

## Ask the organisers before the final

1. Can code written before the 7 hours be used? This affects `prototype/`.
2. Is there internet at the venue (pip, npm, docker pull, map tiles)?
3. Are AI coding assistants allowed?
4. Are open-source libraries allowed? (Almost always yes.)
5. Can we pre-pull Docker images and pre-download datasets?
