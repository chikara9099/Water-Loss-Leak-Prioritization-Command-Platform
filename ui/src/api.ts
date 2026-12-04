// Live backend client (docs/UI_WIRING.md). All paths are under /api/v1.
// In dev, Vite proxies /api to the backend (vite.config.ts), so requests are same-origin.
// Set VITE_API_URL to call another host directly (the backend allows CORS from :5173 and :4173).
import { normalizeQueue, originalCrews } from "./data";
import type { AuditEntry, Case, CaseStatus, Crew, Ctx, MetricPoint, Queue, QueueItem, Sensor } from "./types";

export const API_BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") ?? "";
const V1 = `${API_BASE}/api/v1`;

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function call<T>(path: string, init?: RequestInit & { timeoutMs?: number }): Promise<T> {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), init?.timeoutMs ?? 15000);
  try {
    const r = await fetch(`${V1}${path}`, {
      ...init,
      signal: ctl.signal,
      headers: init?.body ? { "Content-Type": "application/json", ...init?.headers } : init?.headers,
    });
    const text = await r.text();
    const body = text ? (() => { try { return JSON.parse(text); } catch { return text; } })() : null;
    if (!r.ok) {
      const detail = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : body;
      throw new ApiError(r.status, typeof detail === "string" ? detail : `HTTP ${r.status}`);
    }
    return body as T;
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, ctl.signal.aborted ? "the API did not answer in time" : "cannot reach the API");
  } finally {
    clearTimeout(timer);
  }
}
const post = <T>(path: string, body?: unknown, timeoutMs?: number) =>
  call<T>(path, { method: "POST", body: JSON.stringify(body ?? {}), timeoutMs });

// ---------------------------------------------------------------- queue + context
interface RawContext {
  now: string;
  global_ingest_status?: string;
  dma_master: Ctx["dma_master"];
  dma_boundaries: GeoJSON.FeatureCollection;
  critical_sites: Ctx["critical_sites"];
  crews: Crew[];
  metrics_history: MetricPoint[];
  feed_status?: { global_ingest_status?: string; sensors?: Sensor[] } | null;
}

export async function fetchContext(): Promise<{ ctx: Ctx; ingest: string }> {
  const c = await call<RawContext>("/context");
  return {
    ingest: c.feed_status?.global_ingest_status ?? c.global_ingest_status ?? "ok",
    ctx: {
      dma_master: c.dma_master,
      dma_boundaries: c.dma_boundaries,
      critical_sites: c.critical_sites,
      crews: originalCrews(c.crews),
      metrics_history: c.metrics_history,
      sensors: c.feed_status?.sensors ?? [],
    },
  };
}

export async function fetchQueue(ingest?: string): Promise<Queue> {
  const q = await call<Partial<Queue> & { items: QueueItem[] }>("/queue");
  return normalizeQueue(q, ingest);
}

/** start over, seed, then apply the scenarios in order (about 2 s) */
export const replay = (scenarios: string[]) => post<{ applied: string[]; sim_now: string }>("/replay", { scenarios }, 60000);
export const setRole = (role: string, up: boolean) => post(`/roles/${role}/${up ? "enable" : "disable"}`);
/** scenario C recovery: every pressure sensor reports live again (metric rows keep their stale flags) */
/** move the simulated clock to `to` (forward only; a replay sets it back) */
export const advanceClock = (to: string) => post<{ sim_now: string }>("/clock", { to });
export const recoverFeeds = () => post<{ accepted: number; recovered: string[] }>("/feeds/recover");

// ---------------------------------------------------------------- cases
interface RawCase {
  case_id: string;
  dma_id: string;
  wo_id: string | null;
  status: CaseStatus;
  owner_role: string | null;
  crew_id: string | null;
  review_required: boolean;
  reviewed: boolean;
  resolution_code: string | null;
  audit?: RawAudit[];
}
interface RawAudit {
  ts: string;
  actor: string;
  action: string;
  from_status: CaseStatus | null;
  to_status: CaseStatus | null;
  note: string | null;
  details?: Record<string, unknown> | null;
}

const text = (v: unknown) => (v == null ? "" : String(v).replace(/_/g, " "));

function actionText(a: RawAudit): string {
  const d = a.details ?? {};
  switch (a.action) {
    case "open": return d.wo_id ? `Case opened from ${d.wo_id}` : `Case opened from the priority queue${d.rank ? ` (rank #${d.rank})` : ""}`;
    case "imported_status": return `Status taken from the work order${d.owner_role ? ` (owner ${d.owner_role})` : ""}`;
    case "review": return "Reviewed evidence and caveats before assignment";
    case "assign": return `Assigned${d.crew_id ? ` to ${d.crew_id}` : ""} (owner ${d.owner_role ?? "—"})`;
    case "unassign": return "Crew unassigned";
    case "acknowledge": return "Acknowledged";
    case "start": return "Field work started";
    case "escalate": return "Escalated";
    case "close": return `Closed: ${text(d.resolution_code)}`;
    case "note": return "Note";
    default: return text(a.action);
  }
}

export function toCase(c: RawCase): Case {
  return {
    id: c.case_id,
    dma_id: c.dma_id,
    wo_id: c.wo_id ?? undefined,
    status: c.status,
    owner_role: c.owner_role,
    crew_id: c.crew_id,
    resolution: c.resolution_code ?? undefined,
    review_required: c.review_required,
    review_acknowledged: c.reviewed,
    timeline: (c.audit ?? []).map((a): AuditEntry => ({
      ts: a.ts,
      actor: a.actor,
      action: actionText(a),
      ...(a.from_status && a.to_status && a.from_status !== a.to_status ? { from: a.from_status, to: a.to_status } : {}),
      ...(!a.from_status && a.to_status ? { to: a.to_status } : {}),
      note: a.note ?? undefined,
    })),
  };
}

/** every case with its audit trail (a handful of cases, fetched in parallel) */
export async function fetchCases(): Promise<Case[]> {
  const list = await call<RawCase[]>("/cases");
  const full = await Promise.all(list.map((c) => call<RawCase>(`/cases/${encodeURIComponent(c.case_id)}`).catch(() => c)));
  return full.map(toCase);
}

export const openCase = (dma_id: string, actor: string, note?: string) => post<RawCase>("/cases", { dma_id, actor, note });
export const reviewCase = (id: string, actor: string, note?: string) => post<RawCase>(`/cases/${id}/review`, { actor, note });
export const transition = (id: string, body: { action: string; actor: string; note?: string; owner_role?: string; crew_id?: string; resolution_code?: string }) =>
  post<RawCase>(`/cases/${id}/transition`, body);

export async function downloadAuditCsv() {
  const r = await fetch(`${V1}/audit.csv`);
  if (!r.ok) throw new ApiError(r.status, "audit export failed");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([await r.text()], { type: "text/csv" }));
  a.download = "case_audit.csv";
  a.click();
  URL.revokeObjectURL(a.href);
}
