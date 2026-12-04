# Operator UI (mock data)

Control-room app for the NRW / leak prioritization platform: ranked queue, DMA map,
evidence and case workflow. It follows `skills/Water ops frontend-v1` and runs fully
offline (bundled fonts, GeoJSON and a tile-free map style).

```bash
cd ui
npm install
npm run dev        # http://localhost:5173
npm run build      # type-check + production build in ui/dist
```

## Data

The API is mocked. Everything the screens read is in `ui/mock/`:

| File | What |
|---|---|
| `queue_<scenario>.json` | `/queue` snapshots from the intel service: baseline, A, B, C, B+C, D, E, H (holdout) |
| `static/*.json` | context exported by `python ui/scripts/export_mock.py` (`npm run mock`): DMA polygons, critical sites, crews, original work orders, 60-day metric history, scenario overlays, scenario C feed status, scenario E work-order update |

`src/data.ts` is the only module that touches mock files, so switching to the live API
means replacing `getQueue()` and the static imports with fetches. Cases are kept in
`localStorage` by `src/cases.ts` (mock of the case service, with an audit timeline and CSV export).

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
* **Resilience**: Feeds and roles view (or the feed pill in the top bar). Toggle a role or the ranking model down
  (UI simulation) to show the gap, the fallback ranker banner and review on every item.

Keyboard: ↑/↓ queue, Enter case, A assign, E escalate, / search, Esc close.

Priority bands P1–P4 are UI bands over `rank_score` (≥ 0.5, ≥ 0.15, ≥ 0.03, below).
