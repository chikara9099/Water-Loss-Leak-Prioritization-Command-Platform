export type Band = "high" | "medium" | "low";
export type Role = "temporal" | "hydraulic" | "reports";
export type UserRole = "coordinator" | "crew_lead" | "analyst";

export interface ModelCheck {
  available: boolean;
  version: string | null;
  reason?: string;
  causes?: Record<string, { p: number; threshold: number; flagged: boolean; gated?: string }>;
  evidence?: Record<string, { field: string; label: string; value: number | null; contribution: number }[]>;
}

export interface QueueItem {
  dma_id: string;
  name: string;
  rank: number;
  rank_score: number;
  priority: number;
  likelihood: number;
  consequence: number;
  urgency: number;
  confidence: number;
  confidence_band: Band;
  review_required: boolean;
  factors: Record<string, number>;
  role_contributions: Record<string, number>;
  role_confidence: Record<string, number>;
  patterns: string[];
  hypotheses: { cause: string; score: number }[];
  nrw_band_kl_day: number[] | null;
  evidence: string[];
  conflicts: string[];
  caveats: string[];
  rules_fired: string[];
  next_step: string;
  alternatives: string[];
  humans_decide: string[];
  roles_used: string[];
  roles_missing: string[];
  as_of: string | null;
  suggested_crew: string | null;
  crew_note: string | null;
  policy_version: string;
  model_version: string;
  ranker_version: string;
  alert_en: string;
  alert_bn: string;
  cited_fields: Record<string, string>;
  explain_version: string;
  /** fusion-1.2: advisory LightGBM check per cause with TreeSHAP evidence (absent on older data / fallback) */
  model_check?: ModelCheck | null;
  model_notes?: string[];
  narrative?: string | null;
  mode?: string;
  /** UI-only: set when a role or the ranker is simulated as down */
  simulated?: string[];
}

export interface Queue {
  now: string;
  global_ingest_status: string;
  reports_needing_review: string[];
  ranker_version: string;
  items: QueueItem[];
  versions: Record<string, string>;
  disabled_roles: string[];
  scenarios: string[];
  /** live API: "intel" when the intelligence service ranked it, "fallback" when the backend did */
  source?: "intel" | "fallback";
  fallback_reason?: string;
}

/** Where the screens get their data */
export type DataMode = "connecting" | "live" | "snapshot";

export interface Sensor {
  sensor_id: string;
  dma_id: string;
  feed_status: "live" | "stale" | "offline";
  last_live_at: string;
}

export interface DmaRow {
  dma_id: string;
  name: string;
  centroid_lat: number;
  centroid_lon: number;
}

export interface Site {
  site_id: string;
  name: string;
  site_type: string;
  dma_id: string;
  lat: number;
  lon: number;
}

/** Everything besides the queue that the screens read (GET /context, or the bundled snapshot) */
export interface Ctx {
  dma_master: DmaRow[];
  dma_boundaries: GeoJSON.FeatureCollection;
  critical_sites: Site[];
  crews: Crew[];
  metrics_history: MetricPoint[];
  sensors: Sensor[];
}

export type CaseStatus = "new" | "assigned" | "acknowledged" | "in_progress" | "escalated" | "closed";

export interface AuditEntry {
  ts: string;
  actor: string;
  action: string;
  from?: CaseStatus;
  to?: CaseStatus;
  note?: string;
}

export interface Case {
  id: string;
  dma_id: string;
  wo_id?: string;
  status: CaseStatus;
  owner_role: string | null;
  crew_id: string | null;
  resolution?: string;
  /** set when the case was opened; assigning needs the review tick first */
  review_required?: boolean;
  review_acknowledged: boolean;
  timeline: AuditEntry[];
}

export interface Crew {
  crew_id: string;
  crew_name: string;
  crew_type: string;
  assignee_role: string;
  shift: string;
  shift_start: string;
  shift_end: string;
  status: string;
  base_zone_code: string;
  max_jobs_per_shift: string | number;
  source: string;
}

export interface MetricPoint {
  dma_id: string;
  day: string;
  nf: number;
  cons: number;
  inflow: number | null;
  flags: string[];
  source?: string;
  scenario?: string;
}

export interface FeedChip {
  key: string;
  label: string;
  state: "live" | "stale" | "offline";
  detail: string;
  dmas: string[];
}
