// Display wording. Safe language only: suspected, unusual, needs verification, suggested.
export const NEXT_STEP: Record<string, string> = {
  acoustic_survey_verify: "Acoustic crew: verify before excavation",
  call_back_reporters: "Call back reporters before sending a crew",
  data_billing_review: "NRW analyst: review billing batch data",
  pressure_survey: "Pressure logging survey",
  monitor: "Monitor, no crew needed",
};

export const PATTERN: Record<string, string> = {
  night_flow_uplift: "Night-flow uplift",
  loss_widening: "Loss widening",
  report_cluster: "Report cluster",
  pressure_event: "Pressure event",
  billing_artifact: "Billing artifact suspected",
  stale_data: "Stale data",
  demand_surge: "Demand surge",
};

export const HYPOTHESIS: Record<string, string> = {
  physical_loss: "Suspected physical loss",
  demand_surge: "Demand surge",
  data_artifact: "Data artifact",
  unverified_complaints: "Unverified complaints",
};

export const RULE: Record<string, string> = {
  F1: "Reports high, meters and pressure quiet: verification first",
  F2: "Billing artifact: data issue, not a leak",
  F3: "Leak and demand surge at the same time",
  F4: "Stale feed: confidence reduced, rank frozen",
  F5: "Feed offline or role down: fused from remaining roles",
  F6: "All roles agree",
  F7: "Suspected-leak work order without metric or pressure support: verification first",
  F8: "Billing batch, but night flow is up: a leak may hide behind it",
  F9: "Advisory model check clearly disagrees with the rules: review",
};

export const MODEL_CAUSE: Record<string, string> = {
  physical_leak: "Physical leak",
  billing_batch_artifact: "Billing data issue",
  heat_demand_surge: "Demand surge",
  unverified_complaints: "Unconfirmed complaints",
};

export const ROLE_LABEL: Record<string, string> = {
  temporal: "Temporal / NRW",
  hydraulic: "Hydraulic / stress",
  reports: "Citizen reports",
  impact: "Impact ranker",
};

export const FACTOR_LABEL: Record<string, string> = {
  temporal: "Temporal anomaly",
  hydraulic: "Hydraulic stress",
  reports: "Report credibility",
  critical_sites: "Critical sites",
  loss_volume: "Loss volume",
  population: "Population",
  urgency: "SLA urgency",
};

export const STATUS_LABEL: Record<string, string> = {
  new: "New",
  assigned: "Assigned",
  acknowledged: "Acknowledged",
  in_progress: "In progress",
  escalated: "Escalated",
  closed: "Closed",
  review: "Review required",
};

// same codes the backend accepts (backend/app/api/cases.py RESOLUTION_CODES)
export const RESOLUTIONS = [
  ["leak_repaired", "Leak repaired (crew confirmed)"],
  ["no_leak_found", "No leak found"],
  ["billing_corrected", "Billing batch corrected"],
  ["false_alarm", "False alarm documented"],
  ["duplicate", "Duplicate of another case"],
  ["monitoring_only", "Monitoring only"],
  ["other", "Other (explain in the note)"],
] as const;
/** analysts close with a data finding, not a field result */
export const ANALYST_RESOLUTIONS = ["billing_corrected", "false_alarm", "duplicate", "monitoring_only", "other"];

export const USER_ROLE: Record<string, { label: string; actor: string }> = {
  coordinator: { label: "Control-room coordinator", actor: "coordinator" },
  crew_lead: { label: "Crew / leak detection lead", actor: "crew_lead_night" },
  analyst: { label: "NRW analyst", actor: "nrw_analyst" },
};

export const SCENARIOS = [
  { id: "baseline", short: "Live", label: "Baseline", desc: "Starter data, all feeds live" },
  { id: "a", short: "A", label: "Billing spike", desc: "Billing-cycle spike in JTR-002: artifact, not physical loss" },
  { id: "b", short: "B", label: "Report flood", desc: "Duplicate reports in DHN-003 while metrics stay flat" },
  { id: "c", short: "C", label: "Stale pressure", desc: "GUL-014 pressure stale, MDP-007 offline, DHN-003 live" },
  { id: "b_c", short: "B+C", label: "Flood + stale", desc: "Scenarios B and C replayed on the same baseline" },
  { id: "d", short: "D", label: "Heat + leak", desc: "Heat demand and a running leak in MDP-007" },
  { id: "e", short: "E", label: "Case closure", desc: "WO-8831 closed, GUL-014 metrics normalise" },
  { id: "h", short: "H", label: "Holdout", desc: "Holdout injection: BRD-005 night-flow uplift, UTT-011 control" },
] as const;
