import { useCallback, useEffect, useState } from "react";
import { originalWorkOrders, workOrderUpdateE } from "./data";
import type { AuditEntry, Case, CaseStatus } from "./types";

// Case service. Live mode: store.ts calls the backend (server-side audit).
// Snapshot mode (backend unreachable): this local version, kept in localStorage.
const KEY = "nrw-cases-v1";

type Act = Promise<void> | void;
export interface CasesApi {
  cases: Case[];
  byDma: (dma: string) => Case | undefined;
  open: (dma: string, actor: string) => Act;
  ackReview: (id: string, actor: string) => Act;
  assign: (id: string, actor: string, crewId: string, ownerRole: string) => Act;
  acknowledge: (id: string, actor: string) => Act;
  start: (id: string, actor: string) => Act;
  escalate: (id: string, actor: string, note: string) => Act;
  close: (id: string, actor: string, code: string, note: string) => Act;
  note: (id: string, actor: string, note: string) => Act;
  reset: () => Act;
  exportCsv: () => Act;
}

/** the DMA's open case, else its latest closed one */
export const pickCase = (cases: Case[], dma: string) =>
  cases.filter((c) => c.dma_id === dma).sort((a, b) => Number(a.status === "closed") - Number(b.status === "closed"))[0];

const WO_STATUS: Record<string, CaseStatus> = { open: "new", assigned: "assigned", in_progress: "in_progress", closed: "closed" };

function seed(): Case[] {
  return originalWorkOrders.map((wo) => {
    const owner = wo.assignee_role && wo.assignee_role !== "null" ? String(wo.assignee_role) : null;
    // an open WO that already has an owner counts as assigned
    const status = owner && wo.status === "open" ? "assigned" : WO_STATUS[String(wo.status)] ?? "new";
    return {
      id: `CASE-${String(wo.wo_id).replace("WO-", "")}`,
      dma_id: String(wo.dma_id),
      wo_id: String(wo.wo_id),
      status,
      owner_role: owner,
      crew_id: null,
      review_acknowledged: false,
      timeline: [
        { ts: String(wo.opened_at), actor: "system", action: `Imported from ${wo.wo_id} (${String(wo.type).replace(/_/g, " ")})`, to: "new" },
        ...(status === "assigned" ? [{ ts: String(wo.opened_at), actor: "system", action: `Owner from work order: ${owner}`, from: "new" as CaseStatus, to: "assigned" as CaseStatus }] : []),
      ],
    };
  });
}

function load(): Case[] {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) return JSON.parse(raw);
  } catch { /* fall through */ }
  return seed();
}

export function useLocalCases(simNow: () => string) {
  const [cases, setCases] = useState<Case[]>(load);
  useEffect(() => localStorage.setItem(KEY, JSON.stringify(cases)), [cases]);

  const update = useCallback((id: string, fn: (c: Case) => Case) => {
    setCases((cs) => cs.map((c) => (c.id === id ? fn(structuredClone(c)) : c)));
  }, []);

  const log = (c: Case, actor: string, action: string, to?: CaseStatus, note?: string): Case => {
    const e: AuditEntry = { ts: simNow(), actor, action, note };
    if (to && to !== c.status) { e.from = c.status; e.to = to; c.status = to; }
    c.timeline.push(e);
    return c;
  };

  const api = {
    cases,
    byDma: (dma: string) => pickCase(cases, dma),
    open(dma: string, actor: string) {
      const id = `CASE-${dma.slice(4)}-${String(cases.length + 1).padStart(2, "0")}`;
      const c: Case = { id, dma_id: dma, status: "new", owner_role: null, crew_id: null, review_acknowledged: false, timeline: [] };
      setCases((cs) => [...cs, log(c, actor, "Case opened from priority queue", "new")]);
    },
    ackReview: (id: string, actor: string) => update(id, (c) => { c.review_acknowledged = true; return log(c, actor, "Reviewed evidence and caveats before assignment"); }),
    assign: (id: string, actor: string, crewId: string, ownerRole: string) =>
      update(id, (c) => { c.crew_id = crewId; c.owner_role = ownerRole; return log(c, actor, `Assigned to ${crewId} (owner ${ownerRole})`, "assigned"); }),
    acknowledge: (id: string, actor: string) => update(id, (c) => log(c, actor, "Crew acknowledged", "acknowledged")),
    start: (id: string, actor: string) => update(id, (c) => log(c, actor, "Field work started", "in_progress")),
    escalate: (id: string, actor: string, note: string) => update(id, (c) => log(c, actor, "Escalated", "escalated", note)),
    close: (id: string, actor: string, code: string, note: string) =>
      update(id, (c) => { c.resolution = code; return log(c, actor, `Closed: ${code}`, "closed", note); }),
    note: (id: string, actor: string, note: string) => update(id, (c) => log(c, actor, "Note", undefined, note)),
    /** Scenario E: merge work_order_update.json into the case by wo_id, keep the owner */
    applyScenarioE() {
      const u = workOrderUpdateE;
      setCases((cs) => cs.map((c) => {
        if (c.wo_id !== u.wo_id || c.status === "closed") return c;
        const n = structuredClone(c);
        n.resolution = u.resolution_code;
        n.timeline.push({ ts: u.closed_at, actor: "system (work order sync)", action: `${u.wo_id} closed: ${u.resolution_code}, owner kept (${n.owner_role ?? "none"})`, from: n.status, to: "closed", note: u.notes });
        n.status = "closed";
        return n;
      }));
    },
    reset: () => setCases(seed()),
    exportCsv() {
      const rows = [["case_id", "dma_id", "wo_id", "ts", "actor", "action", "from", "to", "note"]];
      for (const c of cases) for (const e of c.timeline) rows.push([c.id, c.dma_id, c.wo_id ?? "", e.ts, e.actor, e.action, e.from ?? "", e.to ?? "", e.note ?? ""]);
      const csv = rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\n");
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
      a.download = "case_audit.csv";
      a.click();
    },
  };
  return api;
}
