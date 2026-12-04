"""Bundle the static context the UI needs while the API is mocked.

    python ui/scripts/export_mock.py

Writes ui/mock/static/*.json from data/generated (via load_for_inference, so no
ground_truth_tag) and the Data_Pack scenario files. Re-run after a datagen rebuild.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from datagen.io import load_for_inference  # noqa: E402
from datagen.paths import SAMPLES  # noqa: E402

OUT = REPO / "ui" / "mock" / "static"
SCEN = SAMPLES.parent / "scenarios"
DAYS = 60


def dump(name, obj):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("wrote", name)


def rows(df):
    return json.loads(df.to_json(orient="records"))


def overlay(path, label):
    df = pd.read_csv(path, dtype=str, keep_default_na=False).drop(columns=["ground_truth_tag"], errors="ignore")
    out = []
    for r in df.to_dict("records"):
        out.append({"dma_id": r["dma_id"], "day": r["ts"][:10], "scenario": label,
                    "nf": float(r["night_flow_kl_h"]), "cons": float(r["metered_consumption_kl"]),
                    "inflow": float(r["inflow_kl"]), "flags": r["data_quality_flags"].split("|")})
    return out


def main():
    gj = json.loads((REPO / "data/generated/dma_boundaries_extended.geojson").read_text(encoding="utf-8"))
    dump("dma_boundaries.geojson.json", gj)

    master = pd.read_csv(SAMPLES / "dma_master.csv")
    dump("dma_master.json", rows(master[["dma_id", "name", "zone_code", "centroid_lat", "centroid_lon",
                                         "population_est", "pipe_km_est"]]))

    sites = load_for_inference("critical_sites")
    sites = sites[sites.site_type.isin(["clinic", "hospital", "school"])]
    dump("critical_sites.json", rows(sites[["site_id", "name", "site_type", "dma_id", "lat", "lon", "source"]]))

    crews = load_for_inference("crews")
    dump("crews.json", rows(crews))

    wo = load_for_inference("work_orders")
    wo = wo[wo.source == "original"] if "source" in wo else wo
    dump("work_orders.json", rows(wo.drop(columns=["generator_version", "seed"], errors="ignore")))

    m = load_for_inference("dma_metrics")
    m["day"] = m.ts.str[:10]
    m = m.sort_values(["dma_id", "ts"]).groupby(["dma_id", "day"], as_index=False).last()
    hist = []
    for dma, g in m.groupby("dma_id"):
        for r in g.tail(DAYS).to_dict("records"):
            hist.append({"dma_id": dma, "day": r["day"], "nf": r["night_flow_kl_h"],
                         "cons": r["metered_consumption_kl"], "inflow": r["inflow_kl"],
                         "flags": r["data_quality_flags"], "source": r["source"]})
    dump("metrics_history.json", hist)

    ov = (overlay(SCEN / "scenario_a_billing_spike/dma_metrics_overlay.csv", "a")
          + overlay(SCEN / "scenario_d_combined_stress/dma_metrics_overlay.csv", "d")
          + overlay(SCEN / "scenario_e_case_closure/dma_metrics_normalize.csv", "e")
          + overlay(REPO / "data/generated/holdout_injection_completed.csv", "h"))
    dump("metrics_overlays.json", ov)

    dump("feed_status_c.json", json.loads((SCEN / "scenario_c_stale_pressure/pressure_feed_status.json").read_text(encoding="utf-8")))
    dump("work_order_update_e.json", json.loads((SCEN / "scenario_e_case_closure/work_order_update.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
