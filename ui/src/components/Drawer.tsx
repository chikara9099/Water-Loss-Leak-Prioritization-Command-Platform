import { Download, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { CasesApi } from "../cases";
import { freeCrews, hhmm, sensorFor, tierOf } from "../data";
import { ANALYST_RESOLUTIONS, RESOLUTIONS, STATUS_LABEL, USER_ROLE } from "../labels";
import { useCtx } from "../store";
import type { Case, Queue, QueueItem, UserRole } from "../types";
import { AsOf, ConfidenceMeter, StatusPill, TierTag } from "./bits";
import { AlertText, Evidence, Why } from "./Detail";

export type DrawerTab = "why" | "evidence" | "alert" | "case";

export function Drawer(props: {
  it: QueueItem; q: Queue; c?: Case; api: CasesApi; user: UserRole; tab: DrawerTab; focus?: "assign" | "escalate";
  onTab: (t: DrawerTab) => void; onOpenCase: () => void; onClose: () => void;
}) {
  const { it, q, c, tab } = props;
  const ctx = useCtx();
  const sensor = sensorFor(ctx, it.dma_id);
  const stale = it.patterns.includes("stale_data") || !!sensor;
  return (
    <>
      <div className="scrim" onClick={props.onClose} />
      <aside className="drawer" role="dialog" aria-label={`${it.name} details`}>
        <div className="dhead">
          <div className="row">
            <span className="mono muted">#{it.rank} · {it.dma_id}</span>
            <span className="grow" />
            <button className="icobtn sm" onClick={props.onClose} aria-label="Close"><X className="ico sm" /></button>
          </div>
          <h2>{it.name}</h2>
          <div className="row" style={{ flexWrap: "wrap", gap: 12 }}>
            <TierTag tier={tierOf(it.rank_score)} />
            <ConfidenceMeter band={it.confidence_band} value={it.confidence} why={it.caveats} hatched={stale} />
            {c && <StatusPill status={c.status} />}
            {it.review_required && <StatusPill status="review" />}
          </div>
          <AsOf iso={sensor ? sensor.last_live_at : it.as_of ?? q.now} state={sensor ? (sensor.feed_status as "stale" | "offline") : stale ? "stale" : "live"} frozen={!!sensor} />
        </div>
        <div className="tabs seg" style={{ margin: "0 24px 12px", alignSelf: "flex-start", padding: 3 }} role="tablist">
          {([["why", "Why"], ["evidence", "Evidence"], ["alert", "Alert"], ["case", "Case"]] as [DrawerTab, string][]).map(([k, l]) => (
            <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""} onClick={() => (k === "case" && !c ? props.onOpenCase() : props.onTab(k))}>{l}</button>
          ))}
        </div>
        <div className="dbody">
          {tab === "why" && <Why it={it} />}
          {tab === "evidence" && <Evidence it={it} q={q} />}
          {tab === "alert" && <AlertText it={it} />}
          {tab === "case" && c && <CasePanel key={c.id} c={c} it={it} now={q.now} api={props.api} user={props.user} focus={props.focus} />}
          {tab === "case" && !c && <div className="empty"><span className="spinner" aria-hidden /> Opening a case…</div>}
          <div className="versions"><span>{it.policy_version}</span><span>{it.ranker_version}</span><span>{it.model_version}</span><span>{it.explain_version}</span>
            {it.simulated?.length ? <span style={{ color: "var(--feed-offline)" }}>simulated: {it.simulated.join(", ")} down</span> : null}</div>
        </div>
      </aside>
    </>
  );
}

function CasePanel({ c, it, now, api, user, focus }: { c: Case; it: QueueItem; now: string; api: CasesApi; user: UserRole; focus?: "assign" | "escalate" }) {
  const { crews } = useCtx();
  const actor = USER_ROLE[user].actor;
  const busy = new Map<string, number>();
  for (const x of api.cases) if (x.crew_id && x.status !== "closed" && x.id !== c.id) busy.set(x.crew_id, (busy.get(x.crew_id) ?? 0) + 1);
  const free = freeCrews(crews, now, busy);
  const [crew, setCrew] = useState(it.suggested_crew && free.some((f) => f.crew_id === it.suggested_crew) ? it.suggested_crew : free[0]?.crew_id ?? "");
  const [code, setCode] = useState("");
  const [note, setNote] = useState("");
  const assignRef = useRef<HTMLSelectElement>(null);
  const noteRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { if (focus === "assign") assignRef.current?.focus(); if (focus === "escalate") noteRef.current?.focus(); }, [focus]);
  const needsReview = (c.review_required ?? it.review_required) && !c.review_acknowledged;
  // keep the crew choice valid when the list of free crews changes (another assignment, a poll)
  useEffect(() => { if (crew && !free.some((f) => f.crew_id === crew)) setCrew(free[0]?.crew_id ?? ""); }, [free.map((f) => f.crew_id).join()]); // eslint-disable-line react-hooks/exhaustive-deps
  const open = c.status !== "closed";
  const isCoord = user === "coordinator";
  const isCrew = user === "crew_lead";
  const crewObj = crews.find((x) => x.crew_id === crew);
  return (
    <>
      <section className="sec">
        <h4><span className="grow">{c.id}{c.wo_id ? ` · ${c.wo_id}` : ""}</span><span>acting as <span className="hi">{USER_ROLE[user].label}</span></span></h4>
        <div className="tile row" style={{ gap: 16 }}>
          <div className="grow"><div className="faint" style={{ fontSize: 11 }}>Owner</div><div className="hi">{c.owner_role ?? "Unassigned"}</div></div>
          <div className="grow"><div className="faint" style={{ fontSize: 11 }}>Crew</div><div className="hi mono">{c.crew_id ?? "—"}</div></div>
          <div className="grow"><div className="faint" style={{ fontSize: 11 }}>Status</div><StatusPill status={c.status} /></div>
        </div>
      </section>
      {open && (
        <section className="sec" style={{ display: "grid", gap: 12 }}>
          <h4>Actions</h4>
          {needsReview && (
            <label className="check">
              <input type="checkbox" onChange={(e) => { if (e.target.checked) void api.ackReview(c.id, actor); }} />
              <span><span className="hi">Review required.</span> Confidence is {it.confidence_band} and the evidence has caveats. I have checked both before a crew is sent</span>
            </label>
          )}
          {isCoord && ["new", "escalated"].includes(c.status) && (
            <div className="row" style={{ alignItems: "flex-end" }}>
              <label className="field grow">Crew
                <select ref={assignRef} value={crew} onChange={(e) => setCrew(e.target.value)}>
                  {free.length === 0 && <option value="">No crew free this shift</option>}
                  {free.map((f) => <option key={f.crew_id} value={f.crew_id}>{f.crew_name}{f.crew_id === it.suggested_crew ? " · suggested" : ""}</option>)}
                </select>
              </label>
              <button className="btn-glow" disabled={needsReview || !crew} title={needsReview ? "Tick the review box first" : undefined} onClick={() => { if (crewObj) void api.assign(c.id, actor, crew, crewObj.assignee_role); }}>Assign</button>
            </div>
          )}
          <div className="row" style={{ flexWrap: "wrap" }}>
            {isCrew && c.status === "assigned" && <button className="btn-glow" onClick={() => api.acknowledge(c.id, actor)}>Acknowledge</button>}
            {isCrew && c.status === "acknowledged" && <button className="btn-glow" onClick={() => api.start(c.id, actor)}>Start field work</button>}
            {!isCoord && !isCrew && <span className="muted" style={{ fontSize: 12 }}>Analysts can add notes and close with a data resolution</span>}
            {isCoord && ["assigned", "acknowledged", "in_progress"].includes(c.status) && <span className="muted" style={{ fontSize: 12 }}>Next: <span className="hi">{c.owner_role ?? "the crew lead"}</span> {c.status === "assigned" ? "acknowledges" : c.status === "acknowledged" ? "starts field work" : "reports back"}. Switch "Acting as" to continue</span>}
            {isCrew && ["new", "escalated"].includes(c.status) && <span className="muted" style={{ fontSize: 12 }}>Waiting for the coordinator to assign a crew</span>}
          </div>
          <label className="field">Note<textarea ref={noteRef} value={note} onChange={(e) => setNote(e.target.value)} placeholder="What you saw or decided" /></label>
          <div className="row" style={{ flexWrap: "wrap" }}>
            <button className="btn sm" disabled={!note.trim()} onClick={() => { api.note(c.id, actor, note); setNote(""); }}>Add note</button>
            {c.status !== "escalated" && (isCoord || isCrew) && (
              <button className="btn sm warn" onClick={() => { if (note.trim()) { api.escalate(c.id, actor, note); setNote(""); } else noteRef.current?.focus(); }} title="Write a note first">Escalate</button>
            )}
          </div>
          <div className="row" style={{ alignItems: "flex-end" }}>
            <label className="field grow">Close with resolution
              <select value={code} onChange={(e) => setCode(e.target.value)}>
                <option value="">Choose a resolution</option>
                {RESOLUTIONS.filter(([k]) => (user === "analyst" ? ANALYST_RESOLUTIONS.includes(k) : true)).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
            </label>
            <button className="btn" disabled={!code} onClick={() => { api.close(c.id, actor, code, note); setNote(""); setCode(""); }}>Close case</button>
          </div>
        </section>
      )}
      <section className="sec">
        <h4><span className="grow">Audit timeline</span><button className="btn sm" onClick={() => void api.exportCsv()}><Download className="ico sm" />Export</button></h4>
        <ol className="timeline">
          {[...c.timeline].reverse().map((e, k) => (
            <li key={k}>
              <div><span className="who">{e.actor}</span> {e.action}</div>
              {e.from && e.to && <div>{STATUS_LABEL[e.from]} → <span className="hi">{STATUS_LABEL[e.to]}</span></div>}
              {e.note && <div className="hi">{e.note}</div>}
              <div className="mono faint" style={{ fontSize: 11 }}>{e.ts.slice(0, 10)} · {hhmm(e.ts)} UTC · {hhmm(e.ts, 6)} Dhaka</div>
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}
