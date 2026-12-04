# Seed: load the Data_Pack samples and the generated extended files into the database.
# A full seed runs every row through the ingest checks (~30 s in Docker). replay() needs a clean seeded
# database each time, so after the first seed we keep a copy of every table in memory and restore it.
from pathlib import Path

from sqlalchemy import Integer, text

from app.api import db
from app.api import ingest
from app.api import cases
from datagen.paths import SAMPLES, DEFAULT_OUT

GENERATED = DEFAULT_OUT / "generated"

# entity, extended file, sample file (used when the extended file is missing)
SEED_FILES = [
    ("dma_master", None, "dma_master.csv"),
    ("gazetteer", None, "landmark_gazetteer.csv"),
    ("critical_sites", "critical_sites_extended.csv", "critical_sites.csv"),
    ("crews", "crews_extended.csv", "crews.csv"),
    ("metrics", "dma_metrics_extended.csv", "dma_metrics.csv"),
    ("reports", "citizen_reports_extended.csv", "citizen_reports.csv"),
    ("pressure_events", "pressure_events_extended.csv", "pressure_events.csv"),
    ("work_orders", "work_orders_extended.csv", "work_orders.csv"),
]


def seed_file(entity, extended, sample, use_extended):
    if use_extended and extended and (GENERATED / extended).exists():
        return GENERATED / extended
    return SAMPLES / sample


def seed(use_extended=True, force=False):
    # safe to call twice: a seeded database is left alone unless force is set
    with db.get_engine().begin() as conn:
        if ingest.get_state(conn, "seeded") == "yes" and not force:
            return {"seeded": False, "reason": "already seeded", "runs": []}
    runs = []
    for entity, extended, sample in SEED_FILES:
        path = seed_file(entity, extended, sample, use_extended)
        res = ingest.ingest_csv(entity, Path(path), kind="seed", source_name=path.name)
        runs.append({"entity": entity, "file": path.name, "accepted": res["accepted"],
                     "rejected": len(res["rejected"]), "duplicates": res["duplicates"]})
    opened = cases.cases_from_work_orders()
    runs.append({"entity": "cases", "file": "open work orders", "accepted": opened, "rejected": 0, "duplicates": 0})
    with db.get_engine().begin() as conn:
        ingest.set_state(conn, "seeded", "yes")
        ingest.set_state(conn, "seed_mode", "extended" if use_extended else "samples")
    ingest.log_event("seed_done", mode="extended" if use_extended else "samples",
                     rows=sum(r["accepted"] for r in runs))
    return {"seeded": True, "runs": runs}


def reset():
    db.drop_all()
    ingest.log_event("reset")


# the clean seeded database: {"key": source files signature, "tables": {name: [row dicts]}}
snapshot = {"key": None, "tables": None}


def files_key(use_extended):
    # which seed files would be used and when they last changed: a new datagen run invalidates the copy
    key = [use_extended]
    for entity, extended, sample in SEED_FILES:
        path = seed_file(entity, extended, sample, use_extended)
        key.append((str(path), path.stat().st_mtime_ns if path.exists() else None))
    return tuple(key)


def take_snapshot(key):
    tables = {}
    with db.get_engine().connect() as conn:
        for table in db.metadata.sorted_tables:
            tables[table.name] = [dict(r._mapping) for r in conn.execute(table.select())]
    snapshot.update(key=key, tables=tables)


def restore_snapshot():
    engine = db.get_engine()
    with engine.begin() as conn:
        for table in reversed(db.metadata.sorted_tables):
            conn.execute(table.delete())
        for table in db.metadata.sorted_tables:
            rows = snapshot["tables"][table.name]
            if rows:
                conn.execute(table.insert(), rows)
        if engine.dialect.name == "postgresql":
            # rows went in with their ids: move each id sequence past them so new inserts do not collide
            for table in db.metadata.sorted_tables:
                for col in table.primary_key.columns:
                    if isinstance(col.type, Integer) and col.autoincrement in (True, "auto"):
                        conn.execute(text(
                            f"SELECT setval(pg_get_serial_sequence('{table.name}', '{col.name}'), "
                            f"COALESCE((SELECT MAX({col.name}) FROM {table.name}), 0) + 1, false)"))


def fresh_seed(use_extended=True):
    # reset + seed, from the in-memory copy when the seed files have not changed since it was taken
    key = files_key(use_extended)
    if snapshot["key"] == key:
        restore_snapshot()
        ingest.log_event("seed_restored", tables=len(snapshot["tables"]))
        return {"restored": True}
    reset()
    result = seed(use_extended=use_extended)
    take_snapshot(key)
    return {"restored": False, **result}
