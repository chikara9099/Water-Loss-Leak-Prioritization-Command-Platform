# Backend API: data ingestion, seed, scenario replay and the stored state.
#   POST /api/v1/ingest/{entity}            upload a CSV (or JSON for feed_status / work_order_update)
#   GET  /api/v1/ingest/runs, /rejects      what came in and what was rejected
#   POST /api/v1/seed, /reset               load the samples + generated data, or start over
#   POST /api/v1/scenarios/{a-e,h}/apply    replay a scenario
#   GET  /api/v1/state                      everything intel needs (POST /score format)
#   GET  /api/v1/system                     counts, clock, feed status, last runs
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.api import db
from app.api import ingest
from app.api import seed as seeding
from app.api import scenarios
from app.api import records

logging.basicConfig(level=logging.INFO, format="%(message)s")

INTEL_URL = os.getenv("INTEL_URL", "http://localhost:8001")
counters = {"requests": 0, "errors": 0}


class ClockBody(BaseModel):
    to: str


@asynccontextmanager
async def lifespan(app):
    db.init()
    if os.getenv("AUTO_SEED", "1") == "1":
        seeding.seed()
    yield


app = FastAPI(title="NRW Command API", lifespan=lifespan)


@app.middleware("http")
async def count_requests(request, call_next):
    counters["requests"] += 1
    try:
        response = await call_next(request)
    except Exception:
        counters["errors"] += 1
        raise
    if response.status_code >= 500:
        counters["errors"] += 1
    return response


@app.get("/health")
def health():
    return {"status": "ok", "service": "api"}


@app.get("/ready")
def ready():
    if not db.is_up():
        raise HTTPException(503, "database not reachable")
    if db.get_value("seeded") != "yes":
        raise HTTPException(503, "database not seeded yet")
    return {"status": "ready"}


@app.post("/api/v1/ingest/{entity}")
async def upload(entity: str, file: UploadFile = File(...)):
    data = await file.read()
    name = file.filename or entity
    try:
        if entity == "feed_status":
            return ingest.ingest_feed_status(data, source_name=name)
        if entity == "work_order_update":
            return ingest.apply_work_order_update(data, source_name=name, actor="upload")
        if entity not in ingest.ENTITIES:
            raise HTTPException(404, "unknown entity " + entity)
        return ingest.ingest_csv(entity, data, kind="upload", source_name=name)
    except (ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "could not read file: " + str(e)[:200])


@app.get("/api/v1/ingest/runs")
def ingest_runs(limit: int = 50):
    t = db.ingest_runs
    with db.get_engine().connect() as conn:
        rows = conn.execute(select(t).order_by(t.c.run_id.desc()).limit(limit))
        return [dict(r._mapping) for r in rows]


@app.get("/api/v1/ingest/rejects")
def ingest_rejects(run_id: int = None, limit: int = 200):
    t = db.ingest_rejects
    q = select(t).order_by(t.c.id.desc()).limit(limit)
    if run_id is not None:
        q = q.where(t.c.run_id == run_id)
    with db.get_engine().connect() as conn:
        return [dict(r._mapping) for r in conn.execute(q)]


@app.post("/api/v1/seed")
def seed(samples_only: bool = False, force: bool = False):
    return seeding.seed(use_extended=not samples_only, force=force)


@app.post("/api/v1/reset")
def reset(reseed: bool = True):
    seeding.reset()
    out = {"reset": True}
    if reseed:
        out["seed"] = seeding.seed()
    return out


@app.get("/api/v1/scenarios")
def scenario_list():
    with db.get_engine().connect() as conn:
        done = scenarios.applied(conn)
    return [{"key": k, "title": scenarios.TITLES[k], "applied": k in done} for k in scenarios.SCENARIOS]


@app.post("/api/v1/scenarios/{key}/apply")
def scenario_apply(key: str):
    if key.lower() not in scenarios.SCENARIOS:
        raise HTTPException(404, "unknown scenario " + key)
    return scenarios.apply(key)


@app.post("/api/v1/clock")
def clock(body: ClockBody):
    try:
        return {"sim_now": scenarios.advance_clock(body.to)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/v1/state")
def state():
    with db.get_engine().connect() as conn:
        return {"now": ingest.get_sim_now(conn), "state": records.build_state(conn)}


@app.get("/api/v1/metrics/{dma_id}/{day}")
def metric_of_record(dma_id: str, day: str):
    with db.get_engine().connect() as conn:
        rec = records.metric_of_record(conn, dma_id, day)
        checks = records.point_checks(conn, dma_id, day)
    if rec is None and not checks:
        raise HTTPException(404, "no metric for this DMA and day")
    return {"record": rec, "point_checks": checks}


@app.get("/api/v1/work_orders/{wo_id}")
def work_order(wo_id: str):
    with db.get_engine().connect() as conn:
        wo = records.work_order(conn, wo_id)
        if wo is None:
            raise HTTPException(404, "unknown work order")
        wo["audit"] = records.work_order_audit(conn, wo_id)
    return wo


@app.get("/api/v1/system")
def system():
    with db.get_engine().connect() as conn:
        out = records.system_summary(conn)
    try:
        r = httpx.get(INTEL_URL + "/health", timeout=0.5)
        out["intel"] = "up" if r.status_code == 200 else "error"
    except httpx.HTTPError:
        out["intel"] = "down"
    out["database"] = "up"
    return out


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    lines = [
        "# TYPE api_requests_total counter",
        "api_requests_total " + str(counters["requests"]),
        "# TYPE api_errors_total counter",
        "api_errors_total " + str(counters["errors"]),
    ]
    for kind in ("accepted", "rejected", "duplicates"):
        lines.append("# TYPE ingest_rows_" + kind + "_total counter")
        for entity, n in ingest.counters[kind].items():
            lines.append('ingest_rows_' + kind + '_total{entity="' + entity + '"} ' + str(n))
    return "\n".join(lines) + "\n"
