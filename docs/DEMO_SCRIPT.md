# Demo script

A 7-minute walkthrough for the judges on the live site, **https://sylvan.daftar-e.com**. Each step
says what to click, what the screen shows, and what to say. The numbers below were checked on the
live site on 2026-12-04 (fusion-1.2, hydraulic-1.5, ranker-1.2).

The judges pick scenario B or C. Both are here; if scores are tied they may ask for B and C together.

## Before the demo (2 minutes)

1. Reset to the baseline (the site is public, so someone may have left a scenario on):
   ```
   curl -X POST https://sylvan.daftar-e.com/api/v1/replay -H 'Content-Type: application/json' -d '{"scenarios":[]}'
   ```
   or **Replay → Baseline** in the top bar.
2. Open three tabs: the UI, `/grafana/` and `/api/v1/queue` (raw JSON, to show it is not a mock).
3. For the intel-down step, have a terminal with SSH to the server open in `/opt/nrw`.
4. Check the top bar: feed chips green, Replay shows "Baseline", "Acting as" is the coordinator.

## 1. The problem and the platform (30 s)

> "A control room has more alarms than crews. Meter, pressure and complaint data are each unreliable
> in their own way. The platform reads all of them per DMA, runs four analysis roles, fuses them with
> a written policy, and gives a ranked queue that says how sure it is. It suggests; people decide.
> Nothing is dispatched automatically."

Show the architecture picture in `docs/ARCHITECTURE.md` section 2 if a screen is free.

## 2. Baseline queue (1 min)

**Priority queue** screen. Expected order:

| Rank | DMA | Band | Confidence | Next step | Note |
|---|---|---|---|---|---|
| 1 | DMA-MDP-007 | P1 | high 0.85 | acoustic survey (verify) | night flow well above its own baseline |
| 2 | DMA-GUL-014 | P1 | high 0.85 | acoustic survey (verify) | F6: all three roles agree |
| 3 | DMA-DHN-003 | P3 | high 0.85 | monitor | |
| 4 | DMA-JTR-002 | P3 | low 0.40 | monitor, **review** | F7: old work order, no meter or pressure support |

Click **Why this rank** on DMA-MDP-007:

* **Why**: the factor bars (likelihood, consequence, urgency, confidence) and the role contributions.
  Point at the three roles by name: *temporal / NRW*, *hydraulic stress*, *citizen reports*, plus the
  *advisory model check* (LightGBM, with its top drivers).
* **Evidence**: every line has its source (metric day, pressure event, work order, report).
* **Alert**: English and Bangla text, built from templates; each number is linked to its field.

> "Two risk patterns with evidence: a night-flow leak signature in MDP and GUL, and an unsupported work
> order in JTR that the system refuses to trust: low confidence and verify first."

## 3a. Scenario B: report flood (1.5 min)

**Replay → Report flood** (about 2 s on the server).

* DMA-DHN-003 moves from P3 to **P2**, rank 3, confidence **medium 0.53**, **review required**.
* Next step is **call back reporters**, not a crew.
* Rule **F1** fires: reports are high, but night flow and pressure are flat ("meters do not show it yet").
* Open **Evidence**: "10 reports → 6 distinct messages → incidents". Copies are counted once and social
  media counts half. The Bangla and English reports about Dhanmondi 27 are matched to the DMA by landmark.
* MDP and GUL stay above it.

> "A viral post is not the truth. Reports alone can raise suspicion only so far (weight 0.40),
> so DHN goes up but stays below the DMAs where the meters agree, and it needs a person to check first."

## 3b. Scenario C: stale and offline pressure (1.5 min)

**Replay → Stale pressure**. The feed chips turn amber/red, the ingest status is "degraded".

* DMA-MDP-007: still rank 1, but confidence drops to **low 0.44**, **review**. Rule **F5**: its pressure
  sensor is offline, so the hydraulic role is missing and named.
* DMA-GUL-014: confidence **medium 0.49**, **review**. Rule **F4**: its feed is stale since 14:32, so
  pressure is frozen at the last live value and the card says so.
* DMA-DHN-003 and the others are **not affected**: degraded mode is per DMA.

> "The rank stays because the meter evidence is still there, but the platform admits what it doesn't
> know: lower confidence, a caveat naming the gap, and a human review before anyone is sent."

Then **Feeds and roles → Recover feeds**: the sensors are live again and the ingest status is "ok".
Confidence comes back to **0.60, not 0.85**: the metric rows of that window are still flagged stale
until fresh readings arrive, so the system does not jump back to full certainty.

**B and C together**: Replay menu, or `{"scenarios":["b","c"]}`. Both effects appear at once (MDP F5,
GUL F4, DHN F1), all three need review.

## 4. Case workflow (1.5 min)

On DMA-GUL-014 (or DHN after scenario B):

1. **Open case**. Because it needs review, **Assign is refused** until the review box is ticked
   (the API answers 409; the button is disabled). Tick review.
2. **Assign** a suggested crew. Only crews on shift and free are offered.
3. Switch **Acting as → Crew / leak detection lead**. Open **My jobs**: the case is there.
   **Acknowledge**, then **Start**.
4. Add a note, then **Close** with a resolution code (or **Escalate**, which needs a note).
5. The **Case** tab shows the audit trail: who, what, from which status to which, when.
   `GET /api/v1/audit.csv` exports it.

> "Every step has an owner and a visible status, every change is in an append-only audit, and nothing
> moves without a person."

## 5. Resilience (1 min)

Pick one or two:

* **One role down** (from the UI): **Feeds and roles → Role health**, switch *citizen reports* off.
  The queue re-ranks, items show "reports missing", confidence × 0.7, review required (F5). Switch it on again.
* **Intel service down** (terminal on the server):
  ```
  docker compose -f docker-compose.prod.yml stop intel
  ```
  Then **Replay → Baseline** (the data must change; while it hasn't, the last intel queue is still
  correct and is kept). The queue now comes from the **fallback ranker**: Role health shows
  "down · fallback", every item needs review, and Grafana's **IntelDown** and
  **QueueServedByFallback** alerts fire. Then `docker compose -f docker-compose.prod.yml start intel`.
* **Bad data**: upload `Data_Pack/Data_Pack/samples/invalid_ingest.csv`:
  ```
  curl -F file=@Data_Pack/Data_Pack/samples/invalid_ingest.csv https://sylvan.daftar-e.com/api/v1/ingest/metrics
  ```
  Each bad row comes back with its reason; nothing from it is merged; `/api/v1/ingest/rejects` lists them.

## 6. Observability and load (30 s)

`/grafana/`: dashboards **NRW Command Platform** and **NRW queue, cases and feeds**: request latency
per route, queue source (intel or fallback), fusion rules fired, roles up, ingest accepted and
rejected, case transitions, feed staleness per DMA. The demo you just did shows up there.

Load test: `docs/OBSERVABILITY.md` (k6, 20 → 50 operators, and a run with intel stopped), with the
measured p50 / p95 and error rates.

## 7. Close (15 s)

> "Three roles plus an advisory model, one written fusion policy, a ranked queue with its reasons
> and confidence, a case flow with an audit trail, and safe behaviour when data or services fail.
> It helps the coordinator choose the next crew, and it never pretends to be sure when it isn't."

## After the demo

Reset to the baseline (step 0) and make sure intel is running:
`docker compose -f docker-compose.prod.yml ps` on the server.

## If something goes wrong

| Symptom | Fix |
|---|---|
| UI shows "Offline snapshot" | The API is not reachable. Click **Connect**; check `https://sylvan.daftar-e.com/ready` |
| Replay takes more than 10 s | The server is busy; it shows progress. Wait, or use the curl command |
| Queue looks odd | Someone replayed something. Reset to the baseline |
| Fallback stays after starting intel | Wait 10 s (intel is retried after that), or replay once |
| Local instead of live | `docker compose up --build -d`, UI on http://localhost:8080, same steps with `docker compose stop intel` |
