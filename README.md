# Water-Loss-Leak-Prioritization-Command-Platform

A control-room platform for non-revenue water: it reads meter, pressure, work-order and citizen-report
data per DMA, runs four analysis roles and a fusion policy, and gives operators a ranked queue that
shows its evidence and confidence, plus a case workflow with an audit trail. It suggests; people decide.
Nothing is dispatched automatically.

How it works, the assumptions it makes and its limits: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

**Live demo: https://sylvan.daftar-e.com**

| Link | What |
|---|---|
| [sylvan.daftar-e.com](https://sylvan.daftar-e.com) | operator UI (priority queue, map, cases, feeds and roles) |
| [sylvan.daftar-e.com/api/v1/queue](https://sylvan.daftar-e.com/api/v1/queue) | ranked queue from the API |
| [sylvan.daftar-e.com/grafana/](https://sylvan.daftar-e.com/grafana/) | monitoring dashboards (read-only) |

The demo is public: anyone can replay a scenario, so it may not be on the baseline when you open it.
Reset with `curl -X POST https://sylvan.daftar-e.com/api/v1/replay -H 'Content-Type: application/json' -d '{"scenarios":[]}'`.
How it is deployed: [docs/DEPLOY.md](docs/DEPLOY.md).

## Run it locally

Needs Docker with Compose. Nothing else: the UI is built inside its container.

```
cp .env.example .env
docker compose up --build -d
curl localhost:8000/ready          # {"status":"ready"} once the first seed is done (~30 s)
```

| URL | What |
|---|---|
| http://localhost:8080 | **operator UI** (served by the `web` container, `/api` proxied to the API) |
| http://localhost:8000/api/v1/queue | API: ranked queue ([docs/BACKEND_API.md](docs/BACKEND_API.md)) |
| http://localhost:8000/health, `/ready`, `/metrics` | API liveness, readiness (database + seed), Prometheus metrics |
| http://localhost:8001/health | intel service |
| http://localhost:3000 | Grafana, dashboard "NRW Command Platform" (admin/admin to edit) |
| http://localhost:9090 | Prometheus, with alert rules |

`make down` stops everything. `make test` runs the backend tests in the intel container.

**UI development** with hot reload, against the running backend: `cd ui && npm install && npm run dev`,
then open http://localhost:5173. See [ui/README.md](ui/README.md).

**Without Docker:** see [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md#run). The API then uses SQLite
and seeds itself.

## Demo walkthrough

All of these work from the UI's **Replay** menu, or with
`curl -X POST localhost:8000/api/v1/replay -H 'Content-Type: application/json' -d '{"scenarios":["b"]}'`.

| Step | What to look at |
|---|---|
| Baseline | DMA-MDP-007 and DMA-GUL-014 on top; open one to see the factor bars, evidence with sources, and the Bangla/English explanation |
| Scenario B (report flood) | DHN rises on reports alone. Fusion F1: meters and pressure are flat, so it is **verify first**, confidence capped, review required. 10 burst reports become 6 distinct messages |
| Scenario C (stale/offline pressure) | Only the affected DMAs lose confidence and show the stale caveat (per-DMA degraded mode) |
| Cases | Open a case → tick review → assign a crew → switch "Acting as" to crew lead → acknowledge → start → close or escalate. The audit trail fills in as you go |
| Intel down | `docker compose stop intel`, then replay any scenario or press **1h** in the top bar: the queue switches to the **fallback ranker**, every item needs review, the UI shows "down · fallback" and Grafana's IntelDown alert fires. `docker compose start intel` to recover |
| Bad data | `curl -F file=@Data_Pack/Data_Pack/samples/invalid_ingest.csv localhost:8000/api/v1/ingest/metrics`: each bad row comes back with its reason (negative consumption, bad timestamp, …) and nothing from it is merged; the rejects stay listed at `/api/v1/ingest/rejects` |

Stopping intel alone does not show the fallback: the API keeps serving the last intel queue until
the data changes. That's on purpose, because the data hasn't changed, so the queue is still correct.
A replay or a clock step changes the data.

## Load test

```
make load-compose     # k6: steady 20 operators, then a ramp 20 → 50 (scenarios B + C loaded)
make load-fallback    # k6 with intel stopped: the fallback ranker answers under load
```

Measured on one laptop with the compose stack, 0 % errors in every run:

| Run | `/queue` p95 | All requests p95 | Queue from fallback |
|---|---|---|---|
| 20 operators | 15 ms | 20 ms | 0 % |
| ramp to 50 operators | 621 ms | 624 ms | 0 % |
| 20 operators, intel stopped | 20 ms | 33 ms | 100 % |

Full report (method, environment, thresholds, results, what we fixed, limits): **[docs/LOAD_TEST_REPORT.md](docs/LOAD_TEST_REPORT.md)**.

## Folder layout

| Folder | What |
|---|---|
| `backend/app/api/` | ingest and validation, routes, scenarios and sim clock, queue cache, cases and audit |
| `backend/app/intel/` | roles (temporal, hydraulic, reports NLP), fusion, ranker, explanation |
| `backend/app/common/` | shared row format, sim clock, metrics, fallback ranker |
| `backend/tests/` | pytest |
| `ui/` | React operator app ([ui/README.md](ui/README.md)) |
| `data/` | extended dataset (`generated/`), evaluation labels (`labels/`), public-data calibration (`external/derived`) |
| `datagen/` | reproducible data generator and Data_Pack audit (`python -m datagen ...`) |
| `tests/datagen/`, `tests/contract/` | generator tests; platform ingest contract |
| `ops/` | web container (Caddy), Prometheus and alert rules, Grafana dashboards, k6 and Python load tests, measured results |
| `experiments/` | model-selection experiments (temporal, hydraulic, reports NLP, impact ranker) |
| `scripts/` | `validate.py` (writes docs/VALIDATION.md), `train_intent.py`, `deploy.sh` |
| `docs/` | see below |

## Documentation

| Document | What |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | **Start here.** Architecture diagrams (Mermaid), operational problem, components, data flow, roles and fusion, case workflow, resilience, assumptions, limitations |
| [FUSION_POLICY.md](docs/FUSION_POLICY.md) | How fusion-1.2 combines the roles: likelihood, rules F1–F9, confidence, next step, human review |
| [VALIDATION.md](docs/VALIDATION.md) | Leak detection, role ablation, queue ranking, reports NLP, scenario checks, known limits |
| [LOAD_TEST_REPORT.md](docs/LOAD_TEST_REPORT.md) | **Load test report:** method, results at 20 and 50 operators and with intel down, fixes, limits |
| [OBSERVABILITY.md](docs/OBSERVABILITY.md) | Metrics, dashboard, alerts, load-test method and measured results |
| [BACKEND_API.md](docs/BACKEND_API.md), [INTEL_API.md](docs/INTEL_API.md), [UI_WIRING.md](docs/UI_WIRING.md) | API reference and how the UI uses it |
| [EXPERIMENT_TEMPORAL.md](docs/EXPERIMENT_TEMPORAL.md) | R1 model selection: z-score, CUSUM, Isolation Forest, STL, ensembles (Optuna) |
| [EXPERIMENT_HYDRAULIC.md](docs/EXPERIMENT_HYDRAULIC.md) | R2 model selection: tuned rule, logistic regression, gradient boosting, LightGBM, ensembles |
| [EXPERIMENT_EXPLAINER.md](docs/EXPERIMENT_EXPLAINER.md) | Explanation role: cause attribution, faithfulness, grounding and hallucination guard; fusion-1.2 evaluation |
| [RESPONSIBLE_DESIGN.md](docs/RESPONSIBLE_DESIGN.md) | Human review boundaries, failing safely, wording, privacy, known false positives |
| [DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | Live demo script |
| [DATA_NOTE.md](docs/DATA_NOTE.md) | How the extended data was generated, assumptions, limitations |
| [DATA_PACK_AUDIT.md](docs/DATA_PACK_AUDIT.md) | Data_Pack issues and quirk rules C01–C14 |
| [DATA_SOURCES.md](docs/DATA_SOURCES.md), [schema_extensions.md](docs/schema_extensions.md) | Data sources and licences; added columns and conventions |
| [DEPLOY.md](docs/DEPLOY.md) | Server deploy (live demo) |
| [ROADMAP.md](docs/ROADMAP.md), [PHASE_PLAN.md](docs/PHASE_PLAN.md) | The original plan |

## Data (extended dataset)

The generated data is committed and ready to use. Every row says where it came from in `source`.
Read it through `datagen.io.load_for_inference(entity)`, which drops `ground_truth_tag` and never
touches labels.

| Path | What |
|---|---|
| `data/generated/*_extended.csv` | Original Data_Pack rows (`source=original`, values unchanged) + 90-day generated history and events (`generated` / `derived_yorkshire` / `llm_generated` / `osm`) |
| `data/generated/dma_boundaries_extended.geojson`, `crews_extended.csv` | Gap fills: polygons for all 8 DMAs, crew roster for the scenario days |
| `data/labels/` | **Evaluation only**: events (incl. `EV-ORIG-*` annotations of the original data), report labels, splits |

```
pip install -r requirements-datagen.txt
python -m datagen build --seed 42 --mode public   # rebuild (uses committed data/external/derived)
python -m datagen validate                        # 0 schema failures, 0 invariant violations
python -m datagen audit                           # Data_Pack inconsistency audit
pytest tests                                      # datagen + platform contract
```

Raw public downloads (~330 MB) are not committed. Re-create them with
`python -m datagen fetch --yorkshire-areas E1 W1 --istanbul-csv <Kaggle CSV>`.
The platform contract runs with `make contract`.
