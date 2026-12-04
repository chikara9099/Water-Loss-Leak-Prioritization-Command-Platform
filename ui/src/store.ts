// One place that decides where the screens get their data.
//   live      the backend API (queue, context, cases, replay, role switches), polled every 10 s
//   snapshot  the bundled JSON in ui/mock, used when the API cannot be reached (or VITE_DATA=snapshot)
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import * as api from "./api";
import { pickCase, type CasesApi } from "./cases";
import { getSnapshotQueue, scenarioId, scenarioList, snapshotCtx } from "./data";
import { SCENARIOS } from "./labels";
import type { Case, Ctx, DataMode, Queue } from "./types";

export type Notify = (text: string, kind?: "error" | "ok" | "info") => void;

export const CtxContext = createContext<Ctx | null>(null);
export function useCtx(): Ctx {
  const c = useContext(CtxContext);
  if (!c) throw new Error("CtxContext missing");
  return c;
}

const POLL_MS = 10_000;
const FORCE_SNAPSHOT = import.meta.env.VITE_DATA === "snapshot";

interface LiveState { q: Queue; ctx: Ctx; cases: Case[] }

export function usePlatform(notify: Notify) {
  const [mode, setMode] = useState<DataMode>(FORCE_SNAPSHOT ? "snapshot" : "connecting");
  const [live, setLive] = useState<LiveState | null>(null);
  const [snapScenario, setSnapScenario] = useState("c");
  const [busy, setBusy] = useState<string | null>(null);
  const [lost, setLost] = useState(false);
  const [syncedAt, setSyncedAt] = useState(0);
  const busyRef = useRef(false);
  const scenariosRef = useRef("");
  const ingestRef = useRef("ok");

  /** reload queue + cases; context too when asked or when someone else replayed a scenario */
  const refresh = useCallback(async (full = false): Promise<void> => {
    let ctxPart: Awaited<ReturnType<typeof api.fetchContext>> | null = null;
    if (full) ctxPart = await api.fetchContext();
    const ingest = ctxPart?.ingest ?? ingestRef.current;
    const [q, cases] = await Promise.all([api.fetchQueue(ingest), api.fetchCases()]);
    if (!full && q.scenarios.join(",") !== scenariosRef.current) return refresh(true);
    if (ctxPart) ingestRef.current = ctxPart.ingest;
    scenariosRef.current = q.scenarios.join(",");
    setLive((prev) => ({ q, cases, ctx: ctxPart?.ctx ?? prev!.ctx }));
    setSyncedAt(Date.now());
    setLost(false);
  }, []);

  const connect = useCallback(async () => {
    try {
      await refresh(true);
      setMode("live");
    } catch (e) {
      setMode("snapshot");
      notify(`Backend unreachable (${(e as Error).message}). Showing the bundled snapshot: replays and cases stay in this browser`, "info");
    }
  }, [refresh, notify]);

  useEffect(() => { if (!FORCE_SNAPSHOT) void connect(); }, [connect]);

  useEffect(() => {
    if (mode !== "live") return;
    const t = setInterval(() => {
      if (busyRef.current || document.hidden) return;
      refresh().catch(() => setLost(true));
    }, POLL_MS);
    return () => clearInterval(t);
  }, [mode, refresh]);

  /** run a write, then reload. Server refusals (409 review gate, crew off shift…) become a toast */
  const run = useCallback(async (label: string | null, fn: () => Promise<unknown>, opts: { full?: boolean; ok?: string } = {}) => {
    busyRef.current = true;
    if (label) setBusy(label);
    try {
      await fn();
      if (opts.ok) notify(opts.ok, "ok");
    } catch (e) {
      notify((e as Error).message, "error");
    }
    try {
      await refresh(opts.full);
    } catch {
      setLost(true);
    } finally {
      busyRef.current = false;
      setBusy(null);
    }
  }, [refresh, notify]);

  // ---------------------------------------------------------------- what the screens read
  const snapQ = useMemo(() => getSnapshotQueue(snapScenario), [snapScenario]);
  const snapCtx = useMemo(() => snapshotCtx(snapQ), [snapQ]);
  const q = mode === "live" && live ? live.q : mode === "snapshot" ? snapQ : null;
  const ctx = mode === "live" && live ? live.ctx : mode === "snapshot" ? snapCtx : null;
  const scenario = mode === "live" && live ? scenarioId(live.q.scenarios) : snapScenario;

  const setScenario = useCallback((id: string) => {
    if (mode !== "live") { setSnapScenario(id); return; }
    const s = SCENARIOS.find((x) => x.id === id);
    void run(`Replaying ${s ? s.label : id}`, () => api.replay(scenarioList(id)), { full: true, ok: `${s?.label ?? id} replayed on a fresh baseline` });
  }, [mode, run]);

  const setRoleUp = useCallback((role: string, up: boolean) =>
    run(null, () => api.setRole(role, up), { ok: role === "ranker" ? (up ? "Ranking model back up: queue re-ranked by the intel service" : "Ranking model switched off: queue uses the fallback rule ranker") : `${role} role ${up ? "back up" : "switched off"}: queue re-ranked` }), [run]);

  const recoverFeeds = useCallback(() =>
    run("Recovering feeds", () => api.recoverFeeds(), { full: true, ok: "Pressure feeds live again: confidence partly restored until fresh readings arrive" }), [run]);

  /** move simulated time forward: feeds age, old evidence fades, the queue re-ranks */
  const advanceClock = useCallback((hours: number) => {
    const from = live?.q.now;
    if (!from) return;
    const to = new Date(new Date(from).getTime() + hours * 3600e3).toISOString().replace(/\.\d{3}Z$/, "Z");
    return run(null, () => api.advanceClock(to), { full: true, ok: `Sim time moved forward ${hours} h: queue re-ranked` });
  }, [live, run]);

  const liveCases: CasesApi = useMemo(() => {
    const cs = live?.cases ?? [];
    const act = (fn: () => Promise<unknown>, ok?: string) => run(null, fn, { ok });
    return {
      cases: cs,
      byDma: (dma) => pickCase(cs, dma),
      open: (dma, actor) => act(() => api.openCase(dma, actor)),
      ackReview: (id, actor) => act(() => api.reviewCase(id, actor)),
      assign: (id, actor, crew_id, owner_role) => act(() => api.transition(id, { action: "assign", actor, crew_id, owner_role }), `${id} assigned to ${crew_id}`),
      acknowledge: (id, actor) => act(() => api.transition(id, { action: "acknowledge", actor })),
      start: (id, actor) => act(() => api.transition(id, { action: "start", actor })),
      escalate: (id, actor, note) => act(() => api.transition(id, { action: "escalate", actor, note }), `${id} escalated`),
      close: (id, actor, code, note) => act(() => api.transition(id, { action: "close", actor, resolution_code: code, note: note || undefined }), `${id} closed`),
      note: (id, actor, note) => act(() => api.transition(id, { action: "note", actor, note })),
      reset: () => {
        if (!window.confirm("Start over? This replays the current scenario on a fresh baseline and resets every case.")) return;
        return run("Resetting", () => api.replay(live?.q.scenarios ?? []), { full: true, ok: "Demo reset" });
      },
      exportCsv: () => api.downloadAuditCsv().catch((e: Error) => notify(e.message, "error")),
    };
  }, [live, run, notify]);

  return { mode, q, ctx, scenario, setScenario, busy, lost, syncedAt, liveCases, setRoleUp, recoverFeeds, advanceClock, reconnect: connect };
}

export type Platform = ReturnType<typeof usePlatform>;
