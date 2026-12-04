# Seed: load the Data_Pack samples and the generated extended files into the database.
from pathlib import Path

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
