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
make load-compose                     # k6: steady 20 users, then the 20 -> 50 ramp (~5 min)
make load-fallback                    # k6 with intel stopped: the fallback ranker under load (~1.5 min)
make load                             # k6 full profile alone (~3.5 min)
make load-smoke                       # k6 20 s smoke check
```

Each run writes `ops/results/k6-<run>-summary.json` and prints a short summary with PASS/FAIL per threshold.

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

The standalone report for reviewers is [LOAD_TEST_REPORT.md](LOAD_TEST_REPORT.md). The numbers below are the same.

### Compose stack (Postgres): the numbers to quote

Measured on 2026-12-04 with `make load-compose` and `make load-fallback`. The whole stack (Postgres,
API, intel, Prometheus, Grafana, k6) ran on one laptop: Intel i5-1135G7 (4 cores, 8 threads), 8 GB
RAM, Linux, one uvicorn worker per service. k6 shares the CPU with the services, so these numbers
are a floor. State: scenarios B + C replayed first, so the queue has the report flood, stale and
offline feeds, and degraded confidence: the busiest state in the pack.

Traffic per virtual user: `/queue` every iteration, then `/dma/{id}` 50 %, `/cases` 20 %,
`/context` 15 % or `/system` 15 %, with 1–2 s think time. Thresholds: errors < 1 %,
`/queue` and `/dma` p95 < 800 ms, checks > 99 %. The intel-down run also requires > 95 % of queue
answers to come from the fallback ranker.

| Run | Load | Requests | Throughput | Errors | All p50 / p95 / p99 | `/queue` p50 / p95 / p99 | `/dma` p95 | Queue from fallback | Thresholds |
|---|---|---|---|---|---|---|---|---|---|
| Steady | 20 users, 1m 25s | 1,923 | 22.4 req/s | **0 %** | 9 / 20 / 36 ms | 9 / **15** / 24 ms | 24 ms | 0 % | all pass |
| Peak | ramp 20 → 50 users, 3m 20s | 6,971 | 34.7 req/s | **0 %** | 12 / 624 / 2306 ms | 10 / **621** / 2581 ms | 652 ms | 0 % | all pass |
| **Intel stopped** | 20 users, 1m 25s | 1,839 | 19.1 req/s | **0 %** | 7 / 33 / 105 ms | 6 / **20** / 66 ms | 43 ms | **100 %** | all pass |

Files: `ops/results/k6-compose-steady20-summary.json`, `k6-compose-peak50-summary.json`,
`k6-compose-fallback20-summary.json`.

**What the numbers say:**
* **A normal shift is fast.** At 20 operators every request is answered in 20 ms at p95.
* **The 50-user peak holds** with no errors; p95 rises to about 0.6 s because one API worker is
  close to saturated at ~35 req/s. The p99 (2.3–2.6 s) is the queueing tail at the top of the ramp.
* **Intel down: the fallback ranker answers every queue request,** as fast as intel does, and nothing
  fails. Every item it returns is `review_required`. On the dashboard, "Queue responses by source"
  switches to `fallback`; the `IntelDown` (after 15 s) and `QueueServedByFallback` rules cover this case.

**What we fixed to get here** (first compose run, same scripts and machine, before the fixes):

| Run | Before: `/queue` p95, throughput | After |
|---|---|---|
| Steady, 20 users | 184 ms, 20.2 req/s | 15 ms, 22.4 req/s |
| Peak, 20 → 50 users | 14.0 s, 7.5 req/s (thresholds FAIL) | 621 ms, 34.7 req/s (pass) |
| Intel stopped, 20 users | 3.2 s, 8.2 req/s (thresholds FAIL) | 20 ms, 19.1 req/s (pass) |

1. **`/context` was rebuilt and re-encoded on every request** (~1 s each: 5 s to build cold, 0.9 s in
   FastAPI's JSON encoder for 245 kB). At 50 users it used more CPU than one worker has, so
   throughput *fell* as load rose. It is now cached per data version and served as pre-encoded JSON
   (12–18 ms, byte-for-byte the same content).
2. **Intel-down retries stampeded.** With intel stopped, Docker takes ~6 s to fail the name lookup.
   When the fallback queue (kept 10 s) or the intel health check (kept 3 s) expired, every request
   arriving in those 6 s called intel too and waited, which tied up all the server's threads
   (80 failed intel calls in 94 s instead of ~10). Now one request retries, and the others keep the
   fallback queue or the last known health meanwhile. Tests:
   `test_expired_fallback_retries_intel_once_under_concurrency`,
   `test_slow_intel_health_probe_does_not_block_other_requests`.
3. **Why stopping intel alone showed 0 % fallback earlier:** the API keeps serving the last intel
   queue while the data hasn't changed (it is still correct). `make load-fallback` stops intel *and*
   replays B + C, so the queue must be rebuilt without intel.

**Next steps, not done:** more uvicorn workers would raise the peak ceiling, but the metrics are kept
in-process, so `/metrics` would then show only one worker. That needs a multiprocess metrics
collector first.

### Earlier: team laptop, no Docker (SQLite)

Measured on 2026-12-04 on the team laptop (Windows 11, Python 3.14), **no Docker**: one uvicorn
worker per service and the SQLite fallback database, **before the fixes above**. Kept for the record.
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
* Since then `/context` is cached and the intel health lookup no longer stampedes (see the compose
  section above).
* With intel down, the first `/queue` waits for the 3 s `INTEL_TIMEOUT` before the fallback ranker
  answers (measured 4.3 s in a TestClient run). Lower `INTEL_TIMEOUT` if the fallback must answer faster.
