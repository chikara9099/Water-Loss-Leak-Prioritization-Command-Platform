# Ingest: read a CSV or JSON file, check every row, store the good rows, log the bad ones.
# Bad rows are rejected before anything is merged, so they never touch stored values.
import csv
import io
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import select, func

from app.api import db
from app.api import observe
from app.common import metrics
from app.common.schema import QUALITY_FLAGS, DAILY, INTRADAY_CHECK, FLAGS_ONLY
from app.common.clock import DEFAULT_SIM_NOW
from datagen import schemas as ds

log = logging.getLogger("api")

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
REAL_SOURCES = ("original", "holdout_completed", "data_pack", "upload", "scenario")

# entity name in the API -> (schema name used by datagen, table)
ENTITIES = {
    "dma_master": ("dma_master", db.dma_master),
    "gazetteer": ("landmark_gazetteer", db.gazetteer),
    "critical_sites": ("critical_sites", db.critical_sites),
    "crews": ("crews", db.crews),
    "metrics": ("dma_metrics", db.dma_metrics),
    "reports": ("citizen_reports", db.citizen_reports),
    "pressure_events": ("pressure_events", db.pressure_events),
    "work_orders": ("work_orders", db.work_orders),
}
JSON_ENTITIES = ("feed_status", "work_order_update")

# simple counters for /metrics
counters = {"accepted": {}, "rejected": {}, "duplicates": {}}


def log_event(event, **fields):
    fields = metrics.mask_log_fields(fields)
    fields["event"] = event
    log.info(json.dumps(fields, ensure_ascii=False))


def ts_ok(text):
    if not isinstance(text, str) or not TS_RE.match(text):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
        return True
    except ValueError:
        return False


def read_csv_rows(source):
    # source is a Path, a path string (one line), bytes, or the file text
    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source):
        text = Path(source).read_text(encoding="utf-8-sig")
    elif isinstance(source, bytes):
        text = source.decode("utf-8-sig")
    else:
        text = source
    return list(csv.DictReader(io.StringIO(text)))


def read_json(source):
    # source is a Path, a path string, bytes, or the JSON text
    if isinstance(source, bytes):
        source = source.decode("utf-8")
    if isinstance(source, Path) or not source.lstrip().startswith(("{", "[")):
        return json.loads(Path(source).read_text(encoding="utf-8"))
    return json.loads(source)


def known_dmas(conn):
    return set(r[0] for r in conn.execute(select(db.dma_master.c.dma_id)))


def to_float(value):
    if value in ("", None):
        return None
    return float(value)


def preview(row):
    # row for the reject log, without free text (reports text and notes are never logged)
    out = {}
    for k, v in row.items():
        if k in ("text", "notes"):
            out[k] = "(hidden)"
        else:
            out[k] = v if v is None or len(str(v)) <= 80 else str(v)[:80]
    return out


# ---------- per entity checks; each returns (reason or None, record for the table)

def schema_errors(schema_name, row):
    inst = ds.to_instance(schema_name, row)
    bad_cols = ds.column_problems(schema_name, row.keys())
    if bad_cols:
        return "unknown columns: " + ", ".join(bad_cols), inst
    errors = sorted(ds.validator(schema_name).iter_errors(inst), key=lambda e: list(e.path))
    if errors:
        e = errors[0]
        field = ".".join(str(p) for p in e.path) or "row"
        return field + ": " + e.message, inst
    return None, inst


def check_metric(row, dmas):
    if not row.get("dma_id"):
        return "empty dma_id", None
    if row["dma_id"] not in dmas:
        return "unknown dma_id " + row["dma_id"], None
    if not ts_ok(row.get("ts")):
        return "invalid timestamp", None
    for col in ("metered_consumption_kl", "night_flow_kl_h", "inflow_kl"):
        try:
            v = float(row.get(col))
        except (TypeError, ValueError):
            return "non-numeric " + col, None
        if v < 0:
            return "negative " + col, None
    flags = [t for t in (row.get("data_quality_flags") or "").split("|") if t]
    if not flags:
        return "empty data_quality_flags", None
    for t in flags:
        if t not in QUALITY_FLAGS:
            return "unknown data_quality_flags token " + t, None
    reason, _ = schema_errors("dma_metrics", row)
    if reason:
        return reason, None
    source = row.get("source") or "data_pack"
    rec = {
        "dma_id": row["dma_id"],
        "ts": row["ts"],
        "obs_type": DAILY if row["ts"].endswith("T00:00:00Z") else INTRADAY_CHECK,
        "metered_consumption_kl": float(row["metered_consumption_kl"]),
        "night_flow_kl_h": float(row["night_flow_kl_h"]),
        "inflow_kl": float(row["inflow_kl"]),
        "flags": flags,
        "source": source,
        "is_generated": source not in REAL_SOURCES,
    }
    return None, rec


def check_report(row, dmas):
    reason, inst = schema_errors("citizen_reports", row)
    if reason:
        return reason, None
    hint = inst.get("dma_id_hint")
    if hint and hint not in dmas:
        return "unknown dma_id_hint " + hint, None
    rec = {k: inst.get(k) for k in ("report_id", "ts", "channel", "text", "language", "landmark",
                                     "dma_id_hint", "lat", "lon", "duplicate_of")}
    for k in ("landmark", "dma_id_hint", "duplicate_of"):
        if rec[k] == "":
            rec[k] = None
    rec["source"] = row.get("source") or "data_pack"
    return None, rec


def check_pressure(row, dmas):
    reason, inst = schema_errors("pressure_events", row)
    if reason:
        return reason, None
    if inst["dma_id"] not in dmas:
        return "unknown dma_id " + inst["dma_id"], None
    if inst.get("ts_end") and inst["ts_end"] < inst["ts_start"]:
        return "ts_end before ts_start", None
    rec = {k: inst.get(k) for k in ("event_id", "dma_id", "ts_start", "ts_end", "severity",
                                     "pressure_kpa", "sensor_id", "feed_status")}
    rec["source"] = row.get("source") or "data_pack"
    return None, rec


def check_work_order(row, dmas):
    reason, inst = schema_errors("work_orders", row)
    if reason:
        return reason, None
    if inst["dma_id"] not in dmas:
        return "unknown dma_id " + inst["dma_id"], None
    rec = {k: inst.get(k) for k in ("wo_id", "dma_id", "opened_at", "type", "status", "priority_hint",
                                     "sla_hours_remaining", "assignee_role", "closed_at",
                                     "resolution_code", "notes")}
    rec["source"] = row.get("source") or "data_pack"
    return None, rec


def check_crew(row, dmas):
    reason, inst = schema_errors("crews", row)
    if reason:
        return reason, None
    if inst["shift_end"] <= inst["shift_start"]:
        return "shift_end not after shift_start", None
    rec = {k: inst.get(k) for k in ("crew_id", "crew_name", "crew_type", "assignee_role", "shift",
                                     "shift_start", "shift_end", "status", "base_zone_code",
                                     "max_jobs_per_shift")}
    rec["source"] = row.get("source") or "data_pack"
    return None, rec


def check_site(row, dmas):
    reason, inst = schema_errors("critical_sites", row)
    if reason:
        return reason, None
    if inst["dma_id"] not in dmas:
        return "unknown dma_id " + inst["dma_id"], None
    rec = {k: inst.get(k) for k in ("site_id", "name", "site_type", "dma_id", "lat", "lon")}
    rec["source"] = row.get("source") or "data_pack"
    rec["dma_assignment"] = row.get("dma_assignment") or "given"
    return None, rec


def check_master(row, dmas):
    reason, inst = schema_errors("dma_master", row)
    if reason:
        return reason, None
    rec = {
        "dma_id": inst["dma_id"],
        "name": inst.get("name"),
        "zone_code": inst.get("zone_code"),
        "lat": inst.get("centroid_lat"),
        "lon": inst.get("centroid_lon"),
        "population_est": inst.get("population_est"),
        "pipe_km_est": inst.get("pipe_km_est"),
        "parent_dma_id": inst.get("parent_dma_id") or None,
    }
    return None, rec


def check_gazetteer(row, dmas):
    reason, inst = schema_errors("landmark_gazetteer", row)
    if reason:
        return reason, None
    if inst["dma_id"] not in dmas:
        return "unknown dma_id " + inst["dma_id"], None
    rec = {
        "landmark_id": inst["landmark_id"],
        "landmark": inst["landmark"],
        "aliases": [a.strip() for a in inst["aliases"].split("|") if a.strip()],
        "dma_id": inst["dma_id"],
        "lat": inst["lat"],
        "lon": inst["lon"],
    }
    return None, rec


CHECKS = {
    "dma_master": check_master,
    "gazetteer": check_gazetteer,
    "critical_sites": check_site,
    "crews": check_crew,
    "metrics": check_metric,
    "reports": check_report,
    "pressure_events": check_pressure,
    "work_orders": check_work_order,
}


def row_key(entity, rec):
    if entity == "metrics":
        return (rec["dma_id"], rec["ts"], rec["obs_type"])
    if entity == "crews":
        return (rec["crew_id"], rec["shift_start"])
    table = ENTITIES[entity][1]
    return rec[list(table.primary_key.columns)[0].name]


def existing_row(conn, entity, key):
    table = ENTITIES[entity][1]
    if entity == "metrics":
        q = select(table).where(table.c.dma_id == key[0], table.c.ts == key[1], table.c.obs_type == key[2])
    elif entity == "crews":
        q = select(table).where(table.c.crew_id == key[0], table.c.shift_start == key[1])
    else:
        pk = list(table.primary_key.columns)[0]
        q = select(table).where(pk == key)
    row = conn.execute(q).first()
    return row._mapping if row else None


def new_run(conn, entity, source_name, kind):
    res = conn.execute(db.ingest_runs.insert().values(
        entity=entity, source_name=str(source_name)[-300:], kind=kind, started_at=time.time(),
        accepted=0, rejected=0, duplicates=0))
    return res.inserted_primary_key[0]


def finish_run(conn, run_id, entity, accepted, rejects, duplicates, note=None):
    conn.execute(db.ingest_runs.update().where(db.ingest_runs.c.run_id == run_id).values(
        accepted=accepted, rejected=len(rejects), duplicates=duplicates, note=note))
    for r in rejects:
        conn.execute(db.ingest_rejects.insert().values(
            run_id=run_id, entity=entity, row_number=r["row"], reason=r["reason"], row_preview=r["preview"]))
        log_event("ingest_reject", entity=entity, run_id=run_id, row=r["row"], reason=r["reason"])
    counters["accepted"][entity] = counters["accepted"].get(entity, 0) + accepted
    counters["rejected"][entity] = counters["rejected"].get(entity, 0) + len(rejects)
    counters["duplicates"][entity] = counters["duplicates"].get(entity, 0) + duplicates
    observe.INGEST_ROWS.inc(accepted, entity=entity, status="accepted")
    observe.INGEST_ROWS.inc(len(rejects), entity=entity, status="rejected")
    observe.INGEST_ROWS.inc(duplicates, entity=entity, status="duplicate")
    observe.INGEST_ACCEPTED.inc(accepted, entity=entity)
    observe.INGEST_REJECTED.inc(len(rejects), entity=entity)
    observe.INGEST_DUPLICATES.inc(duplicates, entity=entity)


def ingest_csv(entity, source, kind="upload", source_name=None):
    # returns {"run_id", "entity", "accepted", "rejected": [{row, reason}], "duplicates"}
    if entity not in CHECKS:
        raise ValueError("unknown entity " + entity)
    rows = read_csv_rows(source)
    source_name = source_name or (str(source) if isinstance(source, Path) else entity)
    table = ENTITIES[entity][1]
    check = CHECKS[entity]

    with db.get_engine().begin() as conn:
        dmas = known_dmas(conn)
        run_id = new_run(conn, entity, source_name, kind)
        accepted = 0
        duplicates = 0
        rejects = []
        seen = set()
        labels = []
        for i, row in enumerate(rows, 1):
            row = {k: (v if v is not None else "") for k, v in row.items() if k is not None}
            tag = row.pop("ground_truth_tag", "")
            row.pop("notes_for_team_validation", None)
            try:
                reason, rec = check(row, dmas)
            except Exception as e:
                reason, rec = "could not read row: " + type(e).__name__, None
            if reason:
                rejects.append({"row": i, "reason": reason, "preview": preview(row)})
                continue
            if entity == "dma_master":
                dmas.add(rec["dma_id"])
            key = row_key(entity, rec)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            old = existing_row(conn, entity, key)
            if "run_id" in table.c:
                rec["run_id"] = run_id
            if old is not None:
                # generated rows give way to real rows; anything else keeps the first copy
                if entity == "metrics" and old["is_generated"] and not rec["is_generated"]:
                    conn.execute(table.delete().where(table.c.id == old["id"]))
                else:
                    duplicates += 1
                    continue
            conn.execute(table.insert().values(**rec))
            if entity == "work_orders":
                conn.execute(db.work_order_audit.insert().values(
                    wo_id=rec["wo_id"], ts=get_sim_now(conn), actor="ingest", event="ingested",
                    from_status=None, to_status=rec["status"], details={"run_id": run_id}))
            if tag and entity == "metrics":
                labels.append({"entity": "dma_metrics", "dma_id": rec["dma_id"], "ts": rec["ts"], "tag": tag})
            accepted += 1
        if labels:
            conn.execute(db.validation_labels.insert(), labels)
        finish_run(conn, run_id, entity, accepted, rejects, duplicates)

    log_event("ingest_run", entity=entity, run_id=run_id, kind=kind, accepted=accepted,
              rejected=len(rejects), duplicates=duplicates)
    return {"run_id": run_id, "entity": entity, "accepted": accepted, "duplicates": duplicates,
            "rejected": [{"row": r["row"], "reason": r["reason"]} for r in rejects]}


# ---------- JSON files: scenario C feed status, scenario E work order update

def json_validator(schema_file):
    schema = json.loads((ds.SCHEMAS / schema_file).read_text(encoding="utf-8"))
    checker = FormatChecker()

    @checker.checks("date-time")
    def strict_ts(value):
        return not isinstance(value, str) or ts_ok(value)

    return Draft202012Validator(schema, format_checker=checker)


def first_error(validator, doc):
    errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.path))
    if not errors:
        return None
    e = errors[0]
    return (".".join(str(p) for p in e.path) or "file") + ": " + e.message


def ingest_feed_status(source, kind="upload", source_name="pressure_feed_status.json"):
    doc = read_json(source)
    with db.get_engine().begin() as conn:
        run_id = new_run(conn, "feed_status", source_name, kind)
        dmas = known_dmas(conn)
        reason = first_error(json_validator("pressure_feed_status.schema.json"), doc)
        if reason is None:
            for s in doc["sensors"] + doc["dma_metric_overlay"]:
                if s["dma_id"] not in dmas:
                    reason = "unknown dma_id " + s["dma_id"]
                    break
        if reason:
            rejects = [{"row": 0, "reason": reason, "preview": {"file": source_name}}]
            finish_run(conn, run_id, "feed_status", 0, rejects, 0)
            return {"run_id": run_id, "entity": "feed_status", "accepted": 0, "duplicates": 0,
                    "rejected": [{"row": 0, "reason": reason}]}

        for s in doc["sensors"]:
            values = {"dma_id": s["dma_id"], "feed_status": s["feed_status"],
                      "last_live_at": s["last_live_at"], "run_id": run_id}
            found = conn.execute(select(db.feed_status.c.sensor_id).where(
                db.feed_status.c.sensor_id == s["sensor_id"])).first()
            if found:
                conn.execute(db.feed_status.update().where(
                    db.feed_status.c.sensor_id == s["sensor_id"]).values(**values))
            else:
                conn.execute(db.feed_status.insert().values(sensor_id=s["sensor_id"], **values))

        duplicates = 0
        for o in doc["dma_metric_overlay"]:
            # flags only: values stay on the last daily row, this row keeps the flags and when they apply
            key = (o["dma_id"], o["ts"], FLAGS_ONLY)
            if existing_row(conn, "metrics", key):
                duplicates += 1
                continue
            conn.execute(db.dma_metrics.insert().values(
                dma_id=o["dma_id"], ts=o["ts"], obs_type=FLAGS_ONLY, metered_consumption_kl=None,
                night_flow_kl_h=None, inflow_kl=None, flags=list(o["data_quality_flags"]),
                source="scenario", is_generated=False, run_id=run_id))
        accepted = len(doc["sensors"]) + len(doc["dma_metric_overlay"]) - duplicates
        set_state(conn, "global_ingest_status", doc["global_ingest_status"])
        finish_run(conn, run_id, "feed_status", accepted, [], duplicates)
    log_event("ingest_run", entity="feed_status", run_id=run_id, kind=kind, accepted=accepted,
              rejected=0, duplicates=duplicates)
    return {"run_id": run_id, "entity": "feed_status", "accepted": accepted, "duplicates": duplicates,
            "rejected": []}


def apply_work_order_update(source, kind="upload", source_name="work_order_update.json", actor="replay"):
    doc = read_json(source)
    with db.get_engine().begin() as conn:
        run_id = new_run(conn, "work_order_update", source_name, kind)
        reason = first_error(json_validator("work_order_update.schema.json"), doc)
        old = None
        if reason is None:
            old = existing_row(conn, "work_orders", doc["wo_id"])
            if old is None:
                reason = "unknown wo_id " + doc["wo_id"]
        if reason:
            rejects = [{"row": 0, "reason": reason, "preview": {"file": source_name}}]
            finish_run(conn, run_id, "work_order_update", 0, rejects, 0)
            return {"run_id": run_id, "entity": "work_order_update", "accepted": 0, "duplicates": 0,
                    "rejected": [{"row": 0, "reason": reason}]}

        # merge by wo_id: only the fields in the file change, the owner stays
        changes = {k: v for k, v in doc.items() if k != "wo_id" and k in db.work_orders.c}
        changes["run_id"] = run_id
        conn.execute(db.work_orders.update().where(db.work_orders.c.wo_id == doc["wo_id"]).values(**changes))
        event = "status_change" if old["status"] != doc["status"] else "update"
        details = {k: doc.get(k) for k in ("closed_at", "resolution_code", "notes") if k in doc}
        details["run_id"] = run_id
        conn.execute(db.work_order_audit.insert().values(
            wo_id=doc["wo_id"], ts=doc.get("closed_at") or get_sim_now(conn), actor=actor, event=event,
            from_status=old["status"], to_status=doc["status"], details=details))
        finish_run(conn, run_id, "work_order_update", 1, [], 0)
    log_event("work_order_update", wo_id=doc["wo_id"], run_id=run_id, from_status=old["status"],
              to_status=doc["status"])
    return {"run_id": run_id, "entity": "work_order_update", "accepted": 1, "duplicates": 0, "rejected": []}


# ---------- small state helpers that work inside an open connection

def get_state(conn, key, default=None):
    row = conn.execute(select(db.system_state.c.value).where(db.system_state.c.key == key)).first()
    return row[0] if row else default


def set_state(conn, key, value):
    found = conn.execute(select(db.system_state.c.key).where(db.system_state.c.key == key)).first()
    if found:
        conn.execute(db.system_state.update().where(db.system_state.c.key == key).values(value=str(value)))
    else:
        conn.execute(db.system_state.insert().values(key=key, value=str(value)))


def get_sim_now(conn):
    return get_state(conn, "sim_now", os.getenv("SIM_NOW", DEFAULT_SIM_NOW))


def count_rows(conn, table):
    return conn.execute(select(func.count()).select_from(table)).scalar()
