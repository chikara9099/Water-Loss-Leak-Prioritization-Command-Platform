"""`python -m datagen audit` - read-only audit of ./Data_Pack.

Every finding has a stable id, a severity and a handling note. Severities:
  error         schema / referential / physical-invariant failure (exit code 1)
  inconsistency values that contradict each other across rows or files
  gap           missing coverage
  quirk         deliberate messiness documented in the README / problem statement
The audit never writes to Data_Pack. Narrative and decisions: docs/DATA_PACK_AUDIT.md.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

import pandas as pd
from jsonschema import Draft202012Validator

from .io import ORIGINAL_FILES, read_original, read_raw_csv
from .paths import DATA_PACK, SAMPLES, SCHEMAS
from .schemas import to_instance, validator

SC = DATA_PACK / "scenarios"
SNAPSHOT = pd.Timestamp("2025-12-01T16:00:00Z")  # start of the night shift in crews.csv
SEVERITIES = ("error", "inconsistency", "gap", "quirk")


@dataclass
class Finding:
    id: str
    severity: str
    files: str
    message: str
    handling: str


def _bn(s: str) -> bool:
    return any("ঀ" <= ch <= "৿" for ch in s)


BANGLISH_TOKENS = re.compile(r"\b(e|er|pani|kom|nai|nei|theke|matro|chap|ashe|ase|keno|ache)\b", re.I)


def _intent_kw(text: str) -> str | None:
    t = text.lower()
    if any(k in t for k in ("চাপ", "pressure", "kom", "trickle", "প্রেশার")):
        return "low_pressure"
    if any(k in t for k in ("আসে না", "নেই", "নাই", "no water", "dry", " nai", "আসছে না")):
        return "no_water"
    return None


def run_audit() -> list[Finding]:
    F: list[Finding] = []
    add = lambda *a: F.append(Finding(*a))  # noqa: E731
    D = {k: read_original(k) for k in ORIGINAL_FILES}
    ids = set(D["dma_master"]["dma_id"])

    # ------------------------------------------------------------ errors
    n_err = 0
    for k, df in D.items():
        v = validator(k)
        for i, row in enumerate(df.to_dict("records")):
            errs = [e.message for e in v.iter_errors(to_instance(k, row))]
            if errs:
                n_err += 1
                add(f"E-SCHEMA-{k}-{i + 1}", "error", f"samples/{ORIGINAL_FILES[k]}", "; ".join(errs),
                    "fix at source")
    for f in sorted(SC.rglob("*.csv")):
        ent = "citizen_reports" if "report" in f.name else "dma_metrics"
        for i, row in enumerate(read_raw_csv(f).to_dict("records")):
            errs = [e.message for e in validator(ent).iter_errors(to_instance(ent, row))]
            if errs:
                add(f"E-SCHEMA-{f.stem}-{i + 1}", "error", str(f.relative_to(DATA_PACK)), "; ".join(errs), "")
    for rel, ent in (("scenario_c_stale_pressure/pressure_feed_status.json", "pressure_feed_status"),
                     ("scenario_e_case_closure/work_order_update.json", "work_order_update")):
        sch = json.loads((SCHEMAS / f"{ent}.schema.json").read_text(encoding="utf-8"))
        errs = [e.message for e in Draft202012Validator(sch).iter_errors(
            json.loads((SC / rel).read_text(encoding="utf-8")))]
        if errs:
            add(f"E-SCHEMA-{ent}", "error", f"scenarios/{rel}", "; ".join(errs), "")
    for k in ("dma_metrics", "work_orders", "pressure_events", "critical_sites", "landmark_gazetteer"):
        bad = sorted(set(D[k]["dma_id"]) - ids)
        if bad:
            add(f"E-REF-{k}", "error", ORIGINAL_FILES[k], f"unknown dma_id {bad}", "")
    roles = set(D["crews"]["assignee_role"])
    bad = sorted(set(D["work_orders"]["assignee_role"]) - roles - {"null"})
    if bad:
        add("E-REF-roles", "error", "work_orders.csv", f"assignee_role not in crews: {bad}", "")

    from .extras import _metrics_all
    m = _metrics_all()
    viol = m[~(m["night_flow_kl_h"] < m["inflow_kl"] / 24)]
    for r in viol.itertuples():
        add(f"E-INV-{r.dma_id}-{r.ts[:10]}", "error", r.file, "night_flow >= inflow/24", "")

    # ------------------------------------------------------------ inconsistencies
    # I01 leak tag later than the signal
    for d, g in m.groupby("dma_id"):
        tagged = g[g["ground_truth_tag"] == "physical_leak_onset"]
        if tagged.empty:
            continue
        base = g.iloc[0]["al"]
        early = g[(g["ts"] < tagged["ts"].min()) & (g["al"] > base * 1.15) & (g["ground_truth_tag"] == "")]
        if len(early):
            add(f"I01-{d}", "inconsistency", "samples/dma_metrics.csv",
                f"{d}: leak tagged from {tagged['ts'].min()[:10]} but apparent loss already "
                f"{base:.0f}->{', '.join(f'{x:.0f}' for x in early['al'])} kL on "
                f"{', '.join(t[:10] for t in early['ts'])} (night flow rising too)",
                "annotated as EV-ORIG leak starting at the first elevated day; evaluate against events.csv")
    # I02 work order opened before any metric evidence
    first_ts = m.groupby("dma_id")["ts"].min()
    for r in D["work_orders"].itertuples():
        if r.type == "suspected_leak" and r.dma_id in first_ts and r.opened_at < first_ts[r.dma_id]:
            add(f"I02-{r.wo_id}", "inconsistency", "work_orders.csv",
                f"{r.wo_id} ({r.dma_id}) opened {r.opened_at[:10]}, before the first metric row "
                f"({first_ts[r.dma_id][:10]}), so no metric evidence predates it",
                "keep; narrative assumption (WO from earlier complaints)")
    # I03 SLA budgets not derivable
    wo = D["work_orders"].copy()
    wo["implied_h"] = ((SNAPSHOT - pd.to_datetime(wo["opened_at"])) / pd.Timedelta(hours=1)
                       + wo["sla_hours_remaining"].astype(float)).round(0)
    spread = wo.groupby("priority_hint")["implied_h"].agg(["min", "max"])
    ranks = wo.groupby("priority_hint")["implied_h"].max()
    if (spread["max"] > 1.5 * spread["min"]).any() or ranks.get("high", 0) > ranks.get("low", 1e9):
        add("I03-SLA", "inconsistency", "work_orders.csv",
            "implied total SLA (age at 12-01 16:00Z + remaining): "
            + ", ".join(f"{r.wo_id} {r.priority_hint} {r.implied_h:.0f} h" for r in wo.itertuples()),
            "treat sla_hours_remaining as given; generated WOs sample budgets from these implied ranges")
    # I04 meter audit opened before the billing artifact it would explain
    bill = m[m["data_quality_flags"].str.contains("billing_batch")]
    for r in D["work_orders"][D["work_orders"]["type"] == "meter_audit"].itertuples():
        later = bill[(bill["dma_id"] == r.dma_id) & (bill["ts"] > r.opened_at)]
        if len(later):
            add(f"I04-{r.wo_id}", "inconsistency", "work_orders.csv, dma_metrics.csv",
                f"{r.wo_id} meter_audit opened {r.opened_at[:16]} before the billing_batch row "
                f"{later['ts'].min()[:10]} in {r.dma_id}", "keep; document")
    # I05 crews sharing an assignee_role
    shared = D["crews"].groupby("assignee_role")["crew_id"].apply(list)
    for role, crews in shared.items():
        if len(crews) > 1:
            add(f"I05-{role}", "inconsistency", "crews.csv, work_orders.csv",
                f"role {role} maps to {crews}; a work order's assignee_role does not identify one crew",
                "platform: resolve role -> crew by crew_type and status")
    # I06 'onset' tag on consecutive days / multi-cause day carrying a single tag
    for d, g in m.groupby("dma_id"):
        on = g[g["ground_truth_tag"] == "physical_leak_onset"]
        if len(on) > 1:
            add(f"I06a-{d}", "inconsistency", "dma_metrics.csv, scenario D",
                f"{d}: physical_leak_onset repeated on {len(on)} days ({', '.join(t[:10] for t in on['ts'])}); "
                "the tag marks leak days, not only the onset", "evaluate with events.csv windows")
        base = g.iloc[0]["al"]
        for r in g[(g["ground_truth_tag"] == "heat_demand_surge") & (g["al"] > 3 * max(base, 1))].itertuples():
            add(f"I06b-{d}-{r.ts[:10]}", "inconsistency", r.file,
                f"{d} {r.ts[:10]} tagged only heat_demand_surge but apparent loss {r.al:.0f} kL "
                f"(baseline {base:.0f}): the leak is still running", "annotated as multi-cause in events.csv")
    # I07 tag vocabulary
    h = read_raw_csv(SAMPLES / "holdout_injection.csv")
    if (h["ground_truth_tag"] == "ok").any():
        add("I07-holdout-ok", "inconsistency", "holdout_injection.csv",
            "negative control tagged 'ok' while clean rows elsewhere have an empty tag", "treat '' and 'ok' alike")
    # I08 same (dma, day) with different values
    b = read_raw_csv(SC / "scenario_b_report_flood/dma_metrics_overlay.csv")
    base = D["dma_metrics"]
    for r in b.itertuples():
        same = base[(base["dma_id"] == r.dma_id) & (base["ts"].str[:10] == r.ts[:10])]
        for s in same.itertuples():
            diffs = [c for c in ("metered_consumption_kl", "night_flow_kl_h", "inflow_kl")
                     if getattr(s, c) != getattr(r, c)]
            if diffs:
                add(f"I08-{r.dma_id}-{r.ts[:10]}", "inconsistency", "scenario B overlay vs dma_metrics.csv",
                    f"{r.dma_id} {r.ts} differs from the daily row in {diffs} "
                    f"({[getattr(r, c) for c in diffs]} vs {[getattr(s, c) for c in diffs]})",
                    "platform: daily row is the value of record; intraday row is a point check")
    # I09 invalid rows sharing keys with scenario rows
    inv = read_raw_csv(SAMPLES / "invalid_ingest.csv")
    scen = m[m["file"].str.startswith("scenarios")]
    keys = set(zip(scen["dma_id"], scen["ts"]))
    clash = [(r.dma_id, r.ts) for r in inv.itertuples() if (r.dma_id, r.ts) in keys]
    if clash:
        add("I09-invalid-keys", "inconsistency", "invalid_ingest.csv, scenarios D/E",
            f"invalid rows share (dma_id, ts) with scenario rows: {clash}",
            "platform: reject before merge; an invalid row must never overwrite a valid one (test it)")

    # ------------------------------------------------------------ citizen reports
    reps = pd.concat([D["citizen_reports"].assign(file="citizen_reports.csv"),
                      read_raw_csv(SC / "scenario_b_report_flood/citizen_reports_burst.csv").assign(
                          file="scenario B")], ignore_index=True)
    wrong = []
    for r in reps.itertuples():
        if _bn(r.text) and r.language != "bn":
            wrong.append(f"{r.report_id} (Bangla script labelled {r.language})")
        elif not _bn(r.text) and r.language == "en" and len(BANGLISH_TOKENS.findall(r.text)) >= 2:
            wrong.append(f"{r.report_id} (Banglish labelled en)")
    if wrong:
        add("Q01-language-labels", "quirk", "citizen_reports", "; ".join(wrong), "NLP: detect language from text")
    by_id = reps.set_index("report_id")
    for r in reps[reps["duplicate_of"] != ""].itertuples():
        a, bb = _intent_kw(r.text), _intent_kw(by_id.loc[r.duplicate_of, "text"])
        if a and bb and a != bb:
            add(f"R01-{r.report_id}", "inconsistency", r.file,
                f"{r.report_id} ({a}) marked duplicate_of {r.duplicate_of} ({bb})",
                "dedup on incident (place+time), not on identical intent")
    linked = set(reps.loc[reps["duplicate_of"] != "", "report_id"]) | set(reps["duplicate_of"]) - {""}
    for (text, grp) in reps.groupby("text"):
        unl = [i for i in grp["report_id"] if i not in linked]
        if len(grp) > 1 and unl:
            add(f"Q02-unlinked-dups-{grp['report_id'].iloc[0]}", "quirk", "citizen_reports",
                f"identical text without duplicate_of: {unl}", "NLP: text/time similarity dedup")
    aliases = [a.lower() for a in "|".join(D["landmark_gazetteer"]["aliases"]).split("|")]
    leak = [r.report_id for r in reps.itertuples()
            if r.landmark and not any(a in r.text.lower() for a in aliases)]
    if leak:
        add("R02-landmark-field", "inconsistency", "citizen_reports",
            f"landmark field filled although the text names no gazetteer place: {leak}",
            "do not use the landmark field when evaluating text->DMA mapping")

    # ------------------------------------------------------------ gaps
    cov = m[m["file"] == "samples/dma_metrics.csv"].groupby("dma_id").size()
    add("G01-metric-history", "gap", "dma_metrics.csv",
        "days of history per DMA: " + ", ".join(f"{d} {n}" for d, n in cov.items()),
        "datagen backcast (90 days, labelled generated)")
    gj = json.loads((SAMPLES / "dma_boundaries.geojson").read_text(encoding="utf-8"))
    have = {f["properties"]["dma_id"] for f in gj["features"]}
    add("G02-boundaries", "gap", "dma_boundaries.geojson",
        f"polygons for {sorted(have)} only ({len(have)}/{len(ids)})",
        "dma_boundaries_extended.geojson (synthetic squares, originals verbatim)")
    no_site = sorted(ids - set(D["critical_sites"]["dma_id"]))
    if no_site:
        add("G03-critical-sites", "gap", "critical_sites.csv", f"DMAs without critical sites: {no_site}",
            "critical_sites_extended.csv (OSM / synthetic)")
    no_pe = sorted(ids - set(D["pressure_events"]["dma_id"]))
    add("G04-pressure", "gap", "pressure_events.csv, scenario C",
        f"DMAs without pressure events or sensors: {no_pe}", "pressure_events_extended.csv covers all DMAs")
    shift_days = set(D["crews"]["shift_start"].str[:10])
    scen_days = sorted(set(m.loc[m["file"].str.startswith("scenarios"), "ts"].str[:10]) - shift_days)
    if scen_days:
        add("G05-crew-roster", "gap", "crews.csv", f"no crew shifts for scenario days {scen_days}",
            "crews_extended.csv (planned roster)")
    g = D["landmark_gazetteer"].merge(D["dma_master"], on="dma_id")
    same = int(((g["lat"] == g["centroid_lat"]) & (g["lon"] == g["centroid_lon"])).sum())
    if same:
        add("G06-landmark-coords", "gap", "landmark_gazetteer.csv",
            f"{same}/{len(g)} landmark coordinates equal the DMA centroid (no extra precision)", "document")
    fs = json.loads((SC / "scenario_c_stale_pressure/pressure_feed_status.json").read_text(encoding="utf-8"))
    for s in fs["sensors"]:
        if s["feed_status"] == "offline":
            add(f"G07-offline-{s['dma_id']}", "gap", "scenario C",
                f"{s['sensor_id']} is offline but data_quality_flags has no 'offline' token "
                "(overlay says only stale)", "platform: take offline status from sensors[]")
    leak_dmas = set(m.loc[m["ground_truth_tag"].str.contains("physical_leak"), "dma_id"])
    tagged = leak_dmas | set(D["pressure_events"]["dma_id"])
    for r in D["work_orders"][D["work_orders"]["type"] == "suspected_leak"].itertuples():
        if r.dma_id not in tagged:
            add(f"G08-{r.wo_id}", "gap", "work_orders.csv",
                f"{r.wo_id} suspected_leak in {r.dma_id} has no supporting metric or pressure signal",
                "valid false-positive / verification-first case")
    F.sort(key=lambda f: (SEVERITIES.index(f.severity), f.id))
    return F


def print_audit(F: list[Finding]) -> None:
    from collections import Counter
    c = Counter(f.severity for f in F)
    print("Data_Pack audit (read-only).  " + "  ".join(f"{s}={c.get(s, 0)}" for s in SEVERITIES))
    for sev in SEVERITIES:
        items = [f for f in F if f.severity == sev]
        if not items:
            continue
        print("-" * 78 + f"\n{sev.upper()} ({len(items)})")
        for f in items:
            print(f"  [{f.id}] {f.message}\n      files: {f.files}\n      handling: {f.handling}")


def audit_json(F: list[Finding]) -> list[dict]:
    return [asdict(f) for f in F]

