# CSV reader for intel work (GET /queue and the tests).
# Gives rows in the format of app/common/schema.py.
# Uses the generated extended files when they exist, else the Data_Pack samples.
# The backend sends the same rows from the database to POST /score.
import csv
import json
import os
from pathlib import Path

from app.common.schema import DAILY, INTRADAY_CHECK, FLAGS_ONLY
from datagen.paths import DATA_PACK, DEFAULT_OUT

DATA_PACK_DIR = DATA_PACK
GENERATED_DIR = Path(os.getenv("GENERATED_DIR", DEFAULT_OUT / "generated"))

# rows from these sources are real data; everything else is generated
REAL_SOURCES = ["original", "holdout_completed", "data_pack"]


def generated_file(name, sample_path):
    path = GENERATED_DIR / name
    if path.exists():
        return path
    return sample_path


def to_float(text):
    if text is None or text.strip() == "" or text.strip() == "null":
        return None
    return float(text)


def split_flags(text):
    if text is None or text.strip() == "":
        return ["ok"]
    return [f.strip() for f in text.split("|") if f.strip()]


def read_metrics_csv(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            ts = r["ts"]
            if ts.endswith("T00:00:00Z"):
                obs_type = DAILY
            else:
                obs_type = INTRADAY_CHECK
            source = r.get("source") or "data_pack"
            rows.append({
                "dma_id": r["dma_id"],
                "ts": ts,
                "obs_type": obs_type,
                "metered_consumption_kl": to_float(r["metered_consumption_kl"]),
                "night_flow_kl_h": to_float(r["night_flow_kl_h"]),
                "inflow_kl": to_float(r.get("inflow_kl")),
                "flags": split_flags(r["data_quality_flags"]),
                "is_generated": source not in REAL_SOURCES,
                "source": source,
            })
    return rows


def read_labels(path):
    # only for tests, never for scoring
    labels = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("ground_truth_tag"):
                labels[(r["dma_id"], r["ts"])] = r["ground_truth_tag"]
    return labels


def read_flag_overlay(path):
    # scenario C: flags only, metric values stay as they were
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rows = []
    for o in data["dma_metric_overlay"]:
        rows.append({
            "dma_id": o["dma_id"],
            "ts": o["ts"],
            "obs_type": FLAGS_ONLY,
            "metered_consumption_kl": None,
            "night_flow_kl_h": None,
            "inflow_kl": None,
            "flags": list(o["data_quality_flags"]),
            "is_generated": False,
            "source": "data_pack",
        })
    return rows


def read_holdout(path, rows):
    # holdout has night flow only. Same blind rule for every row:
    # consumption = last known value, inflow left empty, flag estimated.
    out = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            last = None
            for x in rows:
                if x["dma_id"] == r["dma_id"] and x["obs_type"] == DAILY and x["ts"] < r["ts"]:
                    if last is None or x["ts"] > last["ts"]:
                        last = x
            out.append({
                "dma_id": r["dma_id"],
                "ts": r["ts"],
                "obs_type": DAILY,
                "metered_consumption_kl": last["metered_consumption_kl"] if last else None,
                "night_flow_kl_h": float(r["night_flow_kl_h"]),
                "inflow_kl": None,
                "flags": ["estimated"],
                "is_generated": False,
                "source": "holdout_filled",
            })
    return out


def load_base_metrics():
    return read_metrics_csv(generated_file("dma_metrics_extended.csv", DATA_PACK_DIR / "samples" / "dma_metrics.csv"))


def load_sample_metrics():
    return read_metrics_csv(DATA_PACK_DIR / "samples" / "dma_metrics.csv")


def load_holdout(rows):
    # the teammate's completed holdout rows (real inflow and consumption) when present,
    # else the blind fill from night flow only
    path = GENERATED_DIR / "holdout_injection_completed.csv"
    if path.exists():
        return read_metrics_csv(path)
    return read_holdout(DATA_PACK_DIR / "samples" / "holdout_injection.csv", rows)


def scenario_path(name):
    folders = {
        "a": "scenario_a_billing_spike/dma_metrics_overlay.csv",
        "b": "scenario_b_report_flood/dma_metrics_overlay.csv",
        "c": "scenario_c_stale_pressure/pressure_feed_status.json",
        "d": "scenario_d_combined_stress/dma_metrics_overlay.csv",
        "e": "scenario_e_case_closure/dma_metrics_normalize.csv",
    }
    return DATA_PACK_DIR / "scenarios" / folders[name]


def load_scenario_metrics(name):
    path = scenario_path(name)
    if name == "c":
        return read_flag_overlay(path)
    return read_metrics_csv(path)


def empty_to_none(text):
    if text is None:
        return None
    text = text.strip()
    if text == "" or text == "null":
        return None
    return text


def read_reports_csv(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "report_id": r["report_id"],
                "ts": r["ts"],
                "channel": r["channel"],
                "text": r["text"],
                "language": r["language"],
                "landmark": empty_to_none(r.get("landmark")),
                "dma_id_hint": empty_to_none(r.get("dma_id_hint")),
                "lat": to_float(r.get("lat")),
                "lon": to_float(r.get("lon")),
                "duplicate_of": empty_to_none(r.get("duplicate_of")),
            })
    return rows


def read_gazetteer(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "landmark_id": r["landmark_id"],
                "landmark": r["landmark"],
                "aliases": [a.strip() for a in r["aliases"].split("|") if a.strip()],
                "dma_id": r["dma_id"],
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
            })
    return rows


def read_dma_master(path):
    rows = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows[r["dma_id"]] = {
                "dma_id": r["dma_id"],
                "name": r["name"],
                "zone_code": r["zone_code"],
                "lat": float(r["centroid_lat"]),
                "lon": float(r["centroid_lon"]),
                "population_est": int(r["population_est"]) if r["population_est"] else None,
                "pipe_km_est": to_float(r["pipe_km_est"]),
            }
    return rows


def load_base_reports():
    return read_reports_csv(generated_file("citizen_reports_extended.csv", DATA_PACK_DIR / "samples" / "citizen_reports.csv"))


def load_sample_reports():
    return read_reports_csv(DATA_PACK_DIR / "samples" / "citizen_reports.csv")


def load_burst_reports():
    return read_reports_csv(DATA_PACK_DIR / "scenarios" / "scenario_b_report_flood" / "citizen_reports_burst.csv")


def load_gazetteer():
    return read_gazetteer(DATA_PACK_DIR / "samples" / "landmark_gazetteer.csv")


def load_dma_master():
    return read_dma_master(DATA_PACK_DIR / "samples" / "dma_master.csv")


def read_pressure_csv(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "event_id": r["event_id"],
                "dma_id": r["dma_id"],
                "ts_start": r["ts_start"],
                "ts_end": empty_to_none(r.get("ts_end")),
                "severity": r["severity"],
                "pressure_kpa": to_float(r.get("pressure_kpa")),
                "sensor_id": empty_to_none(r.get("sensor_id")),
                "feed_status": empty_to_none(r.get("feed_status")) or "live",
            })
    return rows


def read_work_orders_csv(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "wo_id": r["wo_id"],
                "dma_id": r["dma_id"],
                "opened_at": r["opened_at"],
                "type": r["type"],
                "status": r["status"],
                "priority_hint": empty_to_none(r.get("priority_hint")),
                "sla_hours_remaining": to_float(r.get("sla_hours_remaining")),
                "assignee_role": empty_to_none(r.get("assignee_role")),
                "closed_at": empty_to_none(r.get("closed_at")),
                "resolution_code": empty_to_none(r.get("resolution_code")),
                "notes": empty_to_none(r.get("notes")),
                "source": r.get("source") or "data_pack",
            })
    return rows


def read_feed_status(path):
    # scenario C file: sensor status + global ingest status
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return {"global_ingest_status": data["global_ingest_status"], "sensors": list(data["sensors"])}


def merge_work_order_update(work_orders, update):
    # temporary copy of the scenario E merge: keep other fields, change only what the update has
    out = []
    for wo in work_orders:
        wo = dict(wo)
        if wo["wo_id"] == update["wo_id"]:
            for key in ["status", "closed_at", "resolution_code", "notes"]:
                if key in update:
                    wo[key] = update[key]
        out.append(wo)
    return out


def load_pressure_events():
    return read_pressure_csv(generated_file("pressure_events_extended.csv", DATA_PACK_DIR / "samples" / "pressure_events.csv"))


def load_work_orders():
    return read_work_orders_csv(generated_file("work_orders_extended.csv", DATA_PACK_DIR / "samples" / "work_orders.csv"))


def load_sample_pressure_events():
    return read_pressure_csv(DATA_PACK_DIR / "samples" / "pressure_events.csv")


def load_sample_work_orders():
    return read_work_orders_csv(DATA_PACK_DIR / "samples" / "work_orders.csv")


def load_feed_status():
    return read_feed_status(scenario_path("c"))


def load_work_order_update():
    with open(DATA_PACK_DIR / "scenarios" / "scenario_e_case_closure" / "work_order_update.json", encoding="utf-8") as f:
        return json.load(f)


def read_critical_sites(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "site_id": r["site_id"],
                "name": r["name"],
                "site_type": r["site_type"],
                "dma_id": r["dma_id"],
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
                "source": r.get("source") or "original",
                "dma_assignment": r.get("dma_assignment") or "given",
            })
    return rows


def read_crews(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({
                "crew_id": r["crew_id"],
                "crew_name": r["crew_name"],
                "crew_type": r["crew_type"],
                "assignee_role": empty_to_none(r.get("assignee_role")),
                "shift": r["shift"],
                "shift_start": r["shift_start"],
                "shift_end": r["shift_end"],
                "status": r["status"],
                "base_zone_code": empty_to_none(r.get("base_zone_code")),
                "max_jobs_per_shift": int(r["max_jobs_per_shift"]) if r.get("max_jobs_per_shift") else 1,
            })
    return rows


def load_critical_sites():
    return read_critical_sites(generated_file("critical_sites_extended.csv", DATA_PACK_DIR / "samples" / "critical_sites.csv"))


def load_crews():
    return read_crews(generated_file("crews_extended.csv", DATA_PACK_DIR / "samples" / "crews.csv"))
