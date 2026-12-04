# Read side: what the stored data says now.
from sqlalchemy import select, func

from app.api import db
from app.api.ingest import get_state, get_sim_now, count_rows
from app.common.schema import DAILY, INTRADAY_CHECK, FLAGS_ONLY

METRIC_OUT = ("dma_id", "ts", "obs_type", "metered_consumption_kl", "night_flow_kl_h", "inflow_kl",
              "flags", "is_generated", "source")


def metric_row(r):
    return {k: r[k] for k in METRIC_OUT}


def metric_of_record(conn, dma_id, day):
    # the daily row of that day; flags from later flags-only rows are added,
    # but the values and the original ts stay as they were stored
    t = db.dma_metrics
    row = conn.execute(select(t).where(t.c.dma_id == dma_id, t.c.obs_type == DAILY,
                                       t.c.ts == day + "T00:00:00Z")).first()
    if row is None:
        return None
    rec = metric_row(row._mapping)
    rec["data_quality_flags"] = list(rec.pop("flags") or [])

    next_daily = conn.execute(select(t.c.ts).where(t.c.dma_id == dma_id, t.c.obs_type == DAILY,
                                                  t.c.ts > rec["ts"]).order_by(t.c.ts)).first()
    q = select(t).where(t.c.dma_id == dma_id, t.c.obs_type == FLAGS_ONLY, t.c.ts >= rec["ts"])
    if next_daily:
        q = q.where(t.c.ts < next_daily[0])
    for o in conn.execute(q.order_by(t.c.ts)):
        flags = set(rec["data_quality_flags"]) - {"ok"}
        rec["data_quality_flags"] = sorted(flags | set(o.flags or []))
        rec["flags_applied_at"] = o.ts
    return rec


def point_checks(conn, dma_id, day):
    t = db.dma_metrics
    rows = conn.execute(select(t).where(t.c.dma_id == dma_id, t.c.obs_type == INTRADAY_CHECK,
                                        t.c.ts.like(day + "T%")).order_by(t.c.ts))
    out = []
    for r in rows:
        rec = metric_row(r._mapping)
        rec["data_quality_flags"] = list(rec.pop("flags") or [])
        out.append(rec)
    return out


def feed_state(conn, dma_id):
    # worst status of the DMA's sensors; no sensor row means live
    order = {"live": 0, "stale": 1, "offline": 2}
    worst = "live"
    for r in conn.execute(select(db.feed_status.c.feed_status).where(db.feed_status.c.dma_id == dma_id)):
        if order.get(r[0], 0) > order[worst]:
            worst = r[0]
    return worst


def resolve_crew(conn, role, at_ts, need_type=None):
    t = db.crews
    q = select(t.c.crew_id).where(t.c.assignee_role == role, t.c.status == "available",
                                  t.c.shift_start <= at_ts, t.c.shift_end > at_ts)
    if need_type:
        q = q.where(t.c.crew_type == need_type)
    row = conn.execute(q.order_by(t.c.crew_id)).first()
    return row[0] if row else None


WO_OUT = ("wo_id", "dma_id", "opened_at", "type", "status", "priority_hint", "sla_hours_remaining",
          "assignee_role", "closed_at", "resolution_code", "notes")


def work_order(conn, wo_id):
    row = conn.execute(select(db.work_orders).where(db.work_orders.c.wo_id == wo_id)).first()
    if row is None:
        return None
    rec = {k: row._mapping[k] for k in WO_OUT}
    rec["source"] = row.source
    return rec


def work_order_audit(conn, wo_id):
    t = db.work_order_audit
    out = []
    for r in conn.execute(select(t).where(t.c.wo_id == wo_id).order_by(t.c.id)):
        out.append({"event": r.event, "ts": r.ts, "actor": r.actor, "from": r.from_status,
                    "to": r.to_status, **(r.details or {})})
    return out


def table_rows(conn, table, fields):
    return [{k: r._mapping[k] for k in fields} for r in conn.execute(select(table))]


def build_state(conn):
    # everything intel needs, in the POST /score format; ground_truth_tag is never here
    t = db.dma_metrics
    metrics = [metric_row(r._mapping) for r in conn.execute(select(t).order_by(t.c.dma_id, t.c.ts))]
    for m in metrics:
        m["flags"] = list(m["flags"] or [])
    sensors = table_rows(conn, db.feed_status, ("sensor_id", "dma_id", "feed_status", "last_live_at"))
    feed = None
    if sensors:
        feed = {"global_ingest_status": get_state(conn, "global_ingest_status", "ok"), "sensors": sensors}
    return {
        "metrics": metrics,
        "reports": table_rows(conn, db.citizen_reports, ("report_id", "ts", "channel", "text", "language",
                                                          "landmark", "dma_id_hint", "lat", "lon",
                                                          "duplicate_of")),
        "pressure_events": table_rows(conn, db.pressure_events, ("event_id", "dma_id", "ts_start", "ts_end",
                                                                  "severity", "pressure_kpa", "sensor_id",
                                                                  "feed_status")),
        "work_orders": table_rows(conn, db.work_orders, WO_OUT + ("source",)),
        "feed": feed,
        "master": table_rows(conn, db.dma_master, ("dma_id", "name", "zone_code", "lat", "lon",
                                                   "population_est", "pipe_km_est")),
        "gazetteer": table_rows(conn, db.gazetteer, ("landmark_id", "landmark", "aliases", "dma_id",
                                                     "lat", "lon")),
        "critical_sites": table_rows(conn, db.critical_sites, ("site_id", "name", "site_type", "dma_id",
                                                               "lat", "lon", "source", "dma_assignment")),
        "crews": table_rows(conn, db.crews, ("crew_id", "crew_name", "crew_type", "assignee_role", "shift",
                                             "shift_start", "shift_end", "status", "base_zone_code",
                                             "max_jobs_per_shift")),
    }


def system_summary(conn):
    counts = {}
    for name in ("dma_master", "gazetteer", "critical_sites", "crews", "dma_metrics", "citizen_reports",
                 "pressure_events", "work_orders", "feed_status", "ingest_rejects", "validation_labels"):
        counts[name] = count_rows(conn, db.metadata.tables[name])
    t = db.dma_metrics
    generated = conn.execute(select(func.count()).select_from(t).where(t.c.is_generated.is_(True))).scalar()
    runs = conn.execute(select(db.ingest_runs).order_by(db.ingest_runs.c.run_id.desc()).limit(10))
    applied = [r.scenario for r in conn.execute(select(db.scenario_log).order_by(db.scenario_log.c.id))]
    return {
        "sim_now": get_sim_now(conn),
        "global_ingest_status": get_state(conn, "global_ingest_status", "ok"),
        "seeded": get_state(conn, "seeded", "no") == "yes",
        "scenarios_applied": applied,
        "counts": counts,
        "generated_metric_rows": generated,
        "feed": table_rows(conn, db.feed_status, ("sensor_id", "dma_id", "feed_status", "last_live_at")),
        "last_runs": [{"run_id": r.run_id, "entity": r.entity, "kind": r.kind, "source": r.source_name,
                       "accepted": r.accepted, "rejected": r.rejected, "duplicates": r.duplicates}
                      for r in runs],
    }


def open_cases_by_dma(conn):
    out = {}
    q = select(db.cases).where(db.cases.c.status != "closed").order_by(db.cases.c.case_id)
    for r in conn.execute(q):
        out.setdefault(r.dma_id, {"case_id": r.case_id, "status": r.status, "owner": r.owner_role,
                                  "crew_id": r.crew_id, "wo_id": r.wo_id, "reviewed": r.reviewed})
    return out


def cases_for_dma(conn, dma_id):
    q = select(db.cases).where(db.cases.c.dma_id == dma_id).order_by(db.cases.c.case_id)
    return [dict(r._mapping) for r in conn.execute(q)]
