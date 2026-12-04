# Operator UI

Control-room app for the NRW / leak prioritization platform: ranked queue, DMA map,
evidence and case workflow. It follows `skills/Water ops frontend-v1`. Fonts and GeoJSON are
bundled; only the street basemap comes from the network, and the app works without it.

```bash
cd ui
npm install
npm run dev        # http://localhost:5173
npm run build      # type-check + production build in ui/dist
```

## Data

The UI talks to the live backend (see `docs/UI_WIRING.md` for every endpoint):

```bash
docker compose up --build -d     # backend on :8000 (wait for: curl localhost:8000/ready)
cd ui && npm run dev             # http://localhost:5173, /api is proxied to :8000
API_URL=http://otherhost:8000 npm run dev   # backend somewhere else
```

* **Live** (pill "API live" in the top bar): queue, context, cases and audit come from the API and refresh
  every 10 s. The Replay menu calls `POST /replay` (fresh baseline + the scenario; cases start over, about
  20 s in Docker). Case actions are server transitions: the review gate and crew checks are enforced there,
  and refusals show as a toast. Feeds and roles switches a role off in the intel service for real; for the
  intel-down demo run `docker compose stop intel` and then replay a scenario: the queue shows the
  fallback ranker banner. (Stopping intel alone keeps the last intel queue on screen until the data changes.)
* **Snapshot** (pill "Snapshot"): when the API cannot be reached, the screens use the bundled files in
  `ui/mock/` and cases stay in `localStorage`, so the demo still runs offline. Click the pill to reconnect.
  Force it with `VITE_DATA=snapshot npm run dev`.
* `npm run mock` (`scripts/export_mock.py`) refreshes the snapshot files from the generated data.

Code: `src/api.ts` (HTTP client, backend → UI shapes), `src/store.ts` (live/snapshot, polling, replay,
case actions), `src/data.ts` (pure helpers + snapshot loader).

**Theme**: dark ("midnight") or light ("daylight"), toggled with the sun/moon button, remembered per browser,
defaulting to the OS setting. Both palettes are CSS variables in `src/styles.css`; the map repaints from them.

**Sim time**: the top-bar clock ("SIM 1 Dec 18:00 UTC · 00:00 Dhaka") is the backend's simulated `sim_now`, not
the wall clock. The data pack is a fixed recording, so "now" sits at its end and every age (feed staleness, SLA,
evidence decay) is measured from it. In live mode the **1h** button calls `POST /clock` to move it forward an
hour (feeds age, the queue re-ranks); replaying a scenario sets it back.

**Basemap**: OpenStreetMap standard raster tiles (`tile.openstreetmap.org`, no API key, attribution shown
bottom-right), greyed in light mode and inverted in dark mode so the DMA markers stay the focus. If tiles
fail (3 errors or nothing within 8 s) the map falls back to the plain background and says "street map
offline". `VITE_BASEMAP=off npm run dev` disables tiles entirely (fully offline demo). The DMA polygons are
synthetic areas placed over real Dhaka coordinates. CARTO basemaps were tried but now require an API key.

## Design

Look and feel: `skills/Midnight glow ui-v1` (dark navy frame, pills, round icon buttons, one glow).
Content, status colours and wording: `skills/Water ops frontend-v1`.

* **Views** in the sidebar: Priority queue · Map · Cases · Alerts · Feeds and roles. One job per view.
* **Role views.** "Acting as" changes where you land, not what you may see:
  coordinator → Priority queue (assign); crew lead → **My jobs** (cases owned by `crew_lead_night`,
  one-click Acknowledge / Start, close with resolution); NRW analyst → **Signal review** (conflicts,
  billing artifacts, stale data, low confidence; Evidence first, document findings). All views stay reachable.
* **Priority queue**: the subtitle carries the headline figures (DMAs needing a decision, free crews,
  estimated loss band). One list card; only the selected row expands. "Monitor only" DMAs fold away.
  The right rail shows the selected DMA on the map, its trend against the 28-day band, and signal agreement.
* **Glow** marks the selected row only when its data is live and it does not need review.
  Hatching means low confidence or stale data and nothing else; data bars are solid.
* **Details** open in one drawer with four tabs: Why · Evidence · Alert (EN/বাংলা) · Case (actions + audit).
* **Replay** scenario and the UTC/Dhaka time sit as pills in the top bar.

## What to show in the demo

* **Scenario C** (default): pressure stale in GUL-014 and offline in MDP-007. Degraded banner,
  amber feed chips, dashed DMA outlines, frozen "as of" stamps, lowered confidence, review gate.
* **Scenario B**: DHN-003 report flood with flat metrics. Report funnel on the map
  (raw → distinct → incidents), "signals disagree" note, next step "call back reporters".
* **Case flow**: open a case (Enter), tick the review box, Assign (A). Switch "Acting as" to crew lead:
  the app lands on My jobs; Acknowledge and Start from the row, close with a resolution code.
  Switch to analyst for Signal review. Export the audit as CSV.
* **Scenario E**: WO-8831 closes in the audit with its owner kept; GUL-014 drops to P3.
* **Resilience**: Feeds and roles view (or the feed pill in the top bar). Switch a role off (live: re-ranked by the
  intel service) to show the gap and the review gate; `docker compose stop intel` shows the fallback ranker banner.
  Stop the backend entirely and reload: the UI falls back to the offline snapshot.

Keyboard: ↑/↓ queue, Enter case, A assign, E escalate, / search, Esc close.

Priority bands P1–P4 are UI bands over `rank_score` (≥ 0.5, ≥ 0.15, ≥ 0.03, below).
