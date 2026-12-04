import { ArrowDown, ArrowUp, ArrowUpRight, ChevronDown, ChevronRight, Lock, PanelRightOpen, TriangleAlert } from "lucide-react";
import { forwardRef, useState } from "react";
import { fmtBand, hhmm, isoFind, reportCounts, tierOf } from "../data";
import { NEXT_STEP, PATTERN } from "../labels";
import type { Case, QueueItem } from "../types";
import { ConfidenceMeter, StatusPill, TierTag } from "./bits";

export const FILTERS = [
  ["all", "All"],
  ["review", "Needs review"],
  ["stale", "Stale data"],
] as const;

export function matches(it: QueueItem, f: string, text: string) {
  const t = text.trim().toLowerCase();
  if (t && !`${it.dma_id} ${it.name}`.toLowerCase().includes(t)) return false;
  if (f === "review") return it.review_required;
  if (f === "stale") return it.patterns.includes("stale_data") || it.roles_missing.length > 0;
  return true;
}

export const needsAttention = (it: QueueItem) => it.next_step !== "monitor" || it.review_required || it.patterns.length > 0;
export const isStale = (it: QueueItem) => it.patterns.includes("stale_data") || it.roles_missing.length > 0;

function shortCaveat(it: QueueItem) {
  const c = it.caveats.find((x) => !x.startsWith("Baseline is mostly"));
  if (!c) return null;
  const ts = isoFind(c);
  const off = /offline|unavailable/.test(c);
  const what = /^Pressure feed/.test(c) ? `Pressure ${off ? "offline" : "stale"}`
    : /^Metric/.test(c) ? "Metrics stale"
    : /fallback/.test(c) ? "Fallback ranker"
    : /role unavailable/.test(c) ? c.split(" (")[0]
    : c.split(":")[0];
  return { text: ts ? `${what} since ${hhmm(ts)} UTC` : what, off, frozen: !!ts };
}

/** one sentence, key numbers in white */
function Lead({ it }: { it: QueueItem }) {
  const nf = it.evidence.find((e) => e.startsWith("night_flow"))?.match(/\(([+-]\d+%)\)/)?.[1];
  const cons = it.evidence.find((e) => e.startsWith("metered"))?.match(/\(([+-]\d+%)\)/)?.[1];
  const r = reportCounts(it);
  const wo = it.evidence.find((e) => /^WO-\d+ .*(open|assigned)/.test(e))?.match(/^(WO-\d+).*?(\d+) days old/);
  const parts: JSX.Element[] = [];
  if (it.patterns.includes("billing_artifact") && cons) parts.push(<span key="b">Consumption <b>{cons}</b> while inflow stayed flat, which looks like a <b>billing batch</b></span>);
  else if (nf && Math.abs(parseInt(nf)) >= 5) parts.push(<span key="n">Night flow <b>{nf}</b> against the 28-day baseline</span>);
  if (r && r.raw >= 2) parts.push(<span key="r"><b>{r.raw} reports</b>, {r.incidents} independent</span>);
  if (wo) parts.push(<span key="w"><b>{wo[1]}</b> open {wo[2]} days</span>);
  if (it.nrw_band_kl_day && (it.patterns.includes("night_flow_uplift") || it.patterns.includes("loss_widening"))) parts.push(<span key="l">est. loss <b>{fmtBand(it.nrw_band_kl_day)}</b></span>);
  if (!parts.length) return <div className="lead">No unusual signal against the baseline</div>;
  return <div className="lead">{parts.map((p, i) => <span key={i}>{i > 0 ? " · " : ""}{p}</span>)}</div>;
}

export const QueueRow = forwardRef<HTMLDivElement, {
  it: QueueItem; delta: number | null; sel: boolean; c?: Case;
  onSelect: () => void; onHover: (h: boolean) => void; onDetails: () => void; onCase: () => void;
  /** review = analyst view: shows why the item needs a check, evidence first */
  mode?: "coord" | "review";
}>(function QueueRow({ it, delta, sel, c, onSelect, onHover, onDetails, onCase, mode = "coord" }, ref) {
  const tier = tierOf(it.rank_score);
  const cav = shortCaveat(it);
  const stale = isStale(it);
  const pattern = it.patterns.filter((p) => p !== "stale_data").map((p) => PATTERN[p]).join(" + ") || "No unusual pattern";
  const openCase = c && c.status !== "closed";
  // glow marks focus, but never on an item whose data is stale or that needs review
  const glow = sel && !stale && !it.review_required;
  return (
    <div ref={ref} className={`qrow ${sel ? "sel" : ""} ${glow ? "glow" : ""}`} onClick={onSelect}
      onMouseEnter={() => onHover(true)} onMouseLeave={() => onHover(false)} role="option" aria-selected={sel}>
      <span className="rk">{String(it.rank).padStart(2, "0")}</span>
      <span className="row" style={{ minWidth: 0 }}>
        <span className="nm ellipsis">{it.name}</span>
        {delta ? <span className="row mono" style={{ gap: 2, fontSize: 11, color: delta > 0 ? "var(--p1)" : "var(--conf-high)" }} title="Rank change since the previous snapshot">
          {delta > 0 ? <ArrowUp className="ico sm" /> : <ArrowDown className="ico sm" />}{Math.abs(delta)}</span> : null}
      </span>
      <span className="row" style={{ gap: 12 }}>
        {openCase ? <StatusPill status={c!.status} /> : it.review_required ? <StatusPill status="review" /> : null}
        <TierTag tier={tier} />
      </span>
      <div className="sub">
        <span className="ellipsis">{pattern}</span>
        <ConfidenceMeter band={it.confidence_band} value={it.confidence} why={it.caveats} hatched={stale} />
        {mode === "review" && <span className="row" style={{ gap: 6 }}>{reviewReasons(it).map((r) => <span key={r} className="chip plain">{r}</span>)}</span>}
        {mode !== "review" && cav && <span className={`warn ${cav.off ? "off" : ""}`}>{cav.frozen ? <Lock className="ico sm" /> : <TriangleAlert className="ico sm" />}{cav.text}</span>}
      </div>
      {sel && (
        <div className="xp">
          <Lead it={it} />
          <div className="step">Suggested next step · <b>{NEXT_STEP[it.next_step] ?? it.next_step}</b>{it.crew_note ? <span className="faint"> · {it.crew_note.split(",")[0]}</span> : null}</div>
          {mode === "review" ? (
          <div className="acts">
            <button className="btn-glow sm" onClick={(e) => { e.stopPropagation(); onDetails(); }}><PanelRightOpen className="ico sm" />Check evidence</button>
            <button className="btn sm" onClick={(e) => { e.stopPropagation(); onCase(); }}>Document finding</button>
            <span className="grow" />
            <span className="mono faint">{it.dma_id}{openCase ? ` · ${c!.id}` : ""}</span>
          </div>
          ) : (
          <div className="acts">
            {it.next_step !== "monitor" && (
              it.review_required
                ? <button className="btn sm" onClick={(e) => { e.stopPropagation(); onCase(); }}>Review evidence first</button>
                : <button className="btn-glow sm" onClick={(e) => { e.stopPropagation(); onCase(); }}>{openCase ? "Open case" : "Assign crew"}<ArrowUpRight className="ico sm" /></button>
            )}
            <button className="btn sm" onClick={(e) => { e.stopPropagation(); onDetails(); }}><PanelRightOpen className="ico sm" />Why this rank</button>
            <span className="grow" />
            <span className="mono faint">{it.dma_id}{openCase ? ` · ${c!.id} · ${c!.owner_role ?? "unassigned"}` : ""}</span>
          </div>
          )}
        </div>
      )}
    </div>
  );
});

/** why an item is on the analyst's review list */
export function reviewReasons(it: QueueItem): string[] {
  const r: string[] = [];
  if (it.conflicts.length) r.push("Signals disagree");
  if (it.patterns.includes("billing_artifact")) r.push("Billing artifact?");
  if (isStale(it)) r.push("Stale data");
  if (it.review_required && !r.length) r.push("Low confidence");
  return r;
}
export const needsReview = (it: QueueItem) => reviewReasons(it).length > 0;

const NEXT_ACTION: Record<string, string> = { assigned: "Acknowledge", acknowledged: "Start field work", in_progress: "Report back and close", escalated: "Waiting on coordinator", new: "Waiting on coordinator" };

/** crew lead: one job = one case owned by this crew */
export const JobRow = forwardRef<HTMLDivElement, {
  c: Case; it?: QueueItem; sel: boolean; onSelect: () => void; onAdvance: () => void; onOpen: () => void;
}>(function JobRow({ c, it, sel, onSelect, onAdvance, onOpen }, ref) {
  const closed = c.status === "closed";
  const canAdvance = c.status === "assigned" || c.status === "acknowledged";
  const glow = sel && !closed && !!it && !isStale(it);
  return (
    <div ref={ref} className={`qrow ${sel ? "sel" : ""} ${glow ? "glow" : ""}`} onClick={onSelect} role="option" aria-selected={sel}>
      <span className="rk">{it ? String(it.rank).padStart(2, "0") : "··"}</span>
      <span className="nm ellipsis">{it?.name ?? c.dma_id}</span>
      <span className="row" style={{ gap: 12 }}><StatusPill status={c.status} />{it && <TierTag tier={tierOf(it.rank_score)} />}</span>
      <div className="sub">
        <span>{it ? NEXT_STEP[it.next_step] ?? it.next_step : "—"}</span>
        <span className="mono faint">{c.id}{c.crew_id ? ` · ${c.crew_id}` : ""}</span>
        {!closed && <span className="acc">Next: {NEXT_ACTION[c.status]}</span>}
      </div>
      {sel && (
        <div className="xp">
          {it && <Lead it={it} />}
          {it && shortCaveat(it) && <div className="step" style={{ color: "var(--feed-stale)" }}>{shortCaveat(it)!.text}: verify on site before acting on the numbers</div>}
          <div className="acts">
            {canAdvance && <button className="btn-glow sm" onClick={(e) => { e.stopPropagation(); onAdvance(); }}>{NEXT_ACTION[c.status]}<ArrowUpRight className="ico sm" /></button>}
            {!closed && <button className="btn sm" onClick={(e) => { e.stopPropagation(); onOpen(); }}>{c.status === "in_progress" ? "Close with resolution" : "Notes and history"}</button>}
            {closed && <button className="btn sm" onClick={(e) => { e.stopPropagation(); onOpen(); }}>History</button>}
            <span className="grow" />
            <span className="mono faint">{c.dma_id}{c.wo_id ? ` · ${c.wo_id}` : ""}</span>
          </div>
        </div>
      )}
    </div>
  );
});

export function NormalGroup({ items, selected, onSelect }: { items: QueueItem[]; selected: string | null; onSelect: (d: string) => void }) {
  const [open, setOpen] = useState(false);
  if (!items.length) return null;
  const show = open || items.some((i) => i.dma_id === selected);
  return (
    <>
      <button className="groupbtn" onClick={() => setOpen((v) => !v)} aria-expanded={show}>
        {show ? <ChevronDown className="ico sm" /> : <ChevronRight className="ico sm" />}
        <span className="grow"><span className="hi">{items.length} DMAs</span> look normal · monitor only</span>
      </button>
      {show && items.map((it) => (
        <button key={it.dma_id} className={`nrow ${it.dma_id === selected ? "on" : ""}`} onClick={() => onSelect(it.dma_id)}>
          <span className="rk">{String(it.rank).padStart(2, "0")}</span>
          <span className="ellipsis">{it.name}</span>
          <span className="mono faint">{it.dma_id}</span>
        </button>
      ))}
    </>
  );
}
