import { CloudOff, Droplets, OctagonAlert, Search, TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocalCases, type CasesApi } from "./cases";
import { TierTag, Toasts, type Toast } from "./components/bits";
import { Signals, TrendChart } from "./components/Detail";
import { Drawer, type DrawerTab } from "./components/Drawer";
import { MapCanvas } from "./components/MapCanvas";
import { FILTERS, isStale, JobRow, matches, needsAttention, needsReview, NormalGroup, QueueRow } from "./components/Queue";
import { AlertsView, CasesView, HOME, PageTitle, Sidebar, SystemView, TopBar, type View } from "./components/Shell";
import { applySimulation, feedChips, freeCrews, hhmm, isoFind, prettyTimes, rankerDown, tierOf } from "./data";
import { ROLE_LABEL, USER_ROLE } from "./labels";
import { CtxContext, usePlatform, type Notify, type Platform } from "./store";
import { applyTheme, initialTheme, type Theme } from "./theme";
import type { Ctx, Queue, UserRole } from "./types";

const TITLES: Record<View, [string, string, string]> = {
  queue: ["Priority", "queue", "Priority queue"],
  jobs: ["My", "jobs", "My jobs"],
  review: ["Signal", "review", "Review"],
  map: ["Network", "map", "Map"],
  cases: ["Case", "workflow", "Cases"],
  alerts: ["System", "alerts", "Alerts"],
  system: ["Feeds", "and roles", "Feeds and roles"],
};

/** theme, notifications and the data source; the screens live in Workspace */
export default function App() {
  const [theme, setTheme] = useState<Theme>(initialTheme);
  // applied in the handler, not an effect: child effects (the map repaint) run first and must see the new colours
  const toggleTheme = () => { const next: Theme = theme === "dark" ? "light" : "dark"; applyTheme(next); setTheme(next); };
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seq = useRef(0);
  const notify: Notify = useCallback((text, kind = "info") => {
    const id = ++seq.current;
    setToasts((t) => [...t.slice(-3), { id, text, kind }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "error" ? 7000 : 4500);
  }, []);
  const platform = usePlatform(notify);

  return (
    <>
      {platform.q && platform.ctx ? (
        <CtxContext.Provider value={platform.ctx}>
          <Workspace platform={platform} q0={platform.q} ctx={platform.ctx} theme={theme} onTheme={toggleTheme} />
        </CtxContext.Provider>
      ) : (
        <div className="splash" role="status">
          <span className="mk"><Droplets className="ico" /></span>
          <div className="hi">NRW Command</div>
          <div className="muted">Connecting to the control-room API…</div>
          <span className="spinner" aria-hidden />
        </div>
      )}
      <Toasts items={toasts} onClose={(id) => setToasts((t) => t.filter((x) => x.id !== id))} />
    </>
  );
}

function Workspace({ platform, q0, ctx, theme, onTheme }: { platform: Platform; q0: Queue; ctx: Ctx; theme: Theme; onTheme: () => void }) {
  const live = platform.mode === "live";
  const [view, setView] = useState<View>("queue");
  const [down, setDown] = useState<string[]>([]); // snapshot-only simulation
  const [user, setUser] = useState<UserRole>("coordinator");
  const [selected, setSelected] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [filter, setFilter] = useState("all");
  const [text, setText] = useState("");
  const [drawer, setDrawer] = useState<{ dma: string; tab: DrawerTab; focus?: "assign" | "escalate" } | null>(null);
  const prevRanks = useRef<Map<string, number>>(new Map());
  const [deltas, setDeltas] = useState<Map<string, number>>(new Map());
  const searchRef = useRef<HTMLInputElement>(null);
  const rowRefs = useRef(new Map<string, HTMLDivElement>());
  const scenario = platform.scenario;

  const q = useMemo(() => (live ? q0 : applySimulation(q0, down)), [q0, down, live]);
  const loadedAt = useRef(Date.now());
  useEffect(() => { loadedAt.current = Date.now(); }, [scenario]);
  const simNow = useCallback(() => new Date(Date.parse(q.now) + (Date.now() - loadedAt.current)).toISOString().replace(/\.\d+Z$/, "Z"), [q.now]);
  const localCases = useLocalCases(simNow);
  const api: CasesApi = live ? platform.liveCases : localCases;
  const crews = ctx.crews;

  useEffect(() => {
    const d = new Map<string, number>();
    for (const it of q.items) { const b = prevRanks.current.get(it.dma_id); if (b && b !== it.rank) d.set(it.dma_id, b - it.rank); }
    if (d.size || prevRanks.current.size === 0 || q.items.some((i) => !prevRanks.current.has(i.dma_id))) setDeltas(d);
    prevRanks.current = new Map(q.items.map((i) => [i.dma_id, i.rank]));
  }, [q]);
  // snapshot only: scenario E closes WO-8831 locally (live, the backend does it during the replay)
  useEffect(() => { if (!live && scenario === "e") localCases.applyScenarioE(); }, [scenario, live]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!selected || !q.items.some((i) => i.dma_id === selected)) setSelected(q.items[0]?.dma_id ?? null); }, [q, selected]);
  const switchUser = (u: UserRole) => { setUser(u); setView(HOME[u]); setDrawer(null); setPendingSelect(true); };
  const [pendingSelect, setPendingSelect] = useState(false);

  const chips = useMemo(() => feedChips(q, ctx, live ? [] : down), [q, ctx, down, live]);
  const visible = q.items.filter((it) => matches(it, filter, text));
  const attention = visible.filter(needsAttention);
  const normal = visible.filter((i) => !needsAttention(i));
  const sel = q.items.find((i) => i.dma_id === selected) ?? null;
  const names = Object.fromEntries(q.items.map((i) => [i.dma_id, i.name]));
  const byDma = new Map(q.items.map((i) => [i.dma_id, i]));
  // crew lead: cases owned by this lead or assigned to one of their crews, open jobs first
  const crewActor = USER_ROLE.crew_lead.actor;
  const ORDER = ["assigned", "acknowledged", "in_progress", "escalated", "new", "closed"];
  const myJobs = api.cases
    .filter((c) => c.owner_role === crewActor || crews.find((cr) => cr.crew_id === c.crew_id)?.assignee_role === crewActor)
    .sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status));
  const reviewList = q.items.filter((i) => needsReview(i) && matches(i, "all", text));
  const viewList = view === "jobs" ? myJobs.map((c) => c.dma_id) : view === "review" ? reviewList.map((i) => i.dma_id) : [...attention, ...normal].map((i) => i.dma_id);

  const openCase = useCallback(async (dma: string, focus?: "assign" | "escalate") => {
    const ex = api.byDma(dma);
    setSelected(dma);
    if (!ex || ex.status === "closed") await api.open(dma, USER_ROLE[user].actor);
    setDrawer({ dma, tab: "case", focus });
  }, [api, user]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      // text entry keeps its keys (Escape just leaves the field); checkboxes and buttons do not
      const typing = t.tagName === "TEXTAREA" || t.tagName === "SELECT" || (t.tagName === "INPUT" && !["checkbox", "radio", "button"].includes((t as HTMLInputElement).type));
      if (typing) { if (e.key === "Escape") t.blur(); return; }
      if (e.key === "Escape") { setDrawer(null); return; }
      if (drawer || !["queue", "jobs", "review"].includes(view)) return;
      const order = viewList.map((d) => ({ dma_id: d }));
      const i = order.findIndex((x) => x.dma_id === selected);
      if (e.key === "/") { e.preventDefault(); searchRef.current?.focus(); }
      else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const n = order[Math.min(order.length - 1, Math.max(0, i + (e.key === "ArrowDown" ? 1 : -1)))];
        if (n) { setSelected(n.dma_id); rowRefs.current.get(n.dma_id)?.scrollIntoView({ block: "nearest" }); }
      } else if (e.key === "Enter" && selected) void openCase(selected);
      else if (e.key.toLowerCase() === "a" && selected) void openCase(selected, "assign");
      else if (e.key.toLowerCase() === "e" && selected) void openCase(selected, "escalate");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [viewList.join(), selected, drawer, view, openCase]); // eslint-disable-line react-hooks/exhaustive-deps

  // landing on a role view selects its first item
  useEffect(() => {
    if (!["jobs", "review"].includes(view)) return;
    if (pendingSelect || !viewList.includes(selected ?? "")) { if (viewList[0]) setSelected(viewList[0]); setPendingSelect(false); }
  }, [view, viewList.join()]); // eslint-disable-line react-hooks/exhaustive-deps

  // headline figures for the subtitle
  const openCases = api.cases.filter((c) => c.status !== "closed");
  const busy = new Map<string, number>();
  for (const c of openCases) if (c.crew_id) busy.set(c.crew_id, (busy.get(c.crew_id) ?? 0) + 1);
  const crewsFree = freeCrews(crews, q.now, busy).length;
  const loss = q.items.filter((i) => i.nrw_band_kl_day && (i.patterns.includes("night_flow_uplift") || i.patterns.includes("loss_widening")));
  const nrw = loss.length ? `${Math.round(loss.reduce((a, i) => a + i.nrw_band_kl_day![0], 0))}–${Math.round(loss.reduce((a, i) => a + i.nrw_band_kl_day![1], 0))} kL/day` : null;
  const needDecision = q.items.filter(needsAttention).length;

  const events = useMemo(() => {
    const ev: { ts: string; text: string; dma?: string }[] = [];
    for (const it of q.items) {
      for (const c of it.caveats) if (!c.startsWith("Baseline is mostly")) ev.push({ ts: isoFind(c) ?? q.now, text: `${it.name}: ${prettyTimes(c)}`, dma: it.dma_id });
      for (const c of it.conflicts) ev.push({ ts: q.now, text: `${it.name}: ${c}`, dma: it.dma_id });
    }
    for (const [dma, d] of deltas) ev.push({ ts: q.now, text: `${names[dma]} moved ${d > 0 ? "up" : "down"} ${Math.abs(d)} in rank`, dma });
    for (const c of api.cases) { const e = c.timeline[c.timeline.length - 1]; if (e && (e.to === "escalated" || e.to === "closed")) ev.push({ ts: e.ts, text: `${c.id} ${e.to}: ${names[c.dma_id] ?? c.dma_id}`, dma: c.dma_id }); }
    return ev.sort((a, b) => b.ts.localeCompare(a.ts));
  }, [q, deltas, api.cases]); // eslint-disable-line react-hooks/exhaustive-deps

  const pick = (dma?: string) => { if (dma) { setSelected(dma); setView("queue"); } };
  const [ta, tb, crumb] = TITLES[view];
  const roleDown = live ? q.disabled_roles : down.filter((r) => r !== "ranker");
  const fallback = rankerDown(q, live ? [] : down);
  const pressure = chips.find((c) => c.key === "pressure");
  const scada = chips.find((c) => c.key === "scada");
  const since = isoFind(q.items.flatMap((i) => i.caveats).find((c) => !!isoFind(c)) ?? "");

  const rail = (
    <aside className="rail">
      <div className="card mapcard">
        <div className="card-h"><h3 className="grow">Network</h3>{sel && <TierTag tier={tierOf(sel.rank_score)} />}</div>
        <MapCanvas q={q} theme={theme} selected={selected} hovered={hovered} onSelect={setSelected} onHover={setHovered} />
      </div>
      {sel && (
        <div className="card">
          <div className="card-h"><h3 className="grow ellipsis">{sel.name}</h3><button className="btn sm" onClick={() => setDrawer({ dma: sel.dma_id, tab: "evidence" })}>Evidence</button></div>
          <div className="card-b"><TrendChart it={sel} q={q} compact /></div>
        </div>
      )}
      {sel && (
        <div className="card">
          <div className="card-h"><h3 className="grow">Signal agreement</h3>{isStale(sel) && <span className="mono" style={{ fontSize: 11, color: "var(--feed-stale)" }}>partial</span>}</div>
          <div className="card-b"><Signals it={sel} /></div>
        </div>
      )}
    </aside>
  );

  const connection = platform.lost ? (
    <div className="notice offline"><CloudOff className="ico" style={{ color: "var(--feed-offline)" }} /><span className="grow"><b>Connection to the API lost.</b> Showing the last data received at {new Date(platform.syncedAt).toLocaleTimeString()}. Actions are paused until it is back</span><button className="btn sm" onClick={() => void platform.reconnect()}>Retry</button></div>
  ) : !live ? (
    <div className="notice stale"><CloudOff className="ico" style={{ color: "var(--feed-stale)" }} /><span className="grow"><b>Offline snapshot.</b> The backend is not reachable, so the screens use bundled data. Replays, cases and role switches stay in this browser</span><button className="btn sm" onClick={() => void platform.reconnect()}>Connect</button></div>
  ) : null;

  const notice = fallback ? (
    <div className="notice offline"><OctagonAlert className="ico" style={{ color: "var(--feed-offline)" }} /><span><b>Ranking model unavailable.</b> The queue uses the fallback rule ranker{live && q.fallback_reason ? <> ({q.fallback_reason})</> : null}. Every item needs manual review, and no crew is sent automatically</span></div>
  ) : (pressure?.state !== "live" || scada?.state !== "live" || roleDown.length) ? (
    <div className={`notice ${pressure?.state === "offline" || roleDown.length ? "offline" : "stale"}`}>
      <TriangleAlert className="ico" style={{ color: "var(--feed-stale)" }} />
      <span className="grow">
        {pressure?.state !== "live" && <><b>Pressure feed {pressure?.detail.split(" · ").slice(0, 2).join(", ")}</b>{" · "}</>}
        {scada?.state !== "live" && <><b>metrics stale in {scada?.dmas.length} DMAs</b>{" · "}</>}
        {roleDown.length > 0 && <><b>{roleDown.map((r) => ROLE_LABEL[r]).join(", ")} down</b>{" · "}</>}
        affected DMAs keep their last live values, lower confidence and need review
      </span>
      {since && <span className="mono faint">since {hhmm(since)} UTC</span>}
    </div>
  ) : null;

  return (
    <div className="frame">
      <Sidebar view={view} onView={setView} user={user} onUser={switchUser} api={api} counts={{ queue: needDecision, jobs: myJobs.filter((c) => c.status !== "closed").length, review: q.items.filter(needsReview).length, cases: openCases.length, alerts: events.length }} />
      <div className="main">
        <TopBar title={crumb} q={q} scenario={scenario} onScenario={platform.setScenario} chips={chips} onFeeds={() => setView("system")} alerts={events.length} onAlerts={() => setView("alerts")}
          mode={platform.mode} lost={platform.lost} syncedAt={platform.syncedAt} busy={!!platform.busy} theme={theme} onTheme={onTheme} onReconnect={() => void platform.reconnect()}
          onAdvance={(h) => void platform.advanceClock(h)} />
        <div className="page" aria-busy={!!platform.busy}>
          <PageTitle a={ta} b={tb} sub={view === "queue" ? (
            <><b>{needDecision} of {q.items.length} DMAs</b> need a decision · <b>{crewsFree} of {crews.length}</b> crews free now{nrw ? <> · estimated <b>{nrw}</b> suspected loss</> : null}</>
          ) : view === "jobs" ? (
            <><b>{myJobs.filter((c) => ["assigned", "acknowledged"].includes(c.status)).length} waiting</b> for you · <b>{myJobs.filter((c) => c.status === "in_progress").length}</b> in progress · crew lead <span className="mono">{crewActor}</span></>
          ) : view === "review" ? (
            <><b>{reviewList.length} {reviewList.length === 1 ? "item needs" : "items need"}</b> an analyst check · <b>{q.items.filter((i) => i.conflicts.length).length}</b> with conflicting signals · <b>{q.items.filter((i) => i.patterns.includes("billing_artifact")).length}</b> possible billing artifacts · <b>{q.items.filter(isStale).length}</b> on stale data</>
          ) : view === "map" ? <>Priority by DMA. Dashed outlines mark DMAs whose feed is stale</>
            : view === "cases" ? <><b>{openCases.length} open</b> · every transition is written to the audit trail{live ? " on the server" : ""}</>
            : view === "alerts" ? <>Newest first. Select one to open the DMA</>
            : <>Ingest <b>{q.global_ingest_status}</b> · ranker <b>{q.ranker_version || "—"}</b>{live ? <> · source <b>{q.source}</b></> : null}</>} />

          {connection}
          {["queue", "map", "jobs", "review"].includes(view) && notice}

          {view === "queue" && (
            <>
              <div className="row" style={{ flexWrap: "wrap" }}>
                {FILTERS.map(([k, l]) => <button key={k} className={`pill ${filter === k ? "on" : ""}`} onClick={() => setFilter(k)}>{l}</button>)}
                <span className="grow" />
                <label className="search" title="Keys: ↑ ↓ move · Enter case · A assign · E escalate"><Search className="ico sm" /><input ref={searchRef} value={text} onChange={(e) => setText(e.target.value)} placeholder="Search DMA" aria-label="Search DMA" /><span className="kbd">/</span></label>
              </div>
              <div className="overview">
                <div className="card list" role="listbox" aria-label="Ranked DMAs">
                  {attention.map((it) => (
                    <QueueRow key={it.dma_id} ref={(el) => { if (el) rowRefs.current.set(it.dma_id, el); }} it={it} delta={deltas.get(it.dma_id) ?? null}
                      sel={it.dma_id === selected} c={api.byDma(it.dma_id)} onSelect={() => setSelected(it.dma_id)} onHover={(h) => setHovered(h ? it.dma_id : null)}
                      onDetails={() => setDrawer({ dma: it.dma_id, tab: "why" })} onCase={() => void openCase(it.dma_id, it.review_required ? undefined : "assign")} />
                  ))}
                  {!visible.length && <div className="empty">No DMA matches this filter</div>}
                  <NormalGroup items={normal} selected={selected} onSelect={setSelected} />
                </div>
                {rail}
              </div>
            </>
          )}

          {view === "jobs" && (
            <div className="overview">
              <div className="card list" role="listbox" aria-label="My jobs">
                {myJobs.map((c) => (
                  <JobRow key={c.id} ref={(el) => { if (el) rowRefs.current.set(c.dma_id, el); }} c={c} it={byDma.get(c.dma_id)} sel={c.dma_id === selected}
                    onSelect={() => setSelected(c.dma_id)} onOpen={() => setDrawer({ dma: c.dma_id, tab: "case" })}
                    onAdvance={() => void (c.status === "assigned" ? api.acknowledge(c.id, crewActor) : api.start(c.id, crewActor))} />
                ))}
                {!myJobs.length && <div className="empty">No jobs assigned to your crew yet. The coordinator assigns them from the priority queue</div>}
              </div>
              {rail}
            </div>
          )}

          {view === "review" && (
            <div className="overview">
              <div className="card list" role="listbox" aria-label="Review list">
                {reviewList.map((it) => (
                  <QueueRow key={it.dma_id} mode="review" ref={(el) => { if (el) rowRefs.current.set(it.dma_id, el); }} it={it} delta={null}
                    sel={it.dma_id === selected} c={api.byDma(it.dma_id)} onSelect={() => setSelected(it.dma_id)} onHover={(h) => setHovered(h ? it.dma_id : null)}
                    onDetails={() => setDrawer({ dma: it.dma_id, tab: "evidence" })} onCase={() => void openCase(it.dma_id)} />
                ))}
                {!reviewList.length && <div className="empty">Nothing needs an analyst check in this snapshot</div>}
              </div>
              {rail}
            </div>
          )}

          {view === "map" && <MapCanvas big q={q} theme={theme} selected={selected} hovered={hovered} onSelect={(d) => { setSelected(d); setDrawer({ dma: d, tab: "why" }); }} onHover={setHovered} />}
          {view === "cases" && <CasesView api={api} names={names} onOpen={(dma) => { setSelected(dma); setDrawer({ dma, tab: "case" }); }} />}
          {view === "alerts" && <AlertsView events={events} onPick={pick} />}
          {view === "system" && (
            <SystemView q={q} chips={chips} live={live} down={live ? q.disabled_roles : down} onRecover={() => void platform.recoverFeeds()}
              onToggle={(r) => (live ? void platform.setRoleUp(r, r === "ranker" ? q.source === "fallback" : q.disabled_roles.includes(r)) : setDown((d) => (d.includes(r) ? d.filter((x) => x !== r) : [...d, r])))} />
          )}
        </div>
        {platform.busy && <Busy label={platform.busy} />}
      </div>
      {drawer && q.items.find((i) => i.dma_id === drawer.dma) && (
        <Drawer it={q.items.find((i) => i.dma_id === drawer.dma)!} q={q} c={api.byDma(drawer.dma)} api={api} user={user} tab={drawer.tab} focus={drawer.focus}
          onTab={(t) => setDrawer((d) => d && { ...d, tab: t })} onOpenCase={() => void openCase(drawer.dma)} onClose={() => setDrawer(null)} />
      )}
    </div>
  );
}

/** replays re-seed the database: show progress so a 20 s wait does not look like a hang */
function Busy({ label }: { label: string }) {
  const [sec, setSec] = useState(0);
  useEffect(() => { const t = setInterval(() => setSec((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  return (
    <div className="busy" role="status">
      <span className="spinner" aria-hidden /><span>{label}…</span>
      <span className="faint mono">{sec}s{sec >= 4 ? " · re-seeding the database" : ""}</span>
    </div>
  );
}
