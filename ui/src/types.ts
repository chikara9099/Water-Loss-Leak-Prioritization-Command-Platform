export type Band = "high" | "medium" | "low";
export type Role = "temporal" | "hydraulic" | "reports";
export type UserRole = "coordinator" | "crew_lead" | "analyst";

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
  max_jobs_per_shift: string;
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
