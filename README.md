# Water-Loss-Leak-Prioritization-Command-Platform

**Live demo: https://sylvan.daftar-e.com**

| Link | What |
|---|---|
| [sylvan.daftar-e.com](https://sylvan.daftar-e.com) | operator UI (priority queue, map, cases, feeds and roles) |
| [sylvan.daftar-e.com/api/v1/queue](https://sylvan.daftar-e.com/api/v1/queue) | ranked queue from the API |
| [sylvan.daftar-e.com/grafana/](https://sylvan.daftar-e.com/grafana/) | monitoring dashboards (read-only) |

The demo is public: anyone can replay a scenario, so it may not be on the baseline when you open it.
Reset with `curl -X POST https://sylvan.daftar-e.com/api/v1/replay -H 'Content-Type: application/json' -d '{"scenarios":[]}'`.
How it is deployed: [docs/DEPLOY.md](docs/DEPLOY.md).

## Folder layout

| Folder | Owner | What |
|---|---|---|
| `backend/app/api/` | backend | ingest, routes, cases, fallback ranker |
| `backend/app/intel/` | intelligence | temporal, hydraulic, reports, fusion, ranker, explain |
| `backend/app/common/` | shared | row format (`schema.py`), sim clock (`clock.py`) |
| `backend/tests/` | all | pytest |
| `ui/` | frontend | React operator app on mock data (`cd ui && npm install && npm run dev`, see `ui/README.md`) |
| `data/` | backend | generated rows (`data/generated`), eval labels (`data/labels`), public-data calibration (`data/external/derived`) |
| `datagen/` | data | reproducible data generator + Data_Pack audit (`python -m datagen ...`) |
| `tests/datagen/`, `tests/contract/` | data / backend | generator tests; **platform ingest contract** the backend must pass |
| `ops/` | backend | Prometheus (+ alert rules), Grafana dashboard, k6 + Python load test, measured results (see `docs/OBSERVABILITY.md`) |
| `experiments/` | intelligence | model-selection experiments (`temporal_anomaly/`, `hydraulic_stress/`) |
| `docs/` | all | roadmap, plan, data note |

## Run

```
cp .env.example .env
docker compose up --build
make health
```

Monitoring and load test: Prometheus http://localhost:9090, Grafana http://localhost:3000
(dashboard "NRW Command Platform"), `make load` for k6. Details and measured results are in
[docs/OBSERVABILITY.md](docs/OBSERVABILITY.md).

## Data (extended dataset)

The generated data is committed and ready to use. Read it through
`datagen.io.load_for_inference(entity)`; it drops `ground_truth_tag` and never touches labels.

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

**Backend:** implement the contract adapter and run
`PLATFORM_ADAPTER=<module>:<Class> pytest tests/contract`.

**Docs:**
* `docs/RESPONSIBLE_DESIGN.md`: human review boundaries, failing safely, wording, privacy, known false positives.
* `docs/DEMO_SCRIPT.md`: live demo script.
* `docs/ARCHITECTURE.md`: architecture diagrams (ingest → roles → fusion → app → monitoring, deployment, queue request with fallback, case lifecycle).
* `docs/DATA_NOTE.md`: method, assumptions, limitations, models used.
* `docs/DATA_PACK_AUDIT.md`: Data_Pack issues and rules C01–C14.
* `docs/DATA_SOURCES.md`: data sources and licences.
* `docs/schema_extensions.md`: columns and conventions.
* `docs/EXPERIMENT_TEMPORAL.md`: R1 model selection (Z-score, CUSUM, Isolation Forest, STL, ensembles; Optuna).
* `docs/EXPERIMENT_HYDRAULIC.md`: R2 model selection (tuned rule, logistic regression, gradient boosting, LightGBM, ensembles; Optuna).
* `docs/FUSION_POLICY.md`: how fusion-1.2 combines the roles: likelihood, rules F1–F8, confidence (data quality × calibrated evidence), next step and human review.
* `docs/EXPERIMENT_EXPLAINER.md`: Explanation role (cause attribution: rule vs decision tree / logistic regression / LightGBM; faithfulness of per-item evidence; grounding audit and hallucination guard) and the fusion-1.2 policy evaluation, on a day-by-day replay of the real pipeline.
