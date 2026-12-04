# Backend API (ingestion)

The backend API runs on port **8000**. It stores everything in PostgreSQL. On start it creates the tables and seeds them once: Data_Pack master + gazetteer, plus the generated `data/generated/*_extended.csv` files (they include the original rows).

```
docker compose up --build
curl localhost:8000/ready
curl -X POST localhost:8000/api/v1/scenarios/b/apply
docker compose exec api python -m app.api.replay reset seed b c    # same from the command line
```

Postgres is on host port 5440 (set `DB_PORT` to change it). CORS allows the Vite UI on `localhost:5173` / `:4173` (`CORS_ORIGINS` to change). How the UI maps to these endpoints: `docs/UI_WIRING.md`.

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
| POST | `/api/v1/replay` `{"scenarios": ["b","c"]}` | UI scenario picker: reset, seed, apply the list in order (about 2 s) |
| POST | `/api/v1/scenarios/{a,b,c,d,e,h}/apply` | replay a scenario once. `h` = holdout injection (completed rows) |
| POST | `/api/v1/clock` `{"to": ts}` | move the simulation clock forward (never back) |
| GET | `/api/v1/state` | `{now, state}` in the intel `POST /score` format. No `ground_truth_tag` |
| GET | `/api/v1/metrics/{dma_id}/{day}` | metric of record for the day + intraday point checks |
| GET | `/api/v1/work_orders/{wo_id}` | work order with its audit history |
| GET | `/api/v1/system` | clock, ingest status, feed sensors, row counts, last runs, intel up/down |
| GET | `/api/v1/queue` | ranked queue: state from the database → intel `POST /score`. Cached until new data, a clock move, a case change or a role switch. When intel is down, slow (>3 s) or fails, the **fallback ranker** answers (`source: "fallback"`, every item `review_required`, `mode: verify_first`). Each item also has `priority_level` (P1 ≥ 0.5, P2 ≥ 0.15, P3 ≥ 0.03, else P4; the same bands as the UI), `rank_change`, `case`, `owner`, `status`. Top level: `source`, `scenarios` (applied), `intent_model` |
| GET | `/api/v1/context?days=60` | UI context in the `ui/mock/static` shape, read from the database: `dma_boundaries`, `dma_master`, `critical_sites` (clinic/hospital/school), `crews`, real `work_orders` with current status, `metrics_history` (overlays merged), `point_checks`, `feed_status`, `scenarios_applied` |
| GET | `/api/v1/dma/{dma_id}?days=60` | detail: queue item, daily series with a night-flow baseline band (median ± 2 MAD over 28 days), point checks/overlays, reports, pressure events, work orders, given critical sites + count of nearby OSM sites, feed sensors, cases |
| GET | `/api/v1/roles` · POST `/api/v1/roles/{role}/disable\|enable` | role status and the role-down switch, passed to intel |
| POST | `/api/v1/feeds/recover` | scenario C recovery: every pressure sensor reports live at the sim clock, global ingest status back to `ok`. Runs through the normal feed_status ingest (logged as a run with kind `recover`). Metric rows keep their stale flags, so confidence comes back only partly |
| POST | `/api/v1/models/intent/unload\|load` | model-down demo: intel's reports role switches to its keyword rules (and back); the queue is rebuilt |
| GET | `/api/v1/cases?status=&dma_id=` | cases |
| POST | `/api/v1/cases` `{dma_id, actor, note}` | open a case from the current queue item (one open case per DMA, else 409) |
| GET | `/api/v1/cases/{id}` | case with its audit trail |
| POST | `/api/v1/cases/{id}/review` `{actor, note}` | review tick (needed before assigning when the queue said `review_required`) |
| POST | `/api/v1/cases/{id}/transition` `{action, actor, note, owner_role, crew_id, resolution_code}` | actions: `acknowledge` (from new, or from assigned = crew lead accepts), `assign` (needs `owner_role`; `crew_id` must be on shift and available), `unassign`, `start` (needs an owner), `escalate`, `close` (needs `resolution_code`), `note` (text only, status stays). Wrong state → 409 |
| GET | `/api/v1/audit.csv?case_id=` | audit export |
| GET | `/metrics` | Prometheus text, see "Monitoring" below |

## Monitoring

```
make monitor     # Prometheus :9090, Grafana :3000 (dashboards "NRW Command Platform" and "NRW queue, cases and feeds")
```

Both services expose `/metrics` (scraped every 5 s):

| Metric | Service | What |
|---|---|---|
| `http_request_duration_seconds` (histogram), `http_requests_total` | api, intel | by `service`, `method`, route template `path` (ids folded in), `status` |
| `ingest_rows_total{entity,status}` | api | accepted / rejected / duplicate rows |
| `case_transitions_total{action,to}` | api | every case action |
| `queue_builds_total{source}`, `queue_cache_total{result}`, `queue_fallback_active` | api | intel vs fallback, cache hits |
| `intel_call_duration_seconds{result}` | api | the API → intel `/score` call |
| `queue_items`, `queue_review_required` | api | last queue |
| `feed_staleness_seconds{dma_id,sensor_id,status}` | api | sim time since the sensor was last live |
| `role_up{role}` | api | role status as last seen from intel |
| `scenario_replays_total{scenario}` | api | replays |
| `intel_score_duration_seconds{source}`, `intel_score_errors_total` | intel | one scoring run (roles + fusion + ranker) |
| `fusion_rules_fired_total{rule}`, `fusion_decisions_total{next_step}` | intel | policy activity |
| `intel_role_up{role}`, `intel_intent_model_loaded`, `intel_queue_review_required`, `intel_queue_items` | intel | role and model status |

Logs are JSON lines (`ingest_run`, `ingest_reject`, `scenario_applied`, `queue_built`, `case_transition`,
`fusion_decision`, `score_done`...). Report text, notes and row previews are written as `[hidden]`, and digit runs
of 7 or more (phone numbers) are masked. Alert rules, load test and measured results: `docs/OBSERVABILITY.md`.

The first dashboard and the alert rules use the `api_*`, `ingest_rows_*_total` and `intel_score_*` names; they are
still exported next to the ones above.

## Ingest rules

- Every row is checked against the Data_Pack schema (`datagen.schemas`), plus: DMA must be in `dma_master`, timestamps strictly `YYYY-MM-DDTHH:MM:SSZ`, numbers ≥ 0, flags from the enum. Bad rows are rejected and logged before anything is merged.
- Metric rows at `T00:00:00Z` are `daily`. Any other time is an `intraday_check` (scenario B's 18:00 row) and never replaces the daily row.
- Scenario C overlay rows are stored as `flags_only` rows. The daily values and their timestamps stay; the metric of record shows the added flags and `flags_applied_at`.
- Same key twice: the first copy stays and the second counts as a duplicate. A real row replaces a generated row with the same key.
- Work order update: merged by `wo_id`, only the given fields change (owner stays), and a `status_change` audit entry is written. `sla_hours_remaining` is stored as given.
- `ground_truth_tag` goes only to the `validation_labels` table.
- Logs are JSON lines: `ingest_run`, `ingest_reject`, `scenario_applied`, `work_order_update`, `seed_done`.

## Cases

- States: `new → acknowledged → assigned → in_progress → closed`, or the crew lead's path `assigned → acknowledged → in_progress`. `escalated` from any open state.
- Every open work order becomes a case at seed time (status and owner taken from the order).
- The audit table is append-only: who, what, from → to, note, sim time.
- Closing a case with a work order closes the order too (merged by `wo_id`, owner kept, audited).
- Scenario E closes the WO-8831 case through the same path (`actor: replay`).
- Resolution codes: `leak_repaired`, `no_leak_found`, `billing_corrected`, `duplicate`, `false_alarm`, `monitoring_only`, `other`.
- The system never assigns by itself: crew suggestions in the queue are suggestions only (`auto_dispatch: false`).

## Contract tests

```
pytest tests/contract                                                     # reference adapter
cd backend && PLATFORM_ADAPTER=contract_adapter:Adapter pytest ../tests/contract   # real backend
```

All 11 pass, including C08 (two causes on MDP 12-03) and C09 (WO-9155 is verify-first).
