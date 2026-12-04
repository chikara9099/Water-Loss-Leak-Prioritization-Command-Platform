# Observability, deploy and load test

Everything lives in `ops/`:

| Path | What |
|---|---|
| `ops/prometheus/prometheus.yml` | Scrapes `api:8000/metrics` and `intel:8001/metrics` every 5 s (compose network) |
| `ops/prometheus/prometheus.local.yml` | Same, for services running on the host (`localhost`) |
| `ops/prometheus/alerts.yml` | Alert rules: API/intel down, queue served by fallback, role disabled, intent model unloaded, 5xx > 1 %, `/queue` p95 > 1 s |
| `ops/grafana/provisioning/` | Prometheus datasource + dashboard provider (auto-loaded) |
| `ops/grafana/dashboards/nrw-platform.json` | "NRW Command Platform" dashboard (home dashboard) |
| `ops/k6/load.js` | k6 load test (ramp 20 → 50 operators, thresholds) |
| `ops/loadtest.py` | Same traffic mix in Python, for machines without Docker or k6 |
| `ops/results/` | Measured results (JSON), committed as evidence |

## Run

```
docker compose up --build -d          # db, api, intel, prometheus, grafana
make monitor                          # (or just the two monitoring containers)
make load                             # k6 full profile (~3.5 min) -> ops/results/k6-summary.json
make load-smoke                       # k6 20 s smoke check
```

* Prometheus: http://localhost:9090 (Alerts tab shows the rules above)
* Grafana: http://localhost:3000, anonymous view enabled, admin/admin to edit
* Raw metrics: `curl localhost:8000/metrics`, `curl localhost:8001/metrics`

Without Docker (what we used on the demo laptop):

```
cd backend
PYTHONPATH="..;." python -m uvicorn app.intel.main:app --port 8001     # Linux/mac: PYTHONPATH="..:."
PYTHONPATH="..;." python -m uvicorn app.api.main:app  --port 8000      # SQLite fallback, auto-seeds
python ops/loadtest.py --users 20 --duration 60
```

## Metrics

**API** (`/metrics` on :8000)

| Metric | Type | Meaning |
|---|---|---|
| `api_request_duration_seconds{method,route}` | histogram | Latency per route template (`/api/v1/dma/{dma_id}`, so labels stay bounded) |
| `api_http_requests_total{method,route,status}` | counter | Requests by status class (`2xx`, `4xx`, `5xx`) |
| `api_queue_responses_total{source}` | counter | `/queue` answers from `intel` vs `fallback` ranker |
| `api_intel_fallbacks_total` | counter | Calls to intel that failed and fell back |
| `api_intel_last_call_ms` | gauge | Duration of the last successful intel `/score` call |
| `api_requests_total`, `api_errors_total` | counter | Totals |
| `ingest_rows_{accepted,rejected,duplicates}_total{entity}` | counter | Ingest outcome per entity |

**Intel** (`/metrics` on :8001)

| Metric | Type | Meaning |
|---|---|---|
| `intel_score_requests_total`, `intel_score_errors_total`, `intel_score_seconds_sum` | counter | Scoring calls, failures and time spent |
| `intel_fusion_rules_fired_total{rule}` | counter | Which fusion rules (F1–F7) fired |
| `intel_role_up{role}` | gauge | 1 = role enabled, 0 = disabled |
| `intel_intent_model_loaded` | gauge | 1 = TF-IDF intent model, 0 = keyword rules |
| `intel_queue_items`, `intel_queue_review_required` | gauge | Size of the last queue and how many items need human review |

## Dashboard

Row 1, health and resilience: API up, intel up, fallback answers in the last 5 min, roles up, intent model, queue size, review-required count.
Row 2, traffic: request rate per route, `/queue` p50/p95/p99, p95 per route, 4xx/5xx rate.
Row 3, intelligence: queue source (intel vs fallback), scoring rate and mean time, fusion rules fired, role status, ingest accepted/rejected.

**Resilience demo, visible live on the dashboard:**
1. `docker compose stop intel`: the Intel tile turns red, `IntelDown` fires, and "Queue responses by source" switches to `fallback`.
2. `POST /api/v1/roles/hydraulic/disable`: "Roles up" drops to 2, `IntelRoleDisabled` fires, and review-required goes up.
3. `POST /api/v1/models/intent/unload`: the Intent model tile shows RULES.

## Load test results (measured)

Measured on 2026-12-04 on the team laptop (Windows 11, Python 3.14), **no Docker**: one uvicorn
worker per service and the SQLite fallback database. These numbers are not from Postgres or the
compose stack. Re-run `make load` there and add the result here.
Traffic mix per virtual user: `/queue` every iteration, then `/dma/{id}` 50 %, `/cases` 20 %,
`/context` 15 % or `/system` 15 %, with 1–2 s think time.

| Run | Users | Requests | Throughput | Errors | p50 | p95 | `/queue` p95 | File |
|---|---|---|---|---|---|---|---|---|
| Normal | 20 | 988 in 63 s | 15.6 req/s | **0 %** | 84 ms | 2.9 s | **361 ms** | `ops/results/loadtest-20261204-145842.json` |
| Peak | 50 | 774 in 50 s | 15.5 req/s | **0 %** | 1.6 s | 5.0 s | 2.7 s | `ops/results/loadtest-20261204-145943.json` |

All 1,381 `/queue` answers in both runs were scored by intel (no fallback).

**k6** (`k6 v2.4.0`, `ops/k6/load.js`, same laptop and setup):

| Profile | Load | Requests | Errors | p50 / p95 | `/queue` p95 | `/dma` p95 | Thresholds |
|---|---|---|---|---|---|---|---|
| smoke | 5 users, 20 s | 51 | **0 %** | 39 / 2710 ms | **82 ms** | 249 ms | all pass |
| load | ramp 20 → 50 users, 3.5 min | 3,173 (15.6/s) | **0 %** | 468 / 4431 ms | 1597 ms | 4965 ms | errors < 1 % **PASS**, checks > 99 % **PASS**, `/queue` and `/dma` p95 < 800 ms **FAIL** |

The latency thresholds fail at the 50-user peak on one worker with SQLite. We left them at 800 ms
on purpose rather than loosening them to pass.

**What the numbers say:**
* With 20 operators the operator path is fast: `/queue` p50 37 ms, p95 361 ms, and no errors.
* Throughput levels off at about 15 req/s on this setup. At 50 users requests queue up (latency
  rises), but nothing fails. The limit is a single worker plus SQLite: `/dma` and `/context`
  build 60-day series per request, and `/system` counts every table and calls intel twice.
* Next steps, not done: run `--workers 4` on Postgres (compose), cache `/context` (it changes
  only on replay or ingest), and cache the intel `/roles` and `/health` lookups in `/system`.
* With intel down, the first `/queue` waits for the 3 s `INTEL_TIMEOUT` before the fallback ranker
  answers (measured 4.3 s in a TestClient run). Lower `INTEL_TIMEOUT` if the fallback must answer faster.
