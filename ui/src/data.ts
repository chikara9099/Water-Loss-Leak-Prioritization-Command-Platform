import qBaseline from "../mock/queue_baseline.json";
import qA from "../mock/queue_a.json";
import qB from "../mock/queue_b.json";
import qC from "../mock/queue_c.json";
import qBC from "../mock/queue_b_c.json";
import qD from "../mock/queue_d.json";
import qE from "../mock/queue_e.json";
import qH from "../mock/queue_h.json";
import feedC from "../mock/static/feed_status_c.json";
import history from "../mock/static/metrics_history.json";
import overlays from "../mock/static/metrics_overlays.json";
import crewsRaw from "../mock/static/crews.json";
import workOrders from "../mock/static/work_orders.json";
import woUpdateE from "../mock/static/work_order_update_e.json";
import boundaries from "../mock/static/dma_boundaries.geojson.json";
import master from "../mock/static/dma_master.json";
import sitesRaw from "../mock/static/critical_sites.json";
import type { Band, Crew, Ctx, DmaRow, FeedChip, MetricPoint, Queue, QueueItem, Role, Sensor, Site } from "./types";

// ---------------------------------------------------------------- bundled snapshot
// Used when the backend cannot be reached: one queue per scenario, exported from the intel service.
const QUEUES: Record<string, Queue> = {
  baseline: qBaseline as unknown as Queue, a: qA as unknown as Queue, b: qB as unknown as Queue, c: qC as unknown as Queue,
  b_c: qBC as unknown as Queue, d: qD as unknown as Queue, e: qE as unknown as Queue, h: qH as unknown as Queue,
};
export const getSnapshotQueue = (scenario: string): Queue => normalizeQueue(structuredClone(QUEUES[scenario] ?? QUEUES.baseline));
export const originalWorkOrders = workOrders as Array<Record<string, string | number>>;
export const workOrderUpdateE = woUpdateE as Record<string, string>;
export const ROLES: Role[] = ["temporal", "hydraulic", "reports"];

/** Only the Data_Pack crews are offered for assignment; generated crews are history filler */
export const originalCrews = (all: Crew[]) => all.filter((c) => !c.source || c.source === "original");

/** context for a snapshot queue: scenario overlays merged into the history, scenario C feed status */
export function snapshotCtx(q: Queue): Ctx {
  const byKey = new Map<string, MetricPoint>();
  for (const p of history as MetricPoint[]) byKey.set(`${p.dma_id}|${p.day}`, p);
  for (const p of overlays as MetricPoint[]) if (q.scenarios.includes(p.scenario ?? "")) byKey.set(`${p.dma_id}|${p.day}`, p);
  return {
    dma_master: master as unknown as DmaRow[],
    dma_boundaries: boundaries as GeoJSON.FeatureCollection,
    critical_sites: sitesRaw as Site[],
    crews: originalCrews(crewsRaw as Crew[]),
    metrics_history: [...byKey.values()],
    sensors: q.scenarios.includes("c") ? (feedC.sensors as Sensor[]) : [],
  };
}

// ---------------------------------------------------------------- scenario keys
/** UI scenario id <-> the list the backend replays */
export const scenarioList = (id: string): string[] => (id === "baseline" ? [] : id === "b_c" ? ["b", "c"] : [id]);
export const scenarioId = (applied: string[]): string => (!applied.length ? "baseline" : applied.join("_"));

// ---------------------------------------------------------------- defaults
// The backend's fallback ranker (intel down) sends a slimmer item. Fill the gaps so every screen renders,
// and say plainly that the breakdown is missing.
export function normalizeItem(i: Partial<QueueItem> & { dma_id: string }): QueueItem {
  const caveats = i.caveats ?? [];
  return {
    name: i.dma_id, rank: 0, rank_score: 0, priority: 0, likelihood: 0, consequence: 0, urgency: 0, confidence: 0,
    confidence_band: "low", review_required: true, factors: {}, role_contributions: {}, role_confidence: {},
    patterns: [], hypotheses: [], nrw_band_kl_day: null, evidence: [], conflicts: [], rules_fired: [],
    next_step: "monitor", alternatives: [],
    humans_decide: ["A person decides whether and where to send a crew"],
    roles_used: [], roles_missing: [], as_of: null, suggested_crew: null, crew_note: null,
    policy_version: "", model_version: "", ranker_version: "", cited_fields: {}, explain_version: "",
    alert_en: caveats.join("\n"), alert_bn: caveats.join("\n"),
    ...i,
    caveats,
  } as QueueItem;
}

export function normalizeQueue(q: Partial<Queue> & { items: QueueItem[] }, ingestStatus = "ok"): Queue {
  return {
    now: q.now ?? new Date().toISOString().replace(/\.\d+Z$/, "Z"),
    global_ingest_status: q.global_ingest_status ?? ingestStatus,
    reports_needing_review: q.reports_needing_review ?? [],
    ranker_version: q.ranker_version ?? "",
    versions: q.versions ?? {},
    disabled_roles: q.disabled_roles ?? [],
    scenarios: q.scenarios ?? [],
    source: q.source ?? "intel",
    fallback_reason: q.fallback_reason,
    items: q.items.map(normalizeItem),
  };
}

// ---------------------------------------------------------------- priority tiers
// UI bands over rank_score (natural breaks in the ranker output)
export type Tier = 1 | 2 | 3 | 4;
export const tierOf = (score: number): Tier => (score >= 0.5 ? 1 : score >= 0.15 ? 2 : score >= 0.03 ? 3 : 4);
export const bandOf = (c: number): Band => (c >= 0.7 ? "high" : c >= 0.45 ? "medium" : "low");

// ---------------------------------------------------------------- time
const pad = (n: number) => String(n).padStart(2, "0");
export function hhmm(iso: string, offsetH = 0): string {
  const d = new Date(new Date(iso).getTime() + offsetH * 3600e3);
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}
export function dayLabel(iso: string, offsetH = 0): string {
  const d = new Date(new Date(iso).getTime() + offsetH * 3600e3);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
}
export const utcDhaka = (iso: string) => `${hhmm(iso)} UTC · ${hhmm(iso, 6)} Dhaka`;
export function ago(fromIso: string, toIso: string): string {
  const m = Math.max(0, Math.round((new Date(toIso).getTime() - new Date(fromIso).getTime()) / 60000));
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h}h ${pad(m % 60)}m` : `${Math.round(h / 24)}d`;
}
/** "2025-12-01T18:00:00Z" -> "1 Dec 18:00 UTC (00:00 Dhaka)" inside free text */
export const prettyTimes = (s: string) =>
  s.replace(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?Z/g, (iso) => `${dayLabel(iso)} ${hhmm(iso)} UTC (${hhmm(iso, 6)} Dhaka)`);
export const isoFind = (s: string) => s.match(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?Z/)?.[0] ?? null;

// ---------------------------------------------------------------- feed health
export const rankerDown = (q: Queue, simulatedDown: string[]) => q.source === "fallback" || simulatedDown.includes("ranker");

export function feedChips(q: Queue, ctx: Ctx, simulatedDown: string[]): FeedChip[] {
  const staleMetrics = q.items.filter((i) => i.patterns.includes("stale_data") && i.caveats.some((c) => c.startsWith("Metric")));
  const chips: FeedChip[] = [
    {
      key: "scada", label: "SCADA metrics",
      state: staleMetrics.length ? "stale" : "live",
      detail: staleMetrics.length ? `${staleMetrics.length} DMA stale` : "live",
      dmas: staleMetrics.map((i) => i.dma_id),
    },
  ];
  const sensors = ctx.sensors.filter((s) => s.feed_status !== "live");
  if (sensors.length) {
    const worst = sensors.some((s) => s.feed_status === "offline") ? "offline" : "stale";
    const oldest = sensors.reduce((a, s) => (s.last_live_at && s.last_live_at < a ? s.last_live_at : a), q.now);
    chips.push({
      key: "pressure", label: "Pressure", state: worst,
      detail: `${sensors.filter((s) => s.feed_status === "stale").length} stale · ${sensors.filter((s) => s.feed_status === "offline").length} offline · ${ago(oldest, q.now)}`,
      dmas: sensors.map((s) => s.dma_id),
    });
  } else {
    chips.push({ key: "pressure", label: "Pressure", state: "live", detail: "live", dmas: [] });
  }
  const review = q.reports_needing_review.length;
  chips.push({ key: "reports", label: "Reports", state: "live", detail: review ? `${review} need review` : "live", dmas: [] });
  const down = new Set([...q.disabled_roles, ...simulatedDown.filter((r) => r !== "ranker")]);
  const modelsUp = ROLES.length - down.size;
  const fallback = rankerDown(q, simulatedDown);
  chips.push({
    key: "models", label: "Roles",
    state: fallback ? "offline" : down.size ? "stale" : "live",
    detail: fallback ? "fallback ranker" : `${modelsUp} of ${ROLES.length} up`,
    dmas: [],
  });
  return chips;
}

export function sensorFor(ctx: Ctx, dma: string) {
  return ctx.sensors.find((s) => s.dma_id === dma && s.feed_status !== "live") ?? null;
}

// ---------------------------------------------------------------- resilience simulation (snapshot only)
// Live mode switches roles off in the intel service. Offline, the snapshot is marked so the
// operator still sees the gap, the lowered confidence and the review gate.
export function applySimulation(q: Queue, down: string[]): Queue {
  if (!down.length) return q;
  const items = q.items.map((it) => {
    const i: QueueItem = structuredClone(it);
    i.simulated = [...down];
    for (const r of down.filter((d) => d !== "ranker")) {
      if (!i.roles_missing.includes(r)) i.roles_missing.push(r);
      i.roles_used = i.roles_used.filter((x) => x !== r);
      i.caveats = [`${r[0].toUpperCase() + r.slice(1)} role unavailable (simulated): fused from remaining roles`, ...i.caveats];
      i.confidence = +(i.confidence * 0.7).toFixed(2);
      i.review_required = true;
    }
    if (down.includes("ranker")) {
      // fallback rule ranker: loss volume, critical sites, SLA urgency
      i.rank_score = +(0.4 * (i.factors.loss_volume ?? 0) + 0.3 * (i.factors.critical_sites ?? 0) + 0.3 * (i.factors.urgency ?? 0)).toFixed(3);
      i.confidence = Math.min(i.confidence, 0.4);
      i.review_required = true;
      i.caveats = ["Ranking model unavailable: fallback rule ranker (loss volume, critical sites, SLA)", ...i.caveats];
    }
    i.confidence_band = bandOf(i.confidence);
    return i;
  });
  if (down.includes("ranker")) {
    items.sort((a, b) => b.rank_score - a.rank_score);
    items.forEach((it, k) => (it.rank = k + 1));
  }
  return { ...q, items };
}

// ---------------------------------------------------------------- metrics for the sparkline
export function seriesFor(ctx: Ctx, dma: string, now: string): MetricPoint[] {
  const day = now.slice(0, 10);
  return ctx.metrics_history.filter((p) => p.dma_id === dma && p.day <= day).sort((a, b) => a.day.localeCompare(b.day));
}

/** trailing 28-day median ± 1.4826·MAD, skipping flagged days (same rule as the temporal role) */
export function baselineBand(values: number[], flagged: boolean[], w = 28) {
  return values.map((_, i) => {
    const win = values.slice(Math.max(0, i - w), i).filter((_, k) => !flagged[Math.max(0, i - w) + k]);
    if (win.length < 7) return null;
    const s = [...win].sort((a, b) => a - b);
    const med = s[Math.floor(s.length / 2)];
    const mad = [...s.map((v) => Math.abs(v - med))].sort((a, b) => a - b)[Math.floor(s.length / 2)];
    const sig = Math.max(1.4826 * mad, 0.01 * med);
    return { med, lo: med - 2 * sig, hi: med + 2 * sig };
  });
}

// ---------------------------------------------------------------- evidence parsing
export function evidenceSource(e: string): string {
  if (/^(night_flow|apparent loss|metered_consumption|inflow)/.test(e)) return "dma_metrics";
  if (/^PE-/.test(e) || /pressure feed/.test(e)) return "pressure_events";
  if (/^WO-/.test(e)) return "work_orders";
  if (/report/.test(e)) return "citizen_reports";
  if (/critical site/.test(e)) return "critical_sites";
  if (/baseline/i.test(e)) return "dma_metrics";
  return "derived";
}

export function reportCounts(it: QueueItem) {
  const e = it.evidence.find((x) => /reports -> /.test(x));
  if (!e) return null;
  const m = e.match(/(\d+) reports -> (\d+) distinct messages -> (\d+) incidents/);
  return m ? { raw: +m[1], distinct: +m[2], incidents: +m[3] } : null;
}

export const fmtBand = (b: number[] | null) => (b && b.length === 2 ? `${Math.round(b[0])}–${Math.round(b[1])} kL/day` : "—");

/** crews that can take a job right now: available, on shift at the sim time, below their job limit */
export function freeCrews(crews: Crew[], now: string, busy: Map<string, number>) {
  return crews.filter((c) => c.status === "available" && c.shift_start <= now && now < c.shift_end && (busy.get(c.crew_id) ?? 0) < +c.max_jobs_per_shift);
}
