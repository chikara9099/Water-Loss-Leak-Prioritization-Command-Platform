import { Check, Copy, EqualNot, Info, TriangleAlert } from "lucide-react";
import { useMemo, useState } from "react";
import { baselineBand, evidenceSource, fmtBand, isoFind, prettyTimes, seriesFor } from "../data";
import { FACTOR_LABEL, HYPOTHESIS, MODEL_CAUSE, NEXT_STEP, ROLE_LABEL, RULE } from "../labels";
import type { Queue, QueueItem } from "../types";
import { useCtx } from "../store";
import { Bar } from "./bits";

const ROLES = ["temporal", "hydraulic", "reports"];

/** Night flow / loss / consumption against the trailing 28-day band. One accent: the line. */
export function TrendChart({ it, q, compact }: { it: QueueItem; q: Queue; compact?: boolean }) {
  const [metric, setMetric] = useState<"nf" | "loss" | "cons">("nf");
  const ctx = useCtx();
  const pts = useMemo(() => seriesFor(ctx, it.dma_id, q.now), [ctx, it.dma_id, q.now]);
  const vals = pts.map((p) => (metric === "nf" ? p.nf : metric === "cons" ? p.cons : p.inflow == null ? NaN : p.inflow - p.cons));
  const flagged = pts.map((p) => p.flags.some((f) => f !== "ok"));
  const band = baselineBand(vals, flagged);
  const stale = it.patterns.includes("stale_data");
  const W = 320, H = compact ? 130 : 170, L = 34, R = 6, T = 10, B = 18;
  const ys = [...vals, ...band.flatMap((b) => (b ? [b.lo, b.hi] : []))].filter(Number.isFinite);
  const last = vals.length - 1;
  const cur = vals[last], base = band[last]?.med;
  const pct = Number.isFinite(cur) && base ? ((cur - base) / Math.abs(base)) * 100 : null;
  const unit = metric === "nf" ? "kL/h" : "kL/day";
  const head = (
    <div className="row" style={{ marginBottom: 12 }}>
      <div className="grow">
        <div style={{ fontSize: 22, fontWeight: 500 }}>{Number.isFinite(cur) ? (Math.abs(cur) >= 100 ? cur.toFixed(0) : cur.toFixed(1)) : "—"}<span className="muted" style={{ fontSize: 12, marginLeft: 4 }}>{unit}</span></div>
        <div className="muted" style={{ fontSize: 12 }}>
          {pct == null ? "no baseline yet" : <><span className="hi">{pct >= 0 ? "+" : ""}{pct.toFixed(0)}%</span> vs 28-day median{stale ? " · last live value" : ""}</>}
        </div>
      </div>
      <div className="seg">
        {([["nf", "Night"], ["loss", "Loss"], ["cons", "Use"]] as const).map(([k, l]) => (
          <button key={k} className={metric === k ? "on" : ""} onClick={() => setMetric(k)} title={k === "nf" ? "Night flow" : k === "loss" ? "Apparent loss (inflow − metered)" : "Metered consumption"}>{l}</button>
        ))}
      </div>
    </div>
  );
  if (!ys.length) return <>{head}<div className="muted">No history</div></>;
  const lo = Math.min(...ys), hi = Math.max(...ys), pad = (hi - lo) * 0.1 || 1;
  const n = pts.length + (stale ? 1 : 0);
  const x = (i: number) => L + (i / Math.max(1, n - 1)) * (W - L - R);
  const y = (v: number) => T + (1 - (v - lo + pad) / (hi - lo + 2 * pad)) * (H - T - B);
  const line = vals.map((v, i) => (Number.isFinite(v) ? `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}` : "")).join("");
  const bp = band.map((b, i) => (b ? [i, b] : null)).filter(Boolean) as [number, { lo: number; hi: number; med: number }][];
  const area = bp.length ? `M${bp.map(([i, b]) => `${x(i)},${y(b.hi)}`).join("L")}L${[...bp].reverse().map(([i, b]) => `${x(i)},${y(b.lo)}`).join("L")}Z` : "";
  const fmt = (v: number) => (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1));
  return (
    <div className="spark">
      {head}
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${metric} against its 28-day baseline`}>
        {[lo, hi].map((v) => (
          <g key={v}><line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke="var(--hairline)" /><text x={L - 6} y={y(v) + 3} textAnchor="end" className="axis">{fmt(v)}</text></g>
        ))}
        <path d={area} fill="var(--chart-band)" />
        <path d={line} fill="none" stroke="var(--accent-2)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
        {pts.map((p, i) => (p.flags.includes("billing_batch") && Number.isFinite(vals[i]) ? <rect key={i} x={x(i) - 3} y={y(vals[i]) - 3} width="6" height="6" rx="1.5" fill="var(--frame)" stroke="var(--p2)" strokeWidth="1.5"><title>billing batch</title></rect> : null))}
        {stale && Number.isFinite(cur) && <path d={`M${x(last)},${y(cur)}L${x(last + 1)},${y(cur)}`} stroke="var(--feed-stale)" strokeDasharray="3 3" strokeWidth="2" />}
        {Number.isFinite(cur) && <circle cx={x(last)} cy={y(cur)} r="4" fill="var(--accent-2)" stroke="var(--frame)" strokeWidth="2" />}
        <text x={L} y={H - 3} className="axis">{pts[0]?.day.slice(5)}</text>
        <text x={W - R} y={H - 3} textAnchor="end" className="axis">{stale ? "now (stale)" : pts[last]?.day.slice(5)}</text>
      </svg>
      {!compact && <div className="legend-line"><span>band: 28-day median ± 2σ, flagged days skipped</span><span style={{ color: "var(--p2)" }}>□ billing batch</span>{stale && <span style={{ color: "var(--feed-stale)" }}>- - stale since last reading</span>}</div>}
    </div>
  );
}

export function Signals({ it }: { it: QueueItem }) {
  return (
    <>
      <div>
        {ROLES.map((r) => {
          const gap = it.roles_missing.includes(r);
          const s = it.factors[r] ?? 0;
          const conflict = it.conflicts.length > 0 && (s >= 0.5 || (r !== "reports" && s < 0.1));
          return (
            <div key={r} className={`sigrow ${gap ? "gap" : ""}`}>
              <span>{ROLE_LABEL[r]}{!gap && (it.role_confidence[r] ?? 1) < 1 ? <span className="faint"> · degraded</span> : null}</span>
              {gap ? <span className="mono" style={{ justifySelf: "end" }}>gap</span> : <span className="track"><span style={{ width: `${Math.min(1, s) * 100}%` }} /></span>}
              <span title={gap ? "role missing" : conflict ? "disagrees" : "agrees"}>{gap ? null : conflict ? <EqualNot className="ico sm" style={{ color: "var(--feed-stale)" }} /> : <Check className="ico sm faint" />}</span>
            </div>
          );
        })}
      </div>
      {it.conflicts.map((c) => <div key={c} className="note"><b>Signals disagree.</b> {c}</div>)}
    </>
  );
}

export function Why({ it }: { it: QueueItem }) {
  const contrib = ROLES.map((r) => ({ r, v: Math.max(0, it.role_contributions[r] ?? 0) }));
  const lead = contrib.reduce((a, b) => (b.v > a.v ? b : a));
  const hyps = [...it.hypotheses].sort((a, b) => b.score - a.score);
  return (
    <>
      <section className="sec">
        <h4>Suggested next step</h4>
        <div className="tile">
          <div className="big">{NEXT_STEP[it.next_step] ?? it.next_step}</div>
          {it.crew_note && <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>{it.crew_note}</div>}
          <ul>{it.humans_decide.map((h) => <li key={h}>{h}</li>)}</ul>
          {it.alternatives.length > 0 && <div className="faint" style={{ fontSize: 12, marginTop: 10 }}>Alternatives considered: {it.alternatives.map((a) => NEXT_STEP[a] ?? a).join(" · ")}</div>}
        </div>
      </section>
      {it.narrative && (
        <section className="sec">
          <h4>What is going on</h4>
          <div className="alert-text">{prettyTimes(it.narrative)}</div>
        </section>
      )}
      <section className="sec">
        <h4><span className="grow">Why it ranks #{it.rank}</span><span className="mono faint" title={`likelihood ${it.likelihood.toFixed(2)} · consequence ${it.consequence.toFixed(2)} · urgency ${it.urgency.toFixed(2)} · confidence ${it.confidence.toFixed(2)}`}>score {it.rank_score.toFixed(2)}</span></h4>
        <div className="muted" style={{ fontSize: 13, marginBottom: 14 }}>
          {lead.v > 0 ? <><span className="hi">{ROLE_LABEL[lead.r]}</span> drives {(lead.v * 100).toFixed(0)}% of the likelihood</>
            : <>No role breakdown: this rank comes from the <span className="hi">fallback rule ranker</span></>}
          {it.roles_missing.length ? <>; <span className="hi">{it.roles_missing.map((r) => ROLE_LABEL[r]).join(", ")}</span> missing</> : null}
        </div>
        <div className="bars">
          {Object.entries(it.factors).filter(([, v]) => v >= 0.05).sort((a, b) => b[1] - a[1]).slice(0, 5).map(([k, v]) => <Bar key={k} label={FACTOR_LABEL[k] ?? k} value={v} />)}
        </div>
      </section>
      <section className="sec">
        <h4>Signal agreement</h4>
        <Signals it={it} />
        {it.rules_fired.length > 0 && <div className="footnote" style={{ marginTop: 10 }}>{it.rules_fired.map((r) => `${r} ${RULE[r] ?? ""}`).join(" · ")}</div>}
      </section>
      <section className="sec">
        <h4>Competing explanations</h4>
        <div className="bars">{hyps.slice(0, 3).map((h, k) => <Bar key={h.cause} label={HYPOTHESIS[h.cause] ?? h.cause} value={h.score} dim={k > 0} />)}</div>
      </section>
      <ModelCheckSection it={it} />
    </>
  );
}

/** Explainer role, learned part: advisory LightGBM probability per cause + the fields that drove it (TreeSHAP).
 *  It never sets the next step; a clear disagreement with the rules shows up as rule F9 above. */
export function ModelCheckSection({ it }: { it: QueueItem }) {
  const mc = it.model_check;
  if (!mc) return null;
  const causes = Object.entries(mc.causes ?? {}).sort((a, b) => b[1].p - a[1].p);
  return (
    <section className="sec">
      <h4><span className="grow">Model check</span><span className="faint">advisory{mc.version ? ` · ${mc.version}` : ""}</span></h4>
      {!mc.available ? (
        <div className="muted" style={{ fontSize: 13 }}>Unavailable, rules only{mc.reason ? ` (${mc.reason})` : ""}.</div>
      ) : (
        <>
          <div className="bars">{causes.map(([c, v]) => <Bar key={c} label={MODEL_CAUSE[c] ?? c} value={v.p} dim={!v.flagged} />)}</div>
          {causes.filter(([, v]) => v.flagged).map(([c]) => (
            <div key={c} className="footnote" style={{ marginTop: 8 }}>
              <span className="hi">{MODEL_CAUSE[c] ?? c}</span> driven by:{" "}
              {(mc.evidence?.[c] ?? []).map((e) => `${e.label}${e.value === null ? "" : ` (${e.value})`}`).join(" · ") || "no single field"}
            </div>
          ))}
          {(it.model_notes ?? []).map((n) => <div key={n} className="note">{n}</div>)}
        </>
      )}
      <div className="footnote" style={{ marginTop: 8 }}>LightGBM per cause on the stored role outputs; never changes the next step or rank.</div>
    </section>
  );
}

export function Evidence({ it, q }: { it: QueueItem; q: Queue }) {
  return (
    <>
      {it.caveats.length > 0 && (
        <section className="sec">
          <h4>Caveats</h4>
          {it.caveats.map((c) => (
            <div key={c} className={`cav ${c.startsWith("Baseline is mostly") ? "info" : ""}`}>
              {c.startsWith("Baseline is mostly") ? <Info className="ico sm" /> : <TriangleAlert className="ico sm" />}<span>{prettyTimes(c)}</span>
            </div>
          ))}
        </section>
      )}
      <section className="sec"><h4>Against baseline</h4><div className="tile"><TrendChart it={it} q={q} /></div></section>
      <section className="sec">
        <h4><span className="grow">Evidence</span><span className="faint">est. NRW {fmtBand(it.nrw_band_kl_day)}</span></h4>
        <div>
          {it.evidence.map((e, k) => {
            const ts = isoFind(e) ?? e.match(/on (\d{4}-\d{2}-\d{2})/)?.[1] ?? it.as_of ?? q.now;
            return <div className="ev" key={k}><span className="hi">{e}</span><span className="src">{evidenceSource(e)} · observed {String(ts).replace("T", " ").replace(":00Z", " UTC")}</span></div>;
          })}
        </div>
      </section>
    </>
  );
}

export function AlertText({ it }: { it: QueueItem }) {
  const [lang, setLang] = useState<"en" | "bn">("en");
  const [copied, setCopied] = useState(false);
  const text = lang === "en" ? it.alert_en : it.alert_bn;
  return (
    <section className="sec">
      <h4>
        <span className="grow">Operator alert</span>
        <span className="seg" role="group" aria-label="Language">
          <button className={lang === "en" ? "on" : ""} onClick={() => setLang("en")}>EN</button>
          <button className={lang === "bn" ? "on" : ""} onClick={() => setLang("bn")} lang="bn">বাংলা</button>
        </span>
        <button className="icobtn sm" aria-label="Copy alert" onClick={() => { navigator.clipboard?.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1200); }}>
          {copied ? <Check className="ico sm" /> : <Copy className="ico sm" />}
        </button>
      </h4>
      <div className={`alert-text ${lang === "bn" ? "bn" : ""}`} lang={lang}>{text}</div>
      <div className="footnote" style={{ marginTop: 8 }}>Template text bound to stored metrics ({it.explain_version}) · from fields <span className="mono">{Object.values(it.cited_fields).join(", ") || "none"}</span></div>
    </section>
  );
}
