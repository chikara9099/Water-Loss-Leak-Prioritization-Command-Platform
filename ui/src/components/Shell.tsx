import { Activity, Bell, ClipboardCheck, ScanSearch, CalendarClock, ChevronDown, FastForward, Download, Droplets, FolderKanban, History, LayoutList, ListTree, Map as MapIcon, Moon, RotateCcw, Sun } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import type { CasesApi } from "../cases";
import { dayLabel, hhmm, ROLES } from "../data";
import { ROLE_LABEL, SCENARIOS, STATUS_LABEL, USER_ROLE } from "../labels";
import type { Theme } from "../theme";
import type { DataMode, FeedChip, Queue, UserRole } from "../types";
import { StatusPill } from "./bits";

export type View = "queue" | "jobs" | "review" | "map" | "cases" | "alerts" | "system";

/** each role lands on the screen that answers its own question; every view stays reachable */
export const HOME: Record<UserRole, View> = { coordinator: "queue", crew_lead: "jobs", analyst: "review" };

export function Sidebar(props: { view: View; onView: (v: View) => void; counts: Partial<Record<View, number>>; user: UserRole; onUser: (u: UserRole) => void; api: CasesApi }) {
  const own: Record<UserRole, [View, string, typeof LayoutList][]> = {
    coordinator: [["queue", "Priority queue", LayoutList]],
    crew_lead: [["jobs", "My jobs", ClipboardCheck], ["queue", "Priority queue", LayoutList]],
    analyst: [["review", "Review", ScanSearch], ["queue", "Priority queue", LayoutList]],
  };
  const items: [View, string, typeof LayoutList][] = [
    ...own[props.user], ["map", "Map", MapIcon], ["cases", "Cases", FolderKanban],
    ["alerts", "Alerts", Bell], ["system", "Feeds and roles", Activity],
  ];
  return (
    <nav className="sidebar" aria-label="Main">
      <div className="logo"><span className="mk"><Droplets className="ico sm" /></span><span>NRW Command</span></div>
      {items.map(([k, l, Icon]) => (
        <button key={k} className={`nav ${props.view === k ? "on" : ""}`} onClick={() => props.onView(k)} aria-current={props.view === k}>
          <span className="c"><Icon className="ico sm" /></span><span className="lbl">{l}</span>
          {props.counts[k] != null && <span className="n">{props.counts[k]}</span>}
        </button>
      ))}
      <div className="side-foot">
        <label>Acting as
          <span className="pill" style={{ justifyContent: "space-between" }}>
            <select value={props.user} onChange={(e) => props.onUser(e.target.value as UserRole)} aria-label="Acting as">
              {Object.entries(USER_ROLE).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
            </select>
            <ChevronDown className="ico sm" />
          </span>
        </label>
        <button className="nav" onClick={props.api.exportCsv}><span className="c"><Download className="ico sm" /></span><span className="lbl">Export audit</span></button>
        <button className="nav" onClick={props.api.reset} title="Reset cases to the starter work orders"><span className="c"><RotateCcw className="ico sm" /></span><span className="lbl">Reset demo</span></button>
      </div>
    </nav>
  );
}

export function TopBar(props: {
  title: string; q: Queue; scenario: string; onScenario: (s: string) => void; chips: FeedChip[]; onFeeds: () => void; alerts: number; onAlerts: () => void;
  mode: DataMode; lost: boolean; syncedAt: number; busy: boolean; theme: Theme; onTheme: () => void; onReconnect: () => void; onAdvance?: (hours: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const menuRef = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!menuRef.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  const cur = SCENARIOS.find((s) => s.id === props.scenario);
  const curLabel = !cur ? props.q.scenarios.map((x) => x.toUpperCase()).join(" + ") : cur.id === "baseline" ? "Baseline" : `${cur.short} · ${cur.label}`;
  const live = props.mode === "live";
  const worst = props.chips.some((c) => c.state === "offline") ? "offline" : props.chips.some((c) => c.state === "stale") ? "stale" : "live";
  const down = props.chips.filter((c) => c.state !== "live").length;
  return (
    <header className="topbar">
      <div className="crumbs"><ListTree className="ico sm" />Control room<span className="sep">/</span><span className="hi">{props.title}</span></div>
      <span className="grow" />
      <span className="rel" ref={menuRef}>
        <button className="pill" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-haspopup="menu" title="Replay scenario" disabled={props.busy}>
          <History className="ico sm" style={{ color: "var(--accent-2)" }} />Replay <b>{curLabel}</b><ChevronDown className="ico sm" />
        </button>
        {open && (
          <div className="menu" role="menu">
            <div className="menu-h">{live ? "Replays on the server: fresh baseline, then the scenario. Cases start over" : "Offline snapshot: switches the bundled queue"}</div>
            {SCENARIOS.map((s) => (
              <button key={s.id} role="menuitem" className={s.id === props.scenario ? "on" : ""} onClick={() => { props.onScenario(s.id); setOpen(false); }}>
                <span className="k">{s.short}</span><span><span className="hi">{s.label}</span><br />{s.desc}</span>
              </button>
            ))}
          </div>
        )}
      </span>
      <span className="pill clock" title={"Simulated time, not the wall clock. The data pack is a fixed recording, so “now” is set to its end and every age (feed staleness, SLA, evidence decay) is measured from it. Replaying a scenario sets it back."}>
        <CalendarClock className="ico sm" /><span className="sim">Sim</span>
        <b>{dayLabel(props.q.now)} {hhmm(props.q.now)}</b> UTC · <b>{hhmm(props.q.now, 6)}</b> Dhaka
        {live && props.onAdvance && (
          <button className="pill-btn" onClick={() => props.onAdvance!(1)} disabled={props.busy}
            title="Advance sim time by 1 hour: stale feeds age, old evidence fades, the queue re-ranks" aria-label="Advance simulated time by 1 hour">
            <FastForward className="ico xs" />1h
          </button>
        )}
      </span>
      <button className="pill" onClick={props.onFeeds} title="Feed health">
        <span className={`dot ${worst}`} />{down ? <b>{down} feed{down > 1 ? "s" : ""} degraded</b> : "All feeds live"}
      </button>
      <Connection mode={props.mode} lost={props.lost} syncedAt={props.syncedAt} onReconnect={props.onReconnect} />
      <button className="icobtn" onClick={props.onTheme} aria-label={props.theme === "dark" ? "Switch to light theme" : "Switch to dark theme"} title={props.theme === "dark" ? "Light theme" : "Dark theme"}>
        {props.theme === "dark" ? <Sun className="ico" /> : <Moon className="ico" />}
      </button>
      <button className="icobtn" onClick={props.onAlerts} aria-label={`${props.alerts} alerts`}><Bell className="ico" />{props.alerts > 0 && <span className="badge" />}</button>
    </header>
  );
}

/** where the data comes from: live API (with last sync), lost connection, or the offline snapshot */
function Connection({ mode, lost, syncedAt, onReconnect }: { mode: DataMode; lost: boolean; syncedAt: number; onReconnect: () => void }) {
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 5000); return () => clearInterval(t); }, []);
  if (mode === "live" && !lost) {
    const s = Math.max(0, Math.round((Date.now() - syncedAt) / 1000));
    return <span className="pill" title="Connected to the backend API, refreshed every 10 s"><span className="dot live pulse" />API live<span className="faint">{s < 5 ? "now" : `${s}s ago`}</span></span>;
  }
  return (
    <button className="pill" onClick={onReconnect} title="Try the backend again">
      <span className={`dot ${lost ? "offline" : "stale"}`} /><b>{lost ? "API lost" : "Snapshot"}</b><span className="faint">retry</span>
    </button>
  );
}

export function PageTitle({ a, b, sub }: { a: string; b: string; sub?: ReactNode }) {
  return <div><h1 className="title"><span className="g">{a}</span> {b}</h1>{sub && <p className="subtitle">{sub}</p>}</div>;
}

export function CasesView({ api, names, onOpen }: { api: CasesApi; names: Record<string, string>; onOpen: (dma: string) => void }) {
  const list = [...api.cases].sort((a, b) => Number(a.status === "closed") - Number(b.status === "closed"));
  return (
    <div className="card list">
      {list.map((c) => {
        const last = c.timeline[c.timeline.length - 1];
        return (
          <div key={c.id} className="qrow" onClick={() => onOpen(c.dma_id)}>
            <span className="rk" title={c.id}>{c.id.replace(/\D/g, "").slice(-2).padStart(2, "0")}</span>
            <span className="nm ellipsis">{names[c.dma_id] ?? c.dma_id}</span>
            <StatusPill status={c.status} />
            <div className="sub">
              <span className="mono">{c.id}{c.wo_id ? ` · ${c.wo_id}` : ""}</span>
              <span>owner <span className="hi">{c.owner_role ?? "unassigned"}</span></span>
              <span className="ellipsis grow">{last ? `${last.action}${last.to ? ` → ${STATUS_LABEL[last.to]}` : ""} · ${hhmm(last.ts)} UTC` : ""}</span>
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function AlertsView({ events, onPick }: { events: { ts: string; text: string; dma?: string }[]; onPick: (dma?: string) => void }) {
  if (!events.length) return <div className="card empty">No alerts in this snapshot</div>;
  return (
    <div className="card">
      {events.map((e, k) => (
        <div key={k} className="evrow" onClick={() => onPick(e.dma)}>
          <span className="mono acc">{dayLabel(e.ts)} · {hhmm(e.ts)} UTC</span><span className="hi">{e.text}</span>
        </div>
      ))}
    </div>
  );
}

export function SystemView({ q, chips, down, live, onToggle, onRecover }: { q: Queue; chips: FeedChip[]; down: string[]; live: boolean; onToggle: (r: string) => void; onRecover?: () => void }) {
  const feedsDown = q.global_ingest_status !== "ok" || chips.some((c) => c.key !== "models" && c.state !== "live");
  return (
    <>
      {live && onRecover && feedsDown && (
        <div className="card">
          <div className="card-h">
            <h3 className="grow">Pressure feeds degraded</h3>
            <button className="btn sm" onClick={onRecover} title="Every pressure sensor reports live again. Readings stay flagged stale until fresh data arrives">Recover feeds</button>
          </div>
          <div className="muted" style={{ fontSize: 12, padding: "0 0 8px" }}>Recovery brings the sensors back; confidence comes back only partly until fresh readings replace the stale ones.</div>
        </div>
      )}
      <div className="grid2">
        {chips.map((c) => (
          <div key={c.key} className="card feedcard">
            <div className="row"><span className={`dot ${c.state}`} /><span className="muted">{c.label}</span></div>
            <div className="st">{c.state === "live" ? "Live" : c.state === "stale" ? "Stale" : c.key === "models" ? "Fallback" : "Offline"}</div>
            <div className="muted" style={{ fontSize: 12 }}>{c.detail}{c.dmas.length ? <> · <span className="hi">{c.dmas.join(", ")}</span></> : null}</div>
          </div>
        ))}
      </div>
      <div className="card">
        <div className="card-h"><h3 className="grow">Role health</h3><span className="muted" style={{ fontSize: 12 }}>{live ? "Switching a role off re-ranks the queue in the intel service" : "Simulate an outage for the resilience demo · changes this browser only"}</span></div>
        <div style={{ padding: "8px 0 4px" }}>
          {[...ROLES, "ranker"].map((r) => {
            const ranker = r === "ranker";
            const isDown = ranker ? q.source === "fallback" || down.includes(r) : down.includes(r) || q.disabled_roles.includes(r);
            return (
              <div key={r} className="rolerow">
                <span><span className="hi">{ranker ? "Ranking model (intel service)" : ROLE_LABEL[r]}</span><br /><span className="mono faint">{q.versions[r] ?? q.ranker_version}</span></span>
                <span style={{ color: isDown ? "var(--feed-offline)" : "var(--feed-live)", fontSize: 12 }}>{isDown ? (ranker ? "down · fallback" : "down") : "up"}</span>
                {live && ranker
                  ? <span className="mono faint" style={{ fontSize: 11 }} title="The whole intel service goes down, not one role">docker compose stop intel</span>
                  : <button className={`switch ${isDown ? "on" : ""}`} onClick={() => onToggle(r)} aria-pressed={isDown} aria-label={`${live ? "Switch" : "Simulate"} ${r} ${isDown ? "up" : "down"}`} />}
              </div>
            );
          })}
        </div>
      </div>
      <div className="versions">{Object.entries(q.versions).map(([k, v]) => <span key={k}>{k} {v}</span>)}<span>ingest {q.global_ingest_status}</span></div>
    </>
  );
}
