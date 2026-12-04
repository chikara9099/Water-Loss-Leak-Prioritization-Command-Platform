"""`python -m datagen build` - deterministic generation into data/generated and data/labels."""
from __future__ import annotations

import logging
import time
from pathlib import Path

import pandas as pd

from . import GENERATOR_VERSION
from .calib import load_calib
from .extras import boundaries_extended, crews_extended, original_event_annotations
from .holdout import complete_holdout
from .io import EXTENDED_FILES, read_original, write_csv, write_json
from .metrics import build_metrics, events_frame, ts
from .paths import Layout
from .pressure import build_pressure
from .reports import build_reports
from .sites import build_sites
from .workorders import build_work_orders

log = logging.getLogger("datagen.build")
EXT = ["source", "generator_version", "seed"]


def _with_originals(entity: str, gen: pd.DataFrame, sort_cols: list[str]) -> pd.DataFrame:
    orig = read_original(entity)
    cols = list(orig.columns)
    # union of original columns + any schema columns the generator adds (e.g. closed_at for work orders)
    extra = [c for c in gen.columns if c not in cols and c not in EXT]
    o = orig.copy()
    for c in extra:
        o[c] = ""
    for c, v in (("source", "original"), ("generator_version", ""), ("seed", "")):
        o[c] = v
    all_cols = cols + extra + EXT
    df = pd.concat([o[all_cols], gen[all_cols]], ignore_index=True)
    return df.sort_values(sort_cols, kind="mergesort").reset_index(drop=True)


def run_build(layout: Layout, seed: int, days: int, mode: str, anonymize_osm: bool = False) -> dict:
    t0 = time.time()
    layout.ensure()
    calib = load_calib(layout, mode)

    mr = build_metrics(seed, days, calib)
    pe, pe_labels = build_pressure(seed, mr, calib)
    wo, wo_labels = build_work_orders(seed, mr, calib)
    cr, cr_labels = build_reports(seed, mr, calib)  # also appends viral events to mr.events
    sites = build_sites(seed, calib, anonymize_osm=anonymize_osm)

    g = layout.generated
    metrics = _with_originals("dma_metrics", mr.rows, ["dma_id", "ts"])
    write_csv(metrics, g / EXTENDED_FILES["dma_metrics"])
    write_csv(_with_originals("citizen_reports", cr, ["ts", "report_id"]), g / EXTENDED_FILES["citizen_reports"])
    write_csv(_with_originals("work_orders", wo, ["opened_at", "wo_id"]), g / EXTENDED_FILES["work_orders"])
    write_csv(_with_originals("pressure_events", pe, ["ts_start", "event_id"]), g / EXTENDED_FILES["pressure_events"])
    write_csv(sites, g / EXTENDED_FILES["critical_sites"])
    write_csv(crews_extended(seed), g / EXTENDED_FILES["crews"])
    write_json(boundaries_extended(seed), g / "dma_boundaries_extended.geojson")
    write_csv(complete_holdout(seed), g / "holdout_injection_completed.csv")

    lb = layout.labels
    # generated events + evaluation annotations of events visible in the ORIGINAL rows (EV-ORIG-*)
    ev = events_frame(sorted(mr.events, key=lambda e: e["event_id"]) + original_event_annotations())
    write_csv(ev, lb / "events.csv")
    write_csv(cr_labels, lb / "report_labels.csv")
    write_csv(pe_labels, lb / "pressure_event_labels.csv")
    write_csv(wo_labels, lb / "work_order_labels.csv")

    # ---- splits (time-based: last ~20% of each DMA's generated days)
    split_dma = {}
    for d, s in sorted(mr.series.items()):
        split_dma[d] = {"train": [ts(s.dates[0]), ts(s.holdout_start - pd.Timedelta(days=1))],
                        "holdout": [ts(s.holdout_start), ts(s.dates[-1])]}
    hold_events = sorted(e["event_id"] for e in mr.events
                         if e["start"] >= mr.series[e["dma_id"]].holdout_start.tz_convert("UTC"))
    first_ts = {}
    for r in cr_labels.merge(cr[["report_id", "ts"]], on="report_id").itertuples():
        first_ts.setdefault(r.cluster_id, r.ts)
    hold_clusters = sorted(c for c, t in first_ts.items()
                           if pd.Timestamp(t) >= min(s.holdout_start for s in mr.series.values())
                           and not c.startswith("CL-RPT-"))
    splits = {
        "method": "time-based per DMA: train = first ~80% of generated days, holdout = last ~20%. "
                  "Events / report clusters are held out when they START inside the holdout period.",
        "metrics": split_dma,
        "holdout_event_ids": hold_events,
        "holdout_report_clusters": hold_clusters,
        "holdout_injection": {
            "source": "<DATA_PACK>/samples/holdout_injection.csv",
            "completed_file": "data/generated/holdout_injection_completed.csv",
            "usage": "Load dma_metrics_extended.csv via load_for_inference, then append the completed rows "
                     "(minus ground_truth_tag) as new observations; compare the detector output on "
                     "DMA-BRD-005 (expected physical_leak_onset) and DMA-UTT-011 (negative control).",
            "assumptions": ["metered_consumption_kl = last original value for the DMA",
                            "inflow_kl = last original inflow + 24*(night-flow excess)/1.15",
                            "data_quality_flags = ok"],
        },
        "note": "ground_truth_tag and data/labels/* are evaluation-only.",
    }
    write_json(splits, lb / "splits.json")

    info = {
        "generator_version": GENERATOR_VERSION, "seed": seed, "days": days, "mode": mode,
        "calibration_sources": {
            "consumption_noise": calib.noise_source, "noise_params": calib.noise,
            "weekday_factors": calib.weekday_source, "leaks": calib.leaks_source,
            "pressure": calib.pressure_source, "pressure_params": calib.pressure,
            "pressure_reference_not_applied": calib.pressure_reference,
            "weather": calib.weather_source,
            "weather_response": {"source": calib.weather_response_source,
                                 "beta_temp_per_c": calib.beta_temp, "rain_factor": calib.rain_factor}, "report_intent_prior": calib.intent_source,
            "work_order_close_times": calib.close_source, "banglish_variants": calib.banglish_source,
            "critical_sites": "osm" if calib.osm_sites else "synthetic",
            "unknown_landmarks": "osm+builtin" if calib.osm_places else "builtin",
        },
        "public_fallbacks": calib.fallbacks,
        "metrics_stats": mr.stats,
    }
    write_json(info, g / "build_info.json")
    elapsed = time.time() - t0
    log.info("build finished in %.1fs", elapsed)
    return {"elapsed_s": round(elapsed, 2), "rows": {
        "dma_metrics": len(metrics), "citizen_reports_generated": len(cr), "work_orders_generated": len(wo),
        "pressure_events_generated": len(pe), "critical_sites": len(sites), "events": len(ev)},
        "fallbacks": calib.fallbacks}
