---
name: "midnight-glow-ui"
description: "Use when styling a dashboard or app UI in the dark navy 'midnight glow' look: rounded app frame, circular icon buttons, pill controls, blue glow highlights, hatched data textures."
---

# Midnight Glow UI

A visual style for dark dashboards: deep navy surfaces, soft electric-blue light coming from behind the selected thing, round icon buttons, pill-shaped controls, and diagonal hatching as the signature data texture. Calm, premium, low-noise.

This skill covers **look and feel only**. When a project has a functional UI skill (e.g. `water-ops-frontend`), that skill decides layout, content, status meaning and wording; this one decides how it looks. If they conflict, the functional skill wins (see §9).

## 1. Principles

1. **Light marks focus.** The page is dark and quiet. Only the selected or most important element receives blue glow. One glowing element per region, max two on screen.
2. **Contrast does the emphasis, not size.** Body copy is muted grey-blue; the key words in a sentence switch to white ("Going to the company and **planning meetings** for the week ahead"). Use this instead of bold walls.
3. **Everything round.** Icon actions are circles, controls are pills, cards are large-radius rectangles, the whole app sits in one rounded frame. No sharp corners anywhere.
4. **Hatching is data texture.** Diagonal stripes fill progress bars and chart areas; the highlighted value turns from dim stripes to bright stripes. Flat solid fills are reserved for icons and buttons.
5. **Expand to select.** In a list, the selected row grows to reveal detail (icon tile, chips, progress) and gains the glow; other rows stay compact.
6. **Layered depth without shadows.** Depth comes from three navy tones + a hairline 8% white border + glow, not drop shadows.
7. **Generous air.** 24–32px padding in cards, 16px gaps between cards. Density comes from small type (11–14px), not from cramming.

## 2. Layout

```
┌─ AppFrame (radius 32, sits on --page-bg) ─────────────────────────────────────┐
│ Sidebar 220–240 │ TopBar: breadcrumbs · date pill        avatar-stack pill ○ ○ ◯ │
│ logo          │ PageTitle (gradient + white) + subtitle                       │
│ ◎ Dashboard   │ FilterPills … [⚙]                     [New task] │ RightRail │
│ ○ Tasks       │ ┌ ListCard ───────────────────────────────┐ │ 320–360   │
│ ○ Messages    │ │ compact row                            │ │ GlowCard  │
│ ○ Activity    │ │ EXPANDED selected row (glow)           │ │ Card      │
│ …             │ │ compact row                            │ │ ChartCard │
│ ○ Settings    │ └────────────────────────────────────────┘ │           │
│ ○ Log out     │                                                   │           │
└───────────────┴─────────────────────────────────────────────────────────────┘
```

- Sidebar is one tone lighter than the main area; nav = circular icon + label, utilities (Settings, Log out) pinned to the bottom.
- Main column holds the primary list/work surface; right rail holds 2–4 stacked summary cards.
- On real products use a solid `--page-bg` with a faint radial gradient behind the frame. A photo background (starry sky, landscape) is for showcase shots only.
- Below 1280px the right rail moves under the main column; below 768px the sidebar collapses to an icon rail, then to a bottom bar.

## 3. Tokens

```css
:root {
  --page-bg: #070B1A;
  --frame: #0D1330;          /* main area */
  --sidebar: #121939;
  --card: #141B3C;           /* cards */
  --card-2: #1A2350;         /* inputs, icon buttons, pills */
  --hairline: rgba(255,255,255,.08);
  --hairline-strong: rgba(255,255,255,.16);

  --text: #F2F5FF;
  --text-muted: #8D97B8;
  --text-faint: #5B648A;

  --accent: #3D63FF;
  --accent-2: #6F8BFF;
  --accent-soft: rgba(61,99,255,.16);
  --glow: rgba(61,99,255,.55);
  --grad-accent: linear-gradient(135deg, #2B4BFF 0%, #6F8BFF 100%);
  --grad-title: linear-gradient(90deg, #4C6BFF 0%, #8EA4FF 100%);

  --ok: #22C55E; --warn: #F5B544; --danger: #FF5470; /* dots & small badges only */

  --r-frame: 32px; --r-card: 22px; --r-tile: 14px; --r-pill: 999px;
  --font: "Plus Jakarta Sans", "General Sans", "Inter", system-ui, sans-serif;
}
```

Type scale: 11 (meta, chart axes) · 12 (chips, pill labels) · 13 (body) · 15–16 (card titles, weight 500) · 18 (rail card titles) · 36–40 (page title, weight 400–500, tight letter-spacing -0.02em). Times and numbers: tabular figures, often in `--accent-2`.

## 4. Signature recipes

**Glow card / selected row** — light comes from below and from one corner:
```css
.glow {
  background:
    radial-gradient(120% 90% at 20% 110%, var(--glow) 0%, transparent 55%),
    radial-gradient(80% 70% at 90% 110%, rgba(111,139,255,.35) 0%, transparent 60%),
    var(--card-2);
  border: 1px solid var(--hairline-strong);
}
```
For a rail card with a "sky" header, put the radial at the top instead (`at 50% -20%`).

**Hatched fill** (progress, chart bars):
```css
.hatch      { background: repeating-linear-gradient(-55deg, rgba(255,255,255,.18) 0 3px, transparent 3px 8px); }
.hatch--hot { background: repeating-linear-gradient(-55deg, #fff 0 3px, transparent 3px 8px), var(--accent-soft); }
```
Progress bar = track `--card-2`, fill `.hatch` tinted with `--accent-2`, value label in a separate small rounded tile at the end ("70%").

**Gradient title**: first words `background: var(--grad-title); -webkit-background-clip: text; color: transparent;`, remaining words `--text`.

**Primary pill button with glow**: dark fill (`--frame`), 1px `--accent` border, text `--accent-2`, `box-shadow: 0 0 24px var(--glow)`. Hover: glow intensifies; never a flat bright blue slab.

**Gradient action chip**: small pill with `--grad-accent` fill and a white arrow icon, attached to the end of a dark pill ("Get the report ↗").

**Active nav icon**: 40px circle filled with `--grad-accent` + inner highlight `inset 0 1px 0 rgba(255,255,255,.35)` + `0 0 18px var(--glow)`.

## 5. Components

- **IconButton** — 40px circle, `--card-2`, hairline border, 18px icon. Notification dot: 6px `--accent` circle top-right.
- **Pill / FilterPill** — 36px tall, `--card-2`, label + chevron; optional leading status dot (8px). A square-ish round filter-settings icon button follows the pill row.
- **AvatarStack** — overlapping 28px avatars with 2px `--card` ring, then `+4 People` in muted text; in the top bar, wrapped in a pill with a round `+` and "Add member".
- **Breadcrumbs** — muted icon + label, `/` separators, the current item white; date as a pill with calendar icon and chevron.
- **ListCard** — one container (`--card`, radius 22) holding rows separated by hairlines. Row: meta line (ring icon + "Today" in accent, 11px), title 15px, description where the label "Description:" is white and the content muted, footer with clock icon + time range in accent and avatar stack right. Actions: 2–3 IconButtons top-right.
- **ExpandedRow** — selected row with `.glow`, bleeds to the container edges, adds a 56px brand-colour icon tile, participant chips, progress bar.
- **Chip** — 24px tall pill, `--accent-soft` fill, `--accent-2` text.
- **NoteCard** — sky-glow header, round edit button, quote with 2px accent left rule, emphasised words white, footer meta + inline action pill (✓ "I'm going" · ✕ · ↻).
- **EmptyState** — stacked translucent skeleton cards as the illustration, one muted sentence, supported-format icons in circles, one action pill.
- **ChartCard** — title + muted subline, hatched bars/area, the active period bright-hatched with a value bubble (accent pill, white text) and the axis label white; other labels `--text-faint`.

## 6. Motion

- 180–240ms ease-out on hover/selection; row expansion animates height + glow fade-in (300ms).
- Glow may breathe very subtly (opacity 0.85→1, 3s) only on the single primary CTA; never on data.
- Respect `prefers-reduced-motion`: no breathing, instant expand.

## 7. Accessibility guardrails

- `--text-muted` on `--card` must stay ≥ 4.5:1 for body copy; use `--text-faint` only for axis ticks and disabled text.
- Glow is never the only selection cue: selected rows also get the hairline-strong border and `aria-selected`.
- Icon buttons need `aria-label` and a tooltip; status dots always have a text label nearby.
- Visible focus ring: 2px `--accent-2` outline with 2px offset (glow alone is not a focus state).

## 8. Don't

- Bright blue filled panels or large gradient areas — gradient stays inside small elements and glows.
- More than two glowing elements on one screen.
- Drop shadows, pure black, pure #000 text backgrounds, sharp corners.
- Bold-everything; use the white-word emphasis instead.
- Emoji in production UI (the reference uses them decoratively; replace with icons).
- Photo backgrounds behind dense working screens.

## 9. Pairing with a functional skill (e.g. water-ops-frontend)

- Layout, components, status/priority colours, confidence display and wording come from the functional skill; map this style onto them: queue = ListCard, selected case = ExpandedRow with glow, KPI tiles and insight panels = rail cards, filters = FilterPills, case actions = IconButtons + pills.
- **Hatching conflict:** if the functional skill uses hatching to mean low confidence or stale data, keep hatching for that meaning only and render progress/chart fills solid with `--accent-2` instead.
- Priority and feed-state colours from the functional skill override `--ok/--warn/--danger`.
- Glow goes to the selected case or the top-ranked item, never to an item whose data is stale or review-required.
- Maps sit inside a radius-22 card on `--card`, with a dark low-saturation basemap; overlays use `--card-2` at 85% opacity.

## 10. Checklist

- [ ] Three navy tones + hairlines create the depth; no drop shadows
- [ ] Exactly one primary glow per region
- [ ] All controls are pills or circles; cards radius 22, frame 32
- [ ] Key words emphasised by white-on-muted, not bold
- [ ] Data fills use hatching (unless overridden by §9)
- [ ] Contrast and focus rules in §7 pass