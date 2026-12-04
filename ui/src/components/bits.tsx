import { CircleAlert, CircleCheck, CircleDashed, CircleDot, Clock, Eye, Info, Lock, Siren, UserCheck, Wrench, X } from "lucide-react";
import type { CSSProperties } from "react";
import { utcDhaka, type Tier } from "../data";
import { STATUS_LABEL } from "../labels";
import type { Band } from "../types";

export const tierColor = (t: Tier) => `var(--p${t})`;

export function TierTag({ tier }: { tier: Tier }) {
  return <span className="prio" style={{ "--tier": tierColor(tier) } as CSSProperties} title={`Priority band P${tier}`}><i />P{tier}</span>;
}

const STATUS_STYLE: Record<string, { c: string; icon: typeof Clock }> = {
  new: { c: "var(--st-new)", icon: CircleDashed },
  assigned: { c: "var(--st-assigned)", icon: UserCheck },
  acknowledged: { c: "var(--st-ack)", icon: CircleDot },
  in_progress: { c: "var(--st-progress)", icon: Wrench },
  escalated: { c: "var(--st-escalated)", icon: Siren },
  closed: { c: "var(--st-closed)", icon: CircleCheck },
  review: { c: "var(--feed-stale)", icon: Eye },
};

export function StatusPill({ status }: { status: string }) {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.new;
  const Icon = s.icon;
  return <span className="status" style={{ "--c": s.c } as CSSProperties}><Icon className="ico" aria-hidden />{STATUS_LABEL[status] ?? status}</span>;
}

/** Confidence: bar + label. Stale data is hatched (water-ops meaning), never glowing. */
export function ConfidenceMeter({ band, value, why, hatched }: { band: Band; value: number; why?: string[]; hatched?: boolean }) {
  const label = band === "high" ? "High" : band === "medium" ? "Medium" : "Low";
  const cc = band === "high" ? "var(--conf-high)" : band === "medium" ? "var(--conf-med)" : "var(--conf-low)";
  return (
    <span className={`conf ${hatched || band === "low" ? "hatched" : ""}`} style={{ "--cc": cc } as CSSProperties}
      title={`Confidence ${value.toFixed(2)}${why?.length ? "\n" + why.join("\n") : ""}`}>
      <span className="bar"><span style={{ width: `${Math.max(12, value * 100)}%` }} /></span>
      {label} confidence
    </span>
  );
}

/** Every panel says when its data is from, in UTC and Dhaka time */
export function AsOf({ iso, state = "live", frozen }: { iso: string; state?: "live" | "stale" | "offline"; frozen?: boolean }) {
  const color = state === "live" ? "var(--text-faint)" : state === "stale" ? "var(--feed-stale)" : "var(--feed-offline)";
  return (
    <span className="row mono" style={{ color, fontSize: 11, gap: 6 }} title={state === "live" ? "Data time" : `Feed ${state}: last live value`}>
      {frozen ? <Lock className="ico sm" /> : <Clock className="ico sm" />}
      {frozen ? "frozen " : "as of "}{utcDhaka(iso)}
    </span>
  );
}

export function Bar({ label, value, dim }: { label: string; value: number; dim?: boolean }) {
  return (
    <div className="barrow">
      <span className="ellipsis">{label}</span>
      <span className={`track ${dim ? "dim" : ""}`}><span style={{ width: `${Math.min(1, Math.max(0, value)) * 100}%` }} /></span>
      <span className="val">{value.toFixed(2)}</span>
    </div>
  );
}

export interface Toast { id: number; text: string; kind: "error" | "ok" | "info" }

/** short-lived messages: server refusals (review gate, crew off shift), replays, connection changes */
export function Toasts({ items, onClose }: { items: Toast[]; onClose: (id: number) => void }) {
  if (!items.length) return null;
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((t) => {
        const Icon = t.kind === "error" ? CircleAlert : t.kind === "ok" ? CircleCheck : Info;
        return (
          <div key={t.id} className={`toast ${t.kind}`}>
            <Icon className="ico sm" aria-hidden />
            <span className="grow">{t.text}</span>
            <button className="icobtn xs" onClick={() => onClose(t.id)} aria-label="Dismiss"><X className="ico sm" /></button>
          </div>
        );
      })}
    </div>
  );
}
