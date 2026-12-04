---
name: "water-ops-frontend"
description: "Use when building or reviewing the operator UI of the NRW / leak prioritization command platform: layout, tokens, components, map, queue, case workflow, and honest-uncertainty display."
---

# Water Ops Command UI

Design system for the control-room app of the Water Loss & Leak Prioritization platform (NeuraHack 2026). Users: control-room coordinator (ranks, confidence, assigns), crew lead (why here, where, update status), NRW analyst (validate, mark false positives). The UI must make one decision easy: **which crew goes where next, with what evidence, and how sure are we**.

Follow this file for every screen. When a rule here conflicts with a generic design habit, this file wins.

## 1. Core principles

1. **Map-centred ops layout.** Queue on the left, map in the centre, evidence/insights on the right, replay timeline at the bottom, feed health across the top. The operator never leaves this screen for core work; detail opens in drawers, not new pages.
2. **Every number carries context.** Value + unit + comparison + time. `+18% vs 28d baseline · as of 14:32 UTC`. Never a bare number. KPI tiles always have a one-line context under the figure ("38 · across 6 DMAs").
3. **Honesty beats polish.** Stale, missing or conflicting data is visually *weaker*, never hidden. Low confidence must look low (see §5). No decorative gauges or glows that imply certainty.
4. **Status is text + icon + colour.** Never colour alone. Every status pill has a label; every priority has a rank number.
5. **Glass only over imagery.** Translucent panels are allowed only when floating over the map. Dense data (queue, tables, evidence) sits on solid surfaces with ≥4.5:1 text contrast.
6. **One accent per meaning.** A colour means one thing across the app (rose = P1/critical, never also "delete"). Brand blue is for interaction, not data.
7. **Calm density.** Control-room screens are watched for hours. Dark theme, muted surfaces, colour reserved for signal. Animate only state changes (new item, rank change, feed going stale), never ambient loops.
8. **Bilingual by default.** Every alert can switch EN ↔ বাংলা in place. Bangla text uses its own font and never truncates mid-conjunct.
9. **Human owns the decision.** Recommendations say "suggested next step", buttons say "Assign" / "Acknowledge", never "Dispatch automatically". `review_required` items cannot be one-click assigned without an acknowledgement.

## 2. Screen layout

```
┌ TopBar: logo · FeedHealthBar (SCADA ● live / Pressure ◐ stale 45m / Reports ● live / Models ● 4/4) · UTC + Dhaka clock · user ┐
├──────────────┬───────────────────────────────────────────┬──────────────────┤
│ KPI strip (4 tiles, spans full width under top bar)                         │
├──────────────┼───────────────────────────────────────────┼──────────────────┤
│ PriorityQueue│  MapCanvas                                │ InsightPanel     │
│ 360px        │  DMA polygons (choropleth by priority)    │ 380px            │
│ filter chips │  cluster markers, critical-site icons     │ selected DMA:    │
│ ranked cards │  floating LayerToolbar (left, glass)      │ evidence, factors│
│ (scroll)     │  ClusterPopover on click                  │ signal agreement │
│              │  Legend (bottom-right, glass)             │ sparklines       │
├──────────────┴───────────────────────────────────────────┴──────────────────┤
│ ReplayBar: scenario selector · ◀ ▶ · scrubber with event ticks · "as of"     │
└─────────────────────────────────────────────────────────────────────────────┘
CaseDrawer slides over InsightPanel (480px) when a case is opened.
```

- Breakpoints: ≥1440 full layout; 1024–1439 InsightPanel becomes a drawer; <1024 (crew lead on tablet/phone) shows a single-column queue → case view with bottom tab nav (Queue · Map · Cases · Alerts).
- The selected queue card and its DMA polygon are linked: hover one, highlight the other.

## 3. Design tokens

Define as CSS variables; light theme only swaps the surface/text tokens.

```css
:root {
  /* surfaces (dark control-room default) */
  --bg: #0A1220; --surface: #101A2C; --surface-2: #15223A; --surface-3: #1C2B47;
  --glass: rgba(16, 26, 44, 0.72); --glass-blur: 14px;
  --border: rgba(148, 163, 184, 0.16); --border-strong: rgba(148, 163, 184, 0.32);
  --text: #E6EDF7; --text-muted: #93A4C0; --text-faint: #64748B;

  /* interaction */
  --primary: #3B82F6; --primary-hover: #2563EB; --focus: #7DD3FC;

  /* priority (data meaning only) */
  --p1: #F43F5E; --p2: #F59E0B; --p3: #38BDF8; --p4: #64748B;

  /* confidence */
  --conf-high: #2DD4BF; --conf-med: #FBBF24; --conf-low: #94A3B8;

  /* case status */
  --st-new: #94A3B8; --st-assigned: #60A5FA; --st-ack: #A78BFA;
  --st-progress: #38BDF8; --st-escalated: #F97316; --st-closed: #34D399;

  /* feed health */
  --feed-live: #34D399; --feed-stale: #FBBF24; --feed-offline: #F43F5E;

  /* sequential scale for pressure / NRW intensity (perceptually ordered) */
  --seq-0: #2E1A6B; --seq-1: #5B3FA8; --seq-2: #8E5AC8; --seq-3: #C46BA8;
  --seq-4: #EE8A6B; --seq-5: #F9C74F;

  /* type */
  --font-ui: "Inter", system-ui, sans-serif;
  --font-bn: "Noto Sans Bengali", "Hind Siliguri", sans-serif;
  --font-mono: "JetBrains Mono", ui-monospace, monospace;

  /* shape & space */
  --r-sm: 6px; --r-md: 10px; --r-lg: 14px; --r-pill: 999px;
  --space: 4px; /* use multiples: 8 12 16 24 32 */
  --shadow-float: 0 8px 24px rgba(0,0,0,.35);
}
```

Type scale: 12 (meta) · 13 (body dense) · 14 (body) · 16 (card title) · 20 (panel title) · 32/40 (KPI figure, weight 600). All figures use `font-variant-numeric: tabular-nums`. IDs (DMA-GUL-014, WO-8831) use `--font-mono`. Apply `:lang(bn)` → `--font-bn` with line-height 1.6.

## 4. Components

Build these as reusable components; name them exactly so.

**FeedHealthBar** — chip per source: dot + name + state + age (`Pressure ◐ stale · 45m`). Stale/offline chips are clickable and filter the queue to affected DMAs. Global degraded state also shows a DegradedBanner.

**DegradedBanner** — full-width amber (stale) or rose (offline / model down) strip under the top bar: what failed, since when, what the system is doing about it ("Ranking uses fallback ranker · manual review required"). Never dismissible while the condition holds.

**KpiTile** — label (13, muted) · figure (32–40, tabular) · context line (13) · optional sparkline. Suggested set: Open cases · P1 awaiting assignment · Est. NRW at risk (kL/day band) · Crews available (e.g. 1 of 5).

**PriorityQueueCard** (the most important component)
```
┃ #2  DMA-GUL-014 · Mohammadpur Beribadh            [P1] [◐ Medium conf]
┃ Night-flow uplift + report cluster
┃ +18% vs 28d · 7 reports/6h (3 independent) · WO-8831 open 13d
┃ 🏥 clinic 400m · NRW 42–55 kL/day
┃ ⚠ Pressure feed stale 45m — rank frozen 14:32 UTC
┃ Next: Acoustic crew verify   [Assign ▾]  owner: — · status: New
```
- Left 4px accent bar in the priority colour; rank number always visible; rank delta arrow (▲2 / ▼1) after refresh.
- Caveat line appears only when relevant, in amber/rose, with the timestamp.
- `review_required` cards show a dashed border and a "Review" button instead of "Assign".
- Selected card: raised (`--surface-3`, `--shadow-float`), linked polygon highlighted.

**StatusPill** — rounded pill, tinted background (colour at 16% alpha), solid text colour, icon + label: New · Assigned · Acknowledged · In progress · Escalated · Closed · Review required.

**ConfidenceMeter** — 3-segment bar + label (High / Medium / Low) + numeric value on hover. Low or stale: segments use a diagonal hatch pattern and `--conf-low`. Tooltip lists *why* (e.g. "pressure feed stale; reports and metrics disagree").

**FactorBreakdown** — horizontal stacked bar of ranking factors with weights and contributions (Temporal anomaly · Hydraulic stress · Report credibility · Impact · SLA). Each segment labelled; click shows the factor's evidence. This is how "explicit ranking factors" is shown.

**SignalAgreementMatrix** — rows = intelligence roles (Temporal, Hydraulic, Reports, Impact), columns = score, confidence, status (ok / degraded / down). Agreement and conflict shown with ✓ / ≠ icons; a conflict row produces the fusion note ("Reports high, SCADA flat → verification first"). A down role shows "gap" in grey, not zero.

**EvidenceList** — each item: metric, value, baseline, source, observed_at. Links to the raw record. Text generated by templates/LLM must show a small "from fields: …" footnote or a "generic guidance" tag.

**BaselineSparkline** — 28–60 day line with a shaded baseline band (median ± MAD or forecast quantiles), event markers (billing batch ⓑ, heat ☀, leak onset ●, repair ✓). Stale segment drawn dashed after `last_live_at`.

**MapCanvas** — MapLibre GL. Layers: DMA polygons filled by priority (opacity 0.35, stroke 1.5px), DMA centroids for DMAs without geometry (dashed circle, labelled "approx. area"), report clusters (count bubble), critical sites (icon by type: clinic/hospital/school), active crews. Use a dark, low-saturation basemap; ship a fallback blank style + bundled GeoJSON so the map still works offline.

**LayerToolbar** — vertical floating glass toolbar on the map's left: layers, legend, recentre, toggle "show raw readings". Icons with tooltips.

**ClusterPopover** — on cluster click: "7 reports near Beribadh · 3 independent · 2 channels", mini list of report snippets, "Zoom in" and "Open cluster" actions. Duplicates are grouped, not counted twice.

**MapLegend** — bottom-right glass card: priority colours, sequential scale with min/max labels and units, icon key.

**ReplayBar** — scenario selector (A–E, Live), play/step controls, scrubber with ticks for ingest events, current replay time large and explicit ("Replay · 2025-12-01 18:00 UTC / 00:00 Dhaka"). In replay the whole app shows a thin violet top border and "REPLAY" badge so nobody mistakes it for live.

**CaseDrawer** — header (case id, DMA, rank, StatusPill, owner avatar + role), next-step card, actions (Assign · Acknowledge · Escalate · Close with resolution code), notes, and **CaseTimeline**: vertical audit list (actor, action, from→to status, timestamp, note). Export audit button. Closing requires a resolution code.

**BilingualAlertCard** — alert text with EN | বাংলা segmented toggle, evidence fields highlighted inline, copy button. Bangla numerals optional via setting.

**AlertFeed** — right-panel or bottom list of system events (feed stale, rank changed, case escalated) newest first, each with time and link.

**RoleHealthPanel** — for the demo of resilience: each role's status, last run, latency, version; toggle to simulate a role down (dev only).

## 5. Showing uncertainty and degraded data

| Condition | Visual treatment | Wording |
|---|---|---|
| Feed stale | amber chip, dashed sparkline tail, hatch on ConfidenceMeter, "as of" time | "Pressure feed delayed 45 min — confidence reduced" |
| Feed offline | rose chip, readings greyed, rank shows 🔒 frozen time | "No pressure data since 10:05 UTC" |
| Signals conflict | ≠ icon in matrix, card shows "Verify first" next step | "Reports rising while metrics are flat" |
| Artifact suspected | ⓑ marker, priority lowered with reason | "Pattern matches billing batch, not physical loss" |
| Role/model down | grey "gap" row, DegradedBanner, cards get review_required | "Hydraulic model unavailable — fallback ranking" |
| Low confidence | dashed card border, no one-click assign | "Needs human review" |

Never show a percentage with more precision than the evidence (use bands: "42–55 kL/day", not "48.73").

## 6. Wording rules

Use: suspected loss, unusual pattern, needs verification, suggested next step, estimated. Never use: theft, illegal, confirmed leak (unless a crew closed it with that resolution), fraud, auto-dispatch. Times: show UTC and Dhaka local (UTC+6) on anything time-critical.

## 7. Charts

- Line for time series, horizontal bars for factor/category comparison, small multiples for per-DMA trends. No pie, no 3D, no radial gauges except one optional compliance ring on the KPI strip.
- Axes labelled with units; gridlines at `--border`; series colours from priority/confidence tokens only when they carry that meaning, otherwise `--primary` and `--text-muted`.
- Read the `dataviz` skill before writing chart code if it is available.

## 8. Interaction & accessibility

- Keyboard: ↑/↓ moves through queue, Enter opens case, A assigns, E escalates, `/` focuses search.
- Focus ring 2px `--focus`. Hit targets ≥ 36px desktop, 44px touch.
- Text contrast ≥ 4.5:1 (check glass panels against the brightest map area).
- `prefers-reduced-motion`: disable rank-shuffle animations; use instant reorder + ▲▼ indicators.
- Loading: skeletons matching the card shape; errors inline in the panel that failed, with retry, never a blank screen.

## 9. Default stack

React + TypeScript + Vite, Tailwind with the tokens above mapped in `tailwind.config`, shadcn/ui primitives (Drawer, Popover, Tooltip, Tabs), MapLibre GL + bundled GeoJSON, Recharts or ECharts, lucide-react icons, Inter + Noto Sans Bengali self-hosted (no CDN dependency on demo day). Data via the platform API; poll or SSE for queue updates; show last-updated time on every panel.

## 10. Don't

- Hero banners, marketing headlines, stock photos inside the app.
- Neon glows, animated waves, decorative 3D globes.
- Glassmorphism on tables, queue or forms.
- A chatbot panel that is not bound to the selected case's evidence.
- Colour-only status, unlabeled numbers, numbers without time.
- Hiding a failed feed or model to keep the screen looking healthy.

## 11. Definition of done for any screen

- [ ] Ranked queue shows rank, priority, confidence, factors, owner, status, caveat
- [ ] Selecting a card links map + insight panel
- [ ] Evidence items have source and observed_at
- [ ] Stale/offline/role-down states visibly change the UI (test with scenario C)
- [ ] Report flood shows deduplicated/independent counts and "verify first" (test with scenario B)
- [ ] Case can go New → Assigned → Acknowledged → Closed/Escalated with audit entries
- [ ] EN/বাংলা toggle works and Bangla renders correctly
- [ ] Works offline (bundled fonts, GeoJSON, fallback map style)
- [ ] Keyboard navigation and contrast checks pass

## Reference: where these patterns come from

Derived from six reference designs: a translucent ocean-cleanup dashboard (KPI tiles with unit + label, heatmap card), a frosted research-station console (monitoring panels, connected side panels), a paper-texture task app (KPI tiles with context lines, left accent bars, distinct status pills), a list + map project explorer (filter chips, linked list/map, cluster count markers with popover, view toggle), a dark water-network map (floating layer toolbar, insights side panel with real-data toggle, pressure min/max with sequential scale, time scrubber), and a smart-water operations wall (left/right KPI columns around a central district map, alarm counts, notice feed, compliance rings). The decorative parts (hero art, 3D, glows, paper textures) were deliberately left out for a control-room context.