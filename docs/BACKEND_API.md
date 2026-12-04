# Backend API (ingestion)

The backend API runs on port **8000**. It stores everything in PostgreSQL. On start it creates the tables and seeds them once: Data_Pack master + gazetteer, plus the generated `data/generated/*_extended.csv` files (they include the original rows).

```
docker compose up --build
curl localhost:8000/ready
curl -X POST localhost:8000/api/v1/scenarios/b/apply
docker compose exec api python -m app.api.replay reset seed b c    # same from the command line
```

Postgres is on host port 5440 (set `DB_PORT` to change it).

## Endpoints

| Method | Path | Use |
|---|---|---|
| GET | `/health`, `/ready` | ready = database up and seeded |
| POST | `/api/v1/ingest/{entity}` | upload a file (form field `file`). CSV entities: `metrics`, `reports`, `pressure_events`, `work_orders`, `crews`, `critical_sites`, `dma_master`, `gazetteer`. JSON: `feed_status`, `work_order_update` |
| GET | `/api/v1/ingest/runs` | every ingest run: accepted / rejected / duplicates |
| GET | `/api/v1/ingest/rejects?run_id=` | rejected rows with the reason. Report text and notes are hidden |
| POST | `/api/v1/seed?samples_only=&force=` | seed again (does nothing if already seeded, unless `force`) |
| POST | `/api/v1/reset?reseed=true` | empty every table, seed again |
| GET | `/api/v1/scenarios` | scenarios and whether each one is applied |
| POST | `/api/v1/scenarios/{a,b,c,d,e,h}/apply` | replay a scenario once. `h` = holdout injection (completed rows) |
| POST | `/api/v1/clock` `{"to": ts}` | move the simulation clock forward (never back) |
| GET | `/api/v1/state` | `{now, state}` in the intel `POST /score` format. No `ground_truth_tag` |
| GET | `/api/v1/metrics/{dma_id}/{day}` | metric of record for the day + intraday point checks |
| GET | `/api/v1/work_orders/{wo_id}` | work order with its audit history |
| GET | `/api/v1/system` | clock, ingest status, feed sensors, row counts, last runs, intel up/down |
| GET | `/metrics` | Prometheus text: requests, errors, ingest rows by entity |

## Ingest rules

- Every row is checked against the Data_Pack schema (`datagen.schemas`), plus: DMA must be in `dma_master`, timestamps strictly `YYYY-MM-DDTHH:MM:SSZ`, numbers ≥ 0, flags from the enum. Bad rows are rejected and logged before anything is merged.
- Metric rows at `T00:00:00Z` are `daily`. Any other time is an `intraday_check` (scenario B's 18:00 row) and never replaces the daily row.
- Scenario C overlay rows are stored as `flags_only` rows. The daily values and their timestamps stay; the metric of record shows the added flags and `flags_applied_at`.
- Same key twice: the first copy stays and the second counts as a duplicate. A real row replaces a generated row with the same key.
- Work order update: merged by `wo_id`, only the given fields change (owner stays), and a `status_change` audit entry is written. `sla_hours_remaining` is stored as given.
- `ground_truth_tag` goes only to the `validation_labels` table.
- Logs are JSON lines: `ingest_run`, `ingest_reject`, `scenario_applied`, `work_order_update`, `seed_done`.

## Contract tests

```
pytest tests/contract                                                     # reference adapter
cd backend && PLATFORM_ADAPTER=contract_adapter:Adapter pytest ../tests/contract   # real backend
```

C08 and C09 skip until the backend calls intel.
