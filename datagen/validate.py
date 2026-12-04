"""`python -m datagen validate` - schema + invariant checks and a printed report."""
from __future__ import annotations

import json
from collections import Counter

import numpy as np
import pandas as pd

from .io import EXTENDED_FILES, read_original, read_raw_csv
from .paths import Layout
from .schemas import validate_df

ORIG_FOR = {k: k for k in EXTENDED_FILES}


def originals_preserved(layout: Layout) -> list[str]:
    """Every original row must appear unchanged (same string values) exactly once."""
    problems = []
    for entity, fname in EXTENDED_FILES.items():
        ext = read_raw_csv(layout.generated / fname)
        orig = read_original(entity)
        sub = ext[ext["source"] == "original"]
        if len(sub) != len(orig):
            problems.append(f"{entity}: {len(sub)} original rows in extended file, expected {len(orig)}")
            continue
        a = orig.sort_values(list(orig.columns)).reset_index(drop=True)
        b = sub[list(orig.columns)].sort_values(list(orig.columns)).reset_index(drop=True)
        if not a.equals(b):
            problems.append(f"{entity}: original values changed")
        extra = [c for c in sub.columns if c not in orig.columns and c not in
                 ("source", "generator_version", "seed", "dma_assignment", "osm_id")]
        if extra and (sub[extra] != "").any().any():
            problems.append(f"{entity}: non-empty values added to original rows in {extra}")
    return problems


def boundaries_preserved(layout: Layout) -> list[str]:
    """Original polygons must be copied verbatim; every DMA must have exactly one polygon."""
    from .paths import SAMPLES
    p = layout.generated / "dma_boundaries_extended.geojson"
    if not p.exists():
        return ["dma_boundaries_extended.geojson missing"]
    ext = json.loads(p.read_text(encoding="utf-8"))
    orig = json.loads((SAMPLES / "dma_boundaries.geojson").read_text(encoding="utf-8"))
    problems = []
    for f in orig["features"]:
        if f not in ext["features"]:
            problems.append(f"boundary {f['properties']['dma_id']}: original polygon changed")
    ids = [f["properties"]["dma_id"] for f in ext["features"]]
    if sorted(ids) != sorted(read_original("dma_master")["dma_id"]):
        problems.append("boundaries: not exactly one polygon per DMA")
    return problems


def metric_invariants(df: pd.DataFrame) -> dict:
    c = df["metered_consumption_kl"].astype(float)
    nf = df["night_flow_kl_h"].astype(float)
    inf = df["inflow_kl"].replace("", np.nan).astype(float)
    gen = df["source"] != "original"
    flags = df["data_quality_flags"]
    out = {
        "night_flow_ge_inflow_div_24": int((~(nf < inf / 24) & inf.notna()).sum()),
        "negative_values": int(((c < 0) | (nf < 0) | (inf < 0)).sum()),
        "duplicate_dma_ts": int(df.duplicated(["dma_id", "ts"]).sum()),
        "billing_batch_without_negative_apparent_loss": int(
            ((flags.str.contains("billing_batch")) & gen & ~((inf - c) < 0)).sum()),
    }
    # generated rows must precede the DMA's first original row
    first = df[~gen].groupby("dma_id")["ts"].min()
    out["generated_overlapping_or_after_originals"] = int(
        sum((df.loc[gen, "ts"] >= df.loc[gen, "dma_id"].map(first)).fillna(False)))
    # heat-surge signature (generated, heat only, flags ok): night flow flat
    bad = 0
    for d, g in df[gen].groupby("dma_id"):
        clean = g[(g["ground_truth_tag"] == "") & (g["data_quality_flags"] == "ok")]
        base_nf = clean["night_flow_kl_h"].astype(float).median()
        heat = g[(g["ground_truth_tag"] == "heat_demand_surge") & (g["data_quality_flags"] == "ok")]
        if len(heat):
            dev = (heat["night_flow_kl_h"].astype(float) / base_nf - 1).abs()
            bad += int((dev > 0.08).sum())
    out["heat_surge_night_flow_not_flat"] = bad
    return out


def corpus_stats(reports: pd.DataFrame, labels: pd.DataFrame | None) -> dict:
    gen = reports[reports["source"] != "original"]  # generated + llm_generated
    st = {
        "n": len(gen),
        "language_label_mix": dict(Counter(gen["language"])),
        "missing_coords_share": round(float((gen["lat"] == "").mean()), 3),
        "missing_dma_hint_share": round(float((gen["dma_id_hint"] == "").mean()), 3),
        "duplicate_of_set_share": round(float((gen["duplicate_of"] != "").mean()), 3),
        "channel_mix": dict(Counter(gen["channel"])),
    }
    if labels is not None and len(labels):
        st["true_language_mix"] = dict(Counter(labels["true_language"]))
        st["wrong_language_label_share"] = round(float((labels["language_label_correct"] == "false").mean()), 3)
        st["true_duplicate_share"] = round(float((labels["is_duplicate"] == "true").mean()), 3)
        dups = labels[labels["is_duplicate"] == "true"]
        m = dups.merge(gen[["report_id", "duplicate_of"]], on="report_id")
        st["true_duplicates_with_duplicate_of"] = round(float((m["duplicate_of"] != "").mean()), 3) if len(m) else 0
        st["intent_mix"] = dict(Counter(labels["intent"]))
        st["kind_mix"] = dict(Counter(labels["kind"]))
        st["needs_review_share"] = round(float((labels["needs_review"] == "true").mean()), 3)
        if "text_origin" in labels:
            st["text_origin_mix"] = dict(Counter(labels["text_origin"]))
            st["other_sub_intent_mix"] = dict(Counter(labels.loc[labels["intent"] == "other", "sub_intent"]))
            st["non_supply_share"] = round(float((labels["is_water_supply_issue"] == "false").mean()), 3)
    # referential integrity
    ids = set(reports["report_id"])
    st["dangling_duplicate_of"] = int(sum(1 for x in reports["duplicate_of"] if x and x not in ids))
    return st


def run_validate(layout: Layout, quiet: bool = False) -> dict:
    g, lb = layout.generated, layout.labels
    report: dict = {"files": {}, "schema": {}, "invariants": {}, "originals": [], "events": {}, "corpus": {}}
    frames = {}
    for entity, fname in EXTENDED_FILES.items():
        p = g / fname
        if not p.exists():
            report["schema"][entity] = {"pass": 0, "fail": -1, "errors": ["missing file"]}
            continue
        df = read_raw_csv(p)
        frames[entity] = df
        report["files"][fname] = {"rows": len(df), "by_source": dict(Counter(df["source"]))}
        report["schema"][entity] = validate_df(entity, df)
    hp = g / "holdout_injection_completed.csv"
    if hp.exists():
        hdf = read_raw_csv(hp)
        report["files"][hp.name] = {"rows": len(hdf), "by_source": dict(Counter(hdf["source"]))}
        report["schema"]["holdout_injection_completed"] = validate_df("dma_metrics", hdf)
    if "dma_metrics" in frames:
        report["invariants"] = metric_invariants(frames["dma_metrics"])
        if hp.exists():
            h = hdf
            report["invariants"]["holdout_night_flow_ge_inflow_div_24"] = int(
                (~(h["night_flow_kl_h"].astype(float) < h["inflow_kl"].astype(float) / 24)).sum())
    report["originals"] = originals_preserved(layout) + boundaries_preserved(layout)
    # work-order + crew consistency
    if "work_orders" in frames:
        roles = set(read_original("crews")["assignee_role"]) | {"null", ""}
        report["invariants"]["work_order_unknown_assignee_role"] = int(
            (~frames["work_orders"]["assignee_role"].isin(roles)).sum())
    master_ids = set(read_original("dma_master")["dma_id"])
    if "crews" in frames:
        c = frames["crews"]
        report["invariants"]["crews_duplicate_shift"] = int(c.duplicated(["crew_id", "shift_start"]).sum())
        report["invariants"]["crews_shift_end_before_start"] = int((c["shift_end"] <= c["shift_start"]).sum())
    for entity in ("dma_metrics", "work_orders", "pressure_events", "critical_sites"):
        if entity in frames:
            report["invariants"][f"{entity}_unknown_dma_id"] = int((~frames[entity]["dma_id"].isin(master_ids)).sum())
    ev_path = lb / "events.csv"
    if ev_path.exists():
        ev = read_raw_csv(ev_path)
        report["events"] = {"by_type": dict(Counter(ev["type"])),
                            "by_type_and_dma": {f"{t} | {d}": n for (t, d), n in
                                                sorted(Counter(zip(ev["type"], ev["dma_id"])).items())}}
    rl = lb / "report_labels.csv"
    if "citizen_reports" in frames:
        labels = read_raw_csv(rl) if rl.exists() else None
        report["corpus"] = corpus_stats(frames["citizen_reports"], labels)
        report["invariants"]["dangling_duplicate_of"] = report["corpus"]["dangling_duplicate_of"]

    report["schema_failures_total"] = int(sum(max(v["fail"], 0) + (1 if v["fail"] < 0 else 0)
                                              for v in report["schema"].values()))
    report["invariant_violations_total"] = int(sum(report["invariants"].values())) + len(report["originals"])
    if not quiet:
        print_report(report)
    return report


def print_report(r: dict) -> None:
    line = "-" * 78
    print(line + "\nROW COUNTS (per file, by source)")
    for f, v in r["files"].items():
        print(f"  {f:40s} {v['rows']:6d}  {v['by_source']}")
    print(line + "\nSCHEMA VALIDATION (Data_Pack schemas; CSV pipes -> arrays, 'null' assignee -> null)")
    for e, v in r["schema"].items():
        print(f"  {e:32s} pass={v['pass']:6d}  fail={v['fail']}")
        for err in v["errors"][:3]:
            print(f"      ! {err}")
    print(line + "\nINVARIANTS (all must be 0)")
    for k, v in r["invariants"].items():
        print(f"  {k:52s} {v}")
    print(f"  {'original_rows_changed_or_missing':52s} {len(r['originals'])}")
    for p in r["originals"]:
        print(f"      ! {p}")
    print(line + "\nEVENTS by type")
    for k, v in r["events"].get("by_type", {}).items():
        print(f"  {k:32s} {v}")
    print("EVENTS by type | DMA")
    for k, v in r["events"].get("by_type_and_dma", {}).items():
        print(f"  {k:50s} {v}")
    print(line + "\nREPORT CORPUS (generated rows)")
    for k, v in r["corpus"].items():
        print(f"  {k:36s} {json.dumps(v, ensure_ascii=False)}")
    print(line)
    print(f"SCHEMA FAILURES: {r['schema_failures_total']}    INVARIANT VIOLATIONS: {r['invariant_violations_total']}")
