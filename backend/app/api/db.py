 # Database tables and connection.
# PostgreSQL in Docker (DATABASE_URL), SQLite file or memory for local runs and tests.
import os
import time
from pathlib import Path

from sqlalchemy import (create_engine, MetaData, Table, Column, Integer, Float, String, Text,
                        Boolean, JSON, UniqueConstraint, select, text)
from sqlalchemy.pool import StaticPool

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_URL = "sqlite:///" + str(BACKEND_DIR / "local.db")

metadata = MetaData()

dma_master = Table(
    "dma_master", metadata,
    Column("dma_id", String(20), primary_key=True),
    Column("name", String(200)),
    Column("zone_code", String(10)),
    Column("lat", Float),
    Column("lon", Float),
    Column("population_est", Integer),
    Column("pipe_km_est", Float),
    Column("parent_dma_id", String(20)),
)

gazetteer = Table(
    "gazetteer", metadata,
    Column("landmark_id", String(20), primary_key=True),
    Column("landmark", String(200)),
    Column("aliases", JSON),
    Column("dma_id", String(20)),
    Column("lat", Float),
    Column("lon", Float),
)

critical_sites = Table(
    "critical_sites", metadata,
    Column("site_id", String(60), primary_key=True),
    Column("name", String(300)),
    Column("site_type", String(20)),
    Column("dma_id", String(20)),
    Column("lat", Float),
    Column("lon", Float),
    Column("source", String(30)),
    Column("dma_assignment", String(20)),
)

crews = Table(
    "crews", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("crew_id", String(20)),
    Column("crew_name", String(200)),
    Column("crew_type", String(30)),
    Column("assignee_role", String(60)),
    Column("shift", String(10)),
    Column("shift_start", String(20)),
    Column("shift_end", String(20)),
    Column("status", String(20)),
    Column("base_zone_code", String(10)),
    Column("max_jobs_per_shift", Integer),
    Column("source", String(30)),
    UniqueConstraint("crew_id", "shift_start"),
)

dma_metrics = Table(
    "dma_metrics", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("dma_id", String(20), index=True),
    Column("ts", String(20)),
    Column("obs_type", String(20)),   # daily / intraday_check / flags_only
    Column("metered_consumption_kl", Float),
    Column("night_flow_kl_h", Float),
    Column("inflow_kl", Float),
    Column("flags", JSON),
    Column("source", String(30)),
    Column("is_generated", Boolean),
    Column("run_id", Integer),
    UniqueConstraint("dma_id", "ts", "obs_type"),
)

citizen_reports = Table(
    "citizen_reports", metadata,
    Column("report_id", String(40), primary_key=True),
    Column("ts", String(20)),
    Column("channel", String(20)),
    Column("text", Text),
    Column("language", String(10)),
    Column("landmark", String(200)),
    Column("dma_id_hint", String(20)),
    Column("lat", Float),
    Column("lon", Float),
    Column("duplicate_of", String(40)),
    Column("source", String(30)),
    Column("run_id", Integer),
)

pressure_events = Table(
    "pressure_events", metadata,
    Column("event_id", String(40), primary_key=True),
    Column("dma_id", String(20)),
    Column("ts_start", String(20)),
    Column("ts_end", String(20)),
    Column("severity", String(10)),
    Column("pressure_kpa", Float),
    Column("sensor_id", String(30)),
    Column("feed_status", String(10)),
    Column("source", String(30)),
    Column("run_id", Integer),
)

work_orders = Table(
    "work_orders", metadata,
    Column("wo_id", String(40), primary_key=True),
    Column("dma_id", String(20)),
    Column("opened_at", String(20)),
    Column("type", String(40)),
    Column("status", String(20)),
    Column("priority_hint", String(10)),
    Column("sla_hours_remaining", Float),
    Column("assignee_role", String(60)),
    Column("closed_at", String(20)),
    Column("resolution_code", String(60)),
    Column("notes", Text),
    Column("source", String(30)),
    Column("run_id", Integer),
)

work_order_audit = Table(
    "work_order_audit", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("wo_id", String(40), index=True),
    Column("ts", String(20)),           # sim time of the change
    Column("actor", String(60)),
    Column("event", String(30)),        # ingested / status_change / update
    Column("from_status", String(20)),
    Column("to_status", String(20)),
    Column("details", JSON),
)

feed_status = Table(
    "feed_status", metadata,
    Column("sensor_id", String(30), primary_key=True),
    Column("dma_id", String(20)),
    Column("feed_status", String(10)),
    Column("last_live_at", String(20)),
    Column("run_id", Integer),
)

system_state = Table(
    "system_state", metadata,
    Column("key", String(40), primary_key=True),
    Column("value", Text),
)

ingest_runs = Table(
    "ingest_runs", metadata,
    Column("run_id", Integer, primary_key=True, autoincrement=True),
    Column("entity", String(40)),
    Column("source_name", String(300)),
    Column("kind", String(20)),          # seed / upload / scenario
    Column("started_at", Float),         # wall clock, seconds
    Column("accepted", Integer),
    Column("rejected", Integer),
    Column("duplicates", Integer),
    Column("note", Text),
)

ingest_rejects = Table(
    "ingest_rejects", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", Integer, index=True),
    Column("entity", String(40)),
    Column("row_number", Integer),
    Column("reason", Text),
    Column("row_preview", JSON),         # row without free text, for the System screen
)

validation_labels = Table(
    "validation_labels", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entity", String(40)),
    Column("dma_id", String(20)),
    Column("ts", String(20)),
    Column("tag", String(200)),
)

scenario_log = Table(
    "scenario_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scenario", String(10)),
    Column("applied_at", String(20)),    # sim time after applying
    Column("summary", JSON),
)

cases = Table(
    "cases", metadata,
    Column("case_id", String(20), primary_key=True),
    Column("dma_id", String(20), index=True),
    Column("wo_id", String(40)),
    Column("status", String(20)),          # new / acknowledged / assigned / in_progress / escalated / closed
    Column("owner_role", String(60)),
    Column("crew_id", String(20)),
    Column("priority_level", String(4)),
    Column("rank_score", Float),
    Column("review_required", Boolean),
    Column("reviewed", Boolean),
    Column("next_step", String(40)),
    Column("resolution_code", String(40)),
    Column("opened_at", String(20)),       # sim time
    Column("updated_at", String(20)),
    Column("source", String(20)),          # queue / work_order
)

# append-only: rows are only ever inserted
case_audit = Table(
    "case_audit", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("case_id", String(20), index=True),
    Column("ts", String(20)),              # sim time
    Column("actor", String(60)),
    Column("action", String(30)),
    Column("from_status", String(20)),
    Column("to_status", String(20)),
    Column("note", Text),
    Column("details", JSON),
)

engine = None


def init(url=None, wait_seconds=30):
    # create the engine and tables; retries while the database starts up
    global engine
    url = url or os.getenv("DATABASE_URL", DEFAULT_URL)
    if url in ("sqlite://", "sqlite:///:memory:"):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    elif url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False})
    else:
        engine = create_engine(url, pool_pre_ping=True)

    start = time.time()
    while True:
        try:
            metadata.create_all(engine)
            break
        except Exception:
            if time.time() - start > wait_seconds:
                raise
            time.sleep(2)
    return engine


def get_engine():
    if engine is None:
        init()
    return engine


def drop_all():
    metadata.drop_all(get_engine())
    metadata.create_all(get_engine())


def is_up():
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def get_value(key, default=None):
    with get_engine().connect() as conn:
        row = conn.execute(select(system_state.c.value).where(system_state.c.key == key)).first()
    return row[0] if row else default


def set_value(key, value):
    with get_engine().begin() as conn:
        found = conn.execute(select(system_state.c.key).where(system_state.c.key == key)).first()
        if found:
            conn.execute(system_state.update().where(system_state.c.key == key).values(value=str(value)))
        else:
            conn.execute(system_state.insert().values(key=key, value=str(value)))
