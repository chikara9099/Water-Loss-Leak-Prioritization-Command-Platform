"""Additions that fill Data_Pack gaps WITHOUT changing any original value.

* original_event_annotations(): evaluation labels for events visible in the ORIGINAL and
  scenario rows (EV-ORIG-###), e.g. the DMA-GUL-014 leak whose tag starts on 12-01 although
  its signal starts on 11-29. Written to data/labels/events.csv (evaluation only).
* boundaries_extended(): the two original polygons verbatim + synthetic squares (same size)
  for the other DMAs -> data/generated/dma_boundaries_extended.geojson.
* crews_extended(): original crew rows + a planned roster for the scenario days
  2025-12-02 and 2025-12-03 -> data/generated/crews_extended.csv.
See docs/DATA_PACK_AUDIT.md for why each addition exists.
"""
from __future__ import annotations

import json

import pandas as pd

from . import GENERATOR_VERSION
from .io import read_original, read_raw_csv
from .paths import DATA_PACK, SAMPLES

SC = DATA_PACK / "scenarios"


def _ts(t: pd.Timestamp) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _metrics_all() -> pd.DataFrame:
    """Original daily rows + daily scenario overlays (A, D, E). Values read, never changed."""
    parts = [read_original("dma_metrics").assign(file="samples/dma_metrics.csv")]
    for rel in ("scenario_a_billing_spike/dma_metrics_overlay.csv",
                "scenario_d_combined_stress/dma_metrics_overlay.csv",
                "scenario_e_case_closure/dma_metrics_normalize.csv"):
        parts.append(read_raw_csv(SC / rel).assign(file=f"scenarios/{rel}"))
    df = pd.concat(parts, ignore_index=True)
    for c in ("metered_consumption_kl", "night_flow_kl_h", "inflow_kl"):
        df[c] = df[c].astype(float)
    df["al"] = df["inflow_kl"] - df["metered_consumption_kl"]
    return df.sort_values(["dma_id", "ts"]).reset_index(drop=True)


def original_event_annotations() -> list[dict]:
    """Events in the original/scenario data, with windows derived from the signals.
    Magnitudes are computed from the rows; nothing here is invented."""
    m = _metrics_all()
    ev = []

    def rows(d):
        return m[m["dma_id"] == d].set_index("ts")

    # 1. DMA-GUL-014 incipient leak: apparent loss 35 -> 42 -> 55 -> 72 from 11-29; tag only on 12-01.
    g = rows("DMA-GUL-014")
    base_al = g.loc["2025-11-28T00:00:00Z", "al"]
    rising = [t for t in g.index if t < "2025-12-02" and g.loc[t, "al"] > base_al * 1.15]
    wo = json.loads((SC / "scenario_e_case_closure/work_order_update.json").read_text(encoding="utf-8"))
    ev.append({"dma_id": "DMA-GUL-014", "type": "physical_leak_onset", "start": pd.Timestamp(rising[0]),
               "end": pd.Timestamp(wo["closed_at"]), "magnitude": round(g["al"].max() - base_al, 1),
               "params": {"basis": "apparent loss > 1.15 x the 11-28 baseline and rising night flow",
                          "original_tag_first_day": "2025-12-01", "end_basis": f"{wo['wo_id']} closed_at "
                          f"({wo['resolution_code']}, scenario E)", "shape": "incipient",
                          "annotates": "Data_Pack"}})
    # 2. DMA-MDP-007 abrupt leak from 11-30, still running on the last scenario-D row (12-03).
    d = rows("DMA-MDP-007")
    base_al = d.loc["2025-11-28T00:00:00Z", "al"]
    leak_days = [t for t in d.index if d.loc[t, "al"] > base_al * 3]
    ev.append({"dma_id": "DMA-MDP-007", "type": "physical_leak_onset", "start": pd.Timestamp(leak_days[0]),
               "end": pd.Timestamp(leak_days[-1]) + pd.Timedelta(days=1),
               "magnitude": round(d["al"].max() - base_al, 1),
               "params": {"basis": "apparent loss > 3 x the 11-28 baseline", "end_unknown": True,
                          "observed_until": leak_days[-1], "shape": "abrupt",
                          "note": "12-03 is tagged only heat_demand_surge in scenario D, but the leak is still "
                                  "running (multi-cause day)", "annotates": "Data_Pack"}})
    # 3. heat surges (tagged rows): 11-29 base, 12-03 scenario D
    for t in ("2025-11-29T00:00:00Z", "2025-12-03T00:00:00Z"):
        prev = d.loc[d.index < t].iloc[-1]
        ev.append({"dma_id": "DMA-MDP-007", "type": "heat_demand_surge", "start": pd.Timestamp(t),
                   "end": pd.Timestamp(t) + pd.Timedelta(days=1),
                   "magnitude": round((d.loc[t, "metered_consumption_kl"] / prev["metered_consumption_kl"] - 1) * 100, 2),
                   "params": {"basis": "tagged heat_demand_surge; consumption and inflow up, night flow flat",
                              "multi_cause_with_leak": t > "2025-11-30", "annotates": "Data_Pack"}})
    # 4. billing artifacts (DHN 11-30 base, JTR 12-02 scenario A)
    for dma, t in (("DMA-DHN-003", "2025-11-30T00:00:00Z"), ("DMA-JTR-002", "2025-12-02T00:00:00Z")):
        r = rows(dma).loc[t]
        ev.append({"dma_id": dma, "type": "billing_batch_artifact", "start": pd.Timestamp(t),
                   "end": pd.Timestamp(t) + pd.Timedelta(days=1), "magnitude": round(-r["al"], 1),
                   "params": {"basis": "billing_batch flag; negative apparent loss", "annotates": "Data_Pack"}})
    # 5. scenario C feed degradation (from the sensor list; end not given)
    fs = json.loads((SC / "scenario_c_stale_pressure/pressure_feed_status.json").read_text(encoding="utf-8"))
    for s in fs["sensors"]:
        if s["feed_status"] in ("stale", "offline"):
            ev.append({"dma_id": s["dma_id"], "type": "feed_stale", "start": pd.Timestamp(s["last_live_at"]),
                       "end": pd.Timestamp("2025-12-02T00:00:00Z"), "magnitude": 0,
                       "params": {"sensor_id": s["sensor_id"], "sensor_status": s["feed_status"],
                                  "end_unknown": True, "basis": "scenario C sensors[].last_live_at",
                                  "annotates": "Data_Pack"}})
    # 6. scenario B report flood
    b = read_raw_csv(SC / "scenario_b_report_flood/citizen_reports_burst.csv")
    ev.append({"dma_id": "DMA-DHN-003", "type": "viral_report_burst", "start": pd.Timestamp(b["ts"].min()),
               "end": pd.Timestamp(b["ts"].max()) + pd.Timedelta(minutes=1), "magnitude": len(b),
               "params": {"basis": "scenario B burst; metrics flat (overlay)", "metrics_flat": True,
                          "annotates": "Data_Pack"}})
    # 7. holdout self-test leak
    h = read_raw_csv(SAMPLES / "holdout_injection.csv")
    for r in h[h["ground_truth_tag"] == "physical_leak_onset"].itertuples():
        ev.append({"dma_id": r.dma_id, "type": "physical_leak_onset", "start": pd.Timestamp(r.ts),
                   "end": pd.Timestamp(r.ts) + pd.Timedelta(days=1), "magnitude": 0,
                   "params": {"basis": "holdout_injection.csv (night flow only)", "end_unknown": True,
                              "annotates": "Data_Pack holdout"}})
    ev.sort(key=lambda e: (e["start"], e["dma_id"], e["type"]))
    for i, e in enumerate(ev, 1):
        e["event_id"] = f"EV-ORIG-{i:03d}"
    return ev


def boundaries_extended(seed: int) -> dict:
    gj = json.loads((SAMPLES / "dma_boundaries.geojson").read_text(encoding="utf-8"))
    have = {f["properties"]["dma_id"] for f in gj["features"]}
    # same size as the originals (0.005 deg square), centred on the DMA centroid
    first = gj["features"][0]["geometry"]["coordinates"][0]
    half_x = (max(p[0] for p in first) - min(p[0] for p in first)) / 2
    half_y = (max(p[1] for p in first) - min(p[1] for p in first)) / 2
    feats = list(gj["features"])  # originals verbatim
    for r in read_original("dma_master").itertuples():
        if r.dma_id in have:
            continue
        lat, lon = float(r.centroid_lat), float(r.centroid_lon)
        ring = [[round(lon - half_x, 6), round(lat - half_y, 6)], [round(lon + half_x, 6), round(lat - half_y, 6)],
                [round(lon + half_x, 6), round(lat + half_y, 6)], [round(lon - half_x, 6), round(lat + half_y, 6)],
                [round(lon - half_x, 6), round(lat - half_y, 6)]]
        feats.append({"type": "Feature",
                      "properties": {"dma_id": r.dma_id, "name": r.name, "source": "generated",
                                     "generator_version": GENERATOR_VERSION, "seed": seed,
                                     "geometry_note": "synthetic square centred on the DMA centroid, same size "
                                                      "as the original polygons; illustrative only"},
                      "geometry": {"type": "Polygon", "coordinates": [ring]}})
    return {"type": "FeatureCollection", "features": feats}


def crews_extended(seed: int) -> pd.DataFrame:
    """Planned roster for the scenario days. status = planned availability for that shift."""
    orig = read_original("crews")
    out = [dict(r, source="original", generator_version="", seed="") for r in orig.to_dict("records")]
    for day in (1, 2):
        for r in orig.to_dict("records"):
            s = pd.Timestamp(r["shift_start"]) + pd.Timedelta(days=day)
            e = pd.Timestamp(r["shift_end"]) + pd.Timedelta(days=day)
            out.append(dict(r, shift_start=_ts(s), shift_end=_ts(e), status="available",
                            source="generated", generator_version=GENERATOR_VERSION, seed=str(seed)))
    df = pd.DataFrame(out, columns=list(orig.columns) + ["source", "generator_version", "seed"])
    return df.sort_values(["shift_start", "crew_id"], kind="mergesort").reset_index(drop=True)

