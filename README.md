# Water-Loss-Leak-Prioritization-Command-Platform

## Folder layout

| Folder | Owner | What |
|---|---|---|
| `backend/app/api/` | backend | ingest, routes, cases, fallback ranker |
| `backend/app/intel/` | intelligence | temporal, hydraulic, reports, fusion, ranker, explain |
| `backend/app/common/` | shared | row format (`schema.py`), sim clock (`clock.py`) |
| `backend/tests/` | all | pytest |
| `ui/` | frontend | React app |
| `data/` | backend | generator, external data, generated rows |
| `ops/` | backend | prometheus, grafana, k6 |
| `docs/` | all | roadmap, plan, data note |

## Run

```
cp .env.example .env
docker compose up --build
make health
```
