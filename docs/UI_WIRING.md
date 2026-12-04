# Wiring the operator UI to the live backend

Right now the UI reads `ui/mock/`. Every mock has a live endpoint with the same shape, so only
`ui/src/data.ts` and `ui/src/cases.ts` need to change.

Start the stack with `docker compose up --build`. The API is on `http://localhost:8000` and CORS
already allows `http://localhost:5173` (Vite dev) and `:4173` (preview). To allow other origins,
set `CORS_ORIGINS="http://a,http://b"`. All paths below start with `/api/v1`.

## Mock → endpoint

| UI today | Live call | Notes |
|---|---|---|
| `getQueue(scenario)` from `mock/queue_*.json` | `GET /queue` | Same object as the mock, plus on each item: `priority_level` (P1–P4), `rank_change`, `case` (`{case_id, status, owner, crew_id, wo_id, reviewed}` or null), `owner`, `status`. Top level adds `source` (`"intel"` or `"fallback"`), `scenarios` (what is applied) and `intent_model` |
| Scenario picker (`setScenario`) | `POST /replay` `{"scenarios": ["b","c"]}` then `GET /queue` + `GET /context` | Starts over, seeds, and applies the list in order. Takes about 2 s. Baseline = `[]`, B+C = `["b","c"]`, holdout = `["h"]` |
| `mock/static/dma_master.json`, `dma_boundaries.geojson.json`, `critical_sites.json`, `crews.json`, `work_orders.json` | `GET /context` → `dma_master`, `dma_boundaries`, `critical_sites`, `crews`, `work_orders` | Same field names as the mock files. `work_orders` = real orders only, with their **current** status (E's closure shows). `crews` includes generated crews; keep the `source === "original"` filter if you want only the Data_Pack crews |
| `metrics_history.json` + `metrics_overlays.json` | `GET /context` → `metrics_history` (60 days per DMA) and `point_checks` | The overlays are already merged in: once A, D, E or H are applied, their rows *are* the history. A flags-only overlay (scenario C) adds its flags and `flags_applied_at` to that day. `point_checks` = intraday rows such as B's 18:00 check |
| `feed_status_c.json` (used when `q.scenarios` has `"c"`) | `GET /context` → `feed_status.sensors` | Empty list means every feed is live |
| Per-DMA detail (built from static files) | `GET /dma/{dma_id}?days=60` | Queue item, daily series with `night_flow_band` [low, median, high] (28-day median ± 2 MAD), reports, pressure events, work orders, given critical sites + nearby count, feed sensors, cases with audit |
| Scenario C recovery | `POST /feeds/recover` | "Recover feeds" button on the System screen, shown while any feed is degraded |
| Feeds and roles: simulated role down | `GET /roles`, `POST /roles/{temporal\|hydraulic\|reports}/disable\|enable` | Real switch in intel; the next `GET /queue` shows `roles_missing` and lower confidence |
| Simulated "ranking model unavailable" | Stop the intel container (`docker compose stop intel`) | `GET /queue` then returns `source: "fallback"`, every item `review_required`, `mode: "verify_first"`. Show the fallback banner when `source === "fallback"` |
| (new) Reports model down | `POST /models/intent/unload\|load` | The reports role uses its keyword rules; `queue.intent_model.loaded` is false |
| `useCases` in `cases.ts` (localStorage) | see below | Cases live in Postgres with an append-only audit |

## Cases

| UI action | Live call |
|---|---|
| list / `byDma` | `GET /cases` (`?dma_id=`, `?status=`) |
| `open(dma, actor)` | `POST /cases` `{dma_id, actor, note}`. 409 when the DMA already has an open case |
| `ackReview` | `POST /cases/{id}/review` `{actor, note}` |
| `assign(id, actor, crewId, ownerRole)` | `POST /cases/{id}/transition` `{action: "assign", actor, owner_role, crew_id}`. 409 if the review is not ticked (when `review_required`), or the crew is not on shift or not available |
| `acknowledge` / `start` / `escalate` | same endpoint, `action` = `acknowledge` / `start` / `escalate`. Acknowledge works from `new` (coordinator) and `assigned` (crew lead accepts). Start needs an owner |
| `close(id, actor, code, note)` | `action: "close"`, `resolution_code` one of `leak_repaired`, `no_leak_found`, `billing_corrected`, `duplicate`, `false_alarm`, `monitoring_only`, `other` |
| `note` | `action: "note"`, `note` text (status stays) |
| timeline | `GET /cases/{id}` → `audit[]` |
| `exportCsv` | `GET /audit.csv` (optional `?case_id=`) |
| `applyScenarioE` | not needed: `POST /replay {"scenarios":["e"]}` closes the WO-8831 case on the server (actor `replay`) |
| `reset` | `POST /replay {"scenarios": []}` |

Server case fields → UI `Case`:

| Server | UI |
|---|---|
| `case_id` | `id` |
| `reviewed` | `review_acknowledged` |
| `resolution_code` | `resolution` |
| `audit[]` `{ts, actor, action, from_status, to_status, note}` | `timeline[]` `{ts, actor, action, from, to, note}` |

`dma_id`, `wo_id`, `status`, `owner_role` and `crew_id` keep the same names. Errors come back as
`{"detail": "..."}` with 400, 404 or 409; show the detail text as it is.

## Priority bands

The backend `priority_level` now uses the UI's bands: P1 ≥ 0.5, P2 ≥ 0.15, P3 ≥ 0.03, P4 below.
`tierOf()` and `priority_level` therefore agree.

## New fields from the reports role (optional to show)

- `reports_needing_review` (top level of `GET /queue`): report ids that a person should check
  (unclear place, a hint that disagrees with the text, unsure intent).
- Item `evidence` includes a line such as "2 other reports not about water supply, not counted"
  when there are any.
- `intent_model.loaded` (top level): false means the reports role is running on keyword rules.

## Keeping the mock mode

Suggested: `VITE_API=http://localhost:8000` turns on live mode, and leaving it unset keeps the
bundled mocks. That way the demo still works offline if Docker is not running.
