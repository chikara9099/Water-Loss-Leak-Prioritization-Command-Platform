# Load test report

NRW Command Platform: operator API under normal load, peak load, and with the intelligence service down.
Measured on 2026-12-04 with k6 against the full Docker Compose stack.

## Summary

| Question | Answer |
|---|---|
| Does a normal shift (20 operators) get fast answers? | **Yes.** `/queue` p95 **15 ms**, 0 % errors |
| Does it hold at an incident surge (50 operators)? | **Yes.** 0 % errors, `/queue` p95 **621 ms**, under the 800 ms target |
| Does it keep working with the intel service down? | **Yes.** **100 %** of queue answers come from the fallback ranker, `/queue` p95 **20 ms**, 0 % errors |
| Did every pass/fail threshold pass? | **Yes**, in all three runs |

Three runs, 10,733 requests, **0 failed requests, 0 failed checks** (16,098 checks).

## 1. What we tested and why

Operators in the control room keep the priority queue open and drill into DMAs. The load that
matters is many people reading at once, especially during an incident, when everyone opens the
queue together. So the test simulates operators, not batch traffic.

**Pass/fail thresholds** (set in [ops/k6/load.js](../ops/k6/load.js), never loosened to pass):

| Threshold | Target |
|---|---|
| Failed requests | < 1 % |
| `/queue` p95 latency | < 800 ms |
| `/dma/{id}` p95 latency | < 800 ms |
| k6 checks (status 200, queue not empty) | > 99 % pass |
| Intel-down run only: queue answers from the fallback ranker | > 95 % |

## 2. Method

**Tool:** k6 (`grafana/k6:0.53.0`), run as the `k6` service in the compose `load` profile, on the
same Docker network as the API.

**One virtual user = one operator.** Each iteration:

1. `GET /api/v1/queue` (every iteration)
2. Then one of these, chosen at random:

| Request | Share | What the operator is doing |
|---|---|---|
| `GET /api/v1/dma/{id}?days=60` | 50 % | Opens a DMA: 60-day series, evidence, explanation |
| `GET /api/v1/cases` | 20 % | Checks the case list |
| `GET /api/v1/context` | 15 % | Map and context layers |
| `GET /api/v1/system` | 15 % | Feeds and roles page |

3. Think time of 1–2 s.

The DMA ids come from the live queue at the start of the test, so the test opens real DMAs.

Writes (replay, ingest) are left out on purpose: a replay resets the data and would make the
numbers measure the reset, not the operators.

**Data state:** scenarios B (report flood) and C (stale/offline pressure feeds) were replayed
before every run. That is the busiest state in the data pack: the most reports, degraded feeds,
and confidence rules firing.

**Load profiles:**

| Profile | Shape | Duration |
|---|---|---|
| Steady | 0 → 20 users in 15 s, hold 20 for 1 min, ramp down | 1 min 25 s |
| Peak | 0 → 20 in 30 s, hold 1 min, 20 → 50 in 30 s, hold 50 for 1 min, ramp down | 3 min 20 s |
| Intel stopped | Steady profile, with the intel container stopped first | 1 min 25 s |

**Environment:** everything on one laptop: Intel i5-1135G7 (4 cores, 8 threads), 8 GB RAM, Linux.
Postgres 16, API and intel each with **one** uvicorn worker, plus Prometheus, Grafana and k6
itself. k6 competes with the services for the same CPU, so the results are a floor, not a ceiling.

## 3. Results

| Run | Requests | Throughput | Errors | All requests p50 / p95 / p99 | `/queue` p50 / p95 / p99 | `/dma` p50 / p95 | Queue from fallback | Thresholds |
|---|---|---|---|---|---|---|---|---|
| Steady, 20 users | 1,923 | 22.4 req/s | **0 %** | 9 / 20 / 36 ms | 9 / **15** / 24 ms | 13 / 24 ms | 0 % | **all pass** |
| Peak, 20 → 50 users | 6,971 | 34.7 req/s | **0 %** | 12 / 624 / 2,306 ms | 10 / **621** / 2,581 ms | 15 / 652 ms | 0 % | **all pass** |
| Intel stopped, 20 users | 1,839 | 19.1 req/s | **0 %** | 7 / 33 / 105 ms | 6 / **20** / 66 ms | 12 / 43 ms | **100 %** (919 of 919) | **all pass** |

**What the numbers say:**

* **A normal shift is fast.** At 20 operators, 95 % of all requests finish within 20 ms.
* **The surge holds.** At 50 operators nothing fails and the median stays at 10 ms. p95 rises to
  about 0.6 s because the single API worker is close to saturation at ~35 req/s; the p99
  (2.3–2.6 s) is the queueing tail at the top of the ramp.
* **Losing intel does not stop operators.** With the intel container stopped, every queue request
  is answered by the fallback ranker (night-flow rise × population), as fast as intel answers
  normally. Every fallback item is marked `review_required` with confidence capped at 0.30, so
  operators see that the ranking is degraded. On the Grafana dashboard, "Queue responses by
  source" switches to `fallback`, and the `IntelDown` and `QueueServedByFallback` alerts cover
  this case.

## 4. What the load test found, and what we fixed

The first compose run used the same scripts and machine. Two of three runs **failed** their thresholds:

| Run | Before | After |
|---|---|---|
| Steady, 20 users | `/queue` p95 184 ms, 20.2 req/s | 15 ms, 22.4 req/s |
| Peak, 20 → 50 users | `/queue` p95 14.0 s, 7.5 req/s, **FAIL** | 621 ms, 34.7 req/s, pass |
| Intel stopped, 20 users | `/queue` p95 3.2 s, 8.2 req/s, **FAIL** | 20 ms, 19.1 req/s, pass |

1. **`/context` was rebuilt on every request.** Each call took about 1 s (building the layers plus
   0.9 s of JSON encoding for 245 kB). At 50 users this used more CPU than one worker has, so
   throughput *fell* as load rose. It is now cached per data version and served pre-encoded
   (12–18 ms, same content byte for byte).
2. **With intel down, retries piled up.** Docker takes about 6 s to fail the lookup of a stopped
   container. Whenever the cached fallback queue or intel health check expired, every request in
   those 6 s retried intel and waited, which tied up all the server's threads (80 failed intel
   calls in 94 s instead of about 10). Now only one request retries; the others keep serving the
   fallback queue meanwhile. Regression tests:
   `test_expired_fallback_retries_intel_once_under_concurrency` and
   `test_slow_intel_health_probe_does_not_block_other_requests` in
   [backend/tests/test_queue_cases.py](../backend/tests/test_queue_cases.py).

## 5. Limits of this test

* **One machine, one worker per service.** The load generator shares the CPU. Real hardware or
  more workers would raise the peak ceiling. More workers need a multiprocess Prometheus collector
  first, otherwise `/metrics` would show only one worker; that is not done yet.
* **Read traffic only.** Replay and ingest are not load-tested (see Method).
* **Short runs.** The longest is 3 min 20 s. They show behaviour under a surge, not a soak over a
  full shift.
* **Tested locally, not on the live server.** The public demo is not load-tested, so other
  visitors are not affected.

## 6. Reproduce

Needs Docker with Compose. From the repository root:

```bash
cp .env.example .env
docker compose up --build -d
curl localhost:8000/ready          # wait for {"status":"ready"}

make load-compose     # replays B + C, then the steady and peak runs
make load-fallback    # stops intel, replays B + C, steady run, starts intel again
```

Each run prints a summary with PASS/FAIL per threshold and writes the full k6 summary JSON to
`ops/results/k6-<run>-summary.json`. Watch the run live on the Grafana dashboard
"NRW Command Platform" at http://localhost:3000.

Without Docker or k6, `python ops/loadtest.py` sends the same traffic mix from Python.

## 7. Raw results

| File | Run |
|---|---|
| [ops/results/k6-compose-steady20-summary.json](../ops/results/k6-compose-steady20-summary.json) | Steady, 20 users |
| [ops/results/k6-compose-peak50-summary.json](../ops/results/k6-compose-peak50-summary.json) | Peak, 20 → 50 users |
| [ops/results/k6-compose-fallback20-summary.json](../ops/results/k6-compose-fallback20-summary.json) | Intel stopped, 20 users |

Earlier runs on a Windows laptop without Docker (SQLite, before the fixes in section 4) are kept
for the record in [OBSERVABILITY.md](OBSERVABILITY.md#earlier-team-laptop-no-docker-sqlite).
