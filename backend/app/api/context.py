# Map and history context for the operator UI, in the same shape as ui/mock/static/*.json,
# but read from the database, so applied scenarios and closed orders show up.
import json
import threading

from sqlalchemy import select

from app.api import db
from app.api import queue as ranked
from app.api.ingest import get_sim_now, get_state
from app.api.records import table_rows, WO_OUT
from app.common.schema import DAILY, FLAGS_ONLY
from app.intel import loader

HISTORY_DAYS = 60
UI_SITE_TYPES = ["clinic", "hospital", "school"]

context_cache = {"key": None, "value": None, "json": None}
context_lock = threading.Lock()   # one build at a time; the others wait and reuse it


def boundaries():
    path = loader.GENERATED_DIR / "dma_boundaries_extended.geojson"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"type": "FeatureCollection", "features": []}


def dma_master(conn):
    out = []
    for m in table_rows(conn, db.dma_master, ("dma_id", "name", "zone_code", "lat", "lon",
                                              "population_est", "pipe_km_est")):
        out.append({"dma_id": m["dma_id"], "name": m["name"], "zone_code": m["zone_code"],
                    "centroid_lat": m["lat"], "centroid_lon": m["lon"],
                    "population_est": m["population_est"], "pipe_km_est": m["pipe_km_est"]})
    return out


def metrics_history(conn, now, days=HISTORY_DAYS):
    # one row per DMA and day: the daily values, with flags from later flags-only rows added
    t = db.dma_metrics
    daily = {}
    for r in conn.execute(select(t).where(t.c.obs_type == DAILY, t.c.ts <= now).order_by(t.c.dma_id, t.c.ts)):
        daily[(r.dma_id, r.ts[:10])] = {"dma_id": r.dma_id, "day": r.ts[:10], "nf": r.night_flow_kl_h,
                                         "cons": r.metered_consumption_kl, "inflow": r.inflow_kl,
                                         "flags": list(r.flags or []), "source": r.source}
    for r in conn.execute(select(t).where(t.c.obs_type == FLAGS_ONLY, t.c.ts <= now)):
        row = daily.get((r.dma_id, r.ts[:10]))
        if row:
            flags = set(row["flags"]) - {"ok"}
            row["flags"] = sorted(flags | set(r.flags or []))
            row["flags_applied_at"] = r.ts
    by_dma = {}
    for key in sorted(daily):
        by_dma.setdefault(key[0], []).append(daily[key])
    out = []
    for dma_id in sorted(by_dma):
        out.extend(by_dma[dma_id][-days:])
    return out


def point_checks(conn, now):
    t = db.dma_metrics
    q = select(t).where(t.c.obs_type != DAILY, t.c.obs_type != FLAGS_ONLY, t.c.ts <= now).order_by(t.c.ts)
    return [{"dma_id": r.dma_id, "ts": r.ts, "obs_type": r.obs_type, "nf": r.night_flow_kl_h,
             "cons": r.metered_consumption_kl, "inflow": r.inflow_kl, "flags": list(r.flags or [])}
            for r in conn.execute(q)]


def get_context(days=HISTORY_DAYS):
    # ~1 s of work and ~250 kB per call, and it only changes with the data: kept per data version
    # (ingest run, case change, sim clock) and the applied scenarios. Under load an uncached
    # /context was the bottleneck (load test, docs/OBSERVABILITY.md).
    with db.get_engine().connect() as conn:
        key = (ranked.data_version(conn), ranked.cache.get("generation", 0), applied_scenarios(conn), days)
    with context_lock:
        if context_cache["key"] != key:
            value = build_context(days)
            context_cache["value"] = value
            # serialised once too: FastAPI's encoder takes ~0.9 s on this payload, json.dumps ~0.1 s
            context_cache["json"] = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            context_cache["key"] = key
        return context_cache["value"]


def get_context_json(days=HISTORY_DAYS):
    get_context(days)
    return context_cache["json"]


def applied_scenarios(conn):
    return tuple(r.scenario for r in conn.execute(select(db.scenario_log).order_by(db.scenario_log.c.id)))


def build_context(days):
    with db.get_engine().connect() as conn:
        now = get_sim_now(conn)
        sites = [s for s in table_rows(conn, db.critical_sites, ("site_id", "name", "site_type", "dma_id",
                                                                 "lat", "lon", "source", "dma_assignment"))
                 if s["site_type"] in UI_SITE_TYPES]
        crews = table_rows(conn, db.crews, ("crew_id", "crew_name", "crew_type", "assignee_role", "shift",
                                            "shift_start", "shift_end", "status", "base_zone_code",
                                            "max_jobs_per_shift", "source"))
        orders = [w for w in table_rows(conn, db.work_orders, WO_OUT + ("source",))
                  if w["source"] != "generated"]
        feed = table_rows(conn, db.feed_status, ("sensor_id", "dma_id", "feed_status", "last_live_at"))
        applied = [r.scenario for r in conn.execute(select(db.scenario_log).order_by(db.scenario_log.c.id))]
        return {
            "now": now,
            "scenarios_applied": applied,
            "global_ingest_status": get_state(conn, "global_ingest_status", "ok"),
            "dma_boundaries": boundaries(),
            "dma_master": dma_master(conn),
            "critical_sites": sites,
            "crews": crews,
            "work_orders": orders,
            "metrics_history": metrics_history(conn, now, days),
            "point_checks": point_checks(conn, now),
            "feed_status": {"global_ingest_status": get_state(conn, "global_ingest_status", "ok"),
                            "sensors": feed},
        }
