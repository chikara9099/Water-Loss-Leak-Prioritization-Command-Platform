# Backend API: data ingestion, seed, scenario replay and the stored state.
#   POST /api/v1/ingest/{entity}            upload a CSV (or JSON for feed_status / work_order_update)
#   GET  /api/v1/ingest/runs, /rejects      what came in and what was rejected
#   POST /api/v1/seed, /reset               load the samples + generated data, or start over
#   POST /api/v1/scenarios/{a-e,h}/apply    replay a scenario
#   GET  /api/v1/state                      everything intel needs (POST /score format)
#   GET  /api/v1/system                     counts, clock, feed status, last runs
#   GET  /api/v1/queue                      ranked queue from intel (fallback ranker when intel is down)
#   GET  /api/v1/dma/{id}                   detail: queue item, series with baseline band, reports, orders
#   GET  /api/v1/context                    map and history context for the UI (same shape as ui/mock/static)
#   GET/POST /api/v1/cases ...              cases with review gate and append-only audit
import logging
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.api import db
from app.api import ingest
from app.api import seed as seeding
from app.api import scenarios
from app.api import records
from app.api import queue as ranked
from app.api import cases
from app.api import intel_link
from app.api import context

logging.basicConfig(level=logging.INFO, format="%(message)s")

INTEL_URL = os.getenv("INTEL_URL", "http://localhost:8001")
# the Vite dev server and preview; set CORS_ORIGINS="a,b" to change
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173").split(",")
counters = {"requests": 0, "errors": 0}
# Prometheus histogram of request latency per route template, plus counts per status class
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
latency = {}        # (method, route) -> {"buckets": [..], "sum": float, "count": int}
status_counts = {}  # (method, route, status class) -> int
queue_sources = {}  # "intel" / "fallback" -> number of /queue responses


def observe(method, route, status, seconds):
    key = (method, route)
    h = latency.get(key)
    if h is None:
        h = latency[key] = {"buckets": [0] * len(LATENCY_BUCKETS), "sum": 0.0, "count": 0}
    for i, edge in enumerate(LATENCY_BUCKETS):
        if seconds <= edge:
            h["buckets"][i] += 1
    h["sum"] += seconds
    h["count"] += 1
    skey = (method, route, str(status)[0] + "xx")
    status_counts[skey] = status_counts.get(skey, 0) + 1


class ClockBody(BaseModel):
    to: str


class ReplayBody(BaseModel):
    scenarios: list[str] = []


class OpenCaseBody(BaseModel):
    dma_id: str
    actor: str
    note: str = None


class ReviewBody(BaseModel):
    actor: str
    note: str = None


class TransitionBody(BaseModel):
    action: str
    actor: str
    note: str = None
    owner_role: str = None
    crew_id: str = None
    resolution_code: str = None


@asynccontextmanager
async def lifespan(app):
    db.init()
    if os.getenv("AUTO_SEED", "1") == "1":
        seeding.seed()
    yield


app = FastAPI(title="NRW Command API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in CORS_ORIGINS if o.strip()],
                   allow_methods=["GET", "POST"], allow_headers=["*"])


@app.middleware("http")
async def count_requests(request, call_next):
    counters["requests"] += 1
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception:
        counters["errors"] += 1
        raise
    finally:
        # route template (/api/v1/dma/{dma_id}) keeps label cardinality low
        route = request.scope.get("route")
        path = getattr(route, "path", None) or "unmatched"
        if path != "/metrics":
            observe(request.method, path, status, time.perf_counter() - start)
    if status >= 500:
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
            res = ingest.apply_work_order_update(data, source_name=name, actor="upload")
            if res["accepted"]:
                closed = cases.sync_work_order_update(ingest.read_json(data)["wo_id"], actor="upload")
                res["case_closed"] = closed["case_id"] if closed else None
            return res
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
    ranked.clear()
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


@app.post("/api/v1/replay")
def replay(body: ReplayBody):
    # the UI scenario picker: start over, seed, then apply the chosen scenarios in order
    keys = [k.lower() for k in body.scenarios]
    bad = [k for k in keys if k not in scenarios.SCENARIOS]
    if bad:
        raise HTTPException(404, "unknown scenario " + ", ".join(bad))
    seeding.reset()
    ranked.clear()
    ranked.previous_ranks.clear()
    seeding.seed()
    applied = [scenarios.apply(k) for k in keys]
    with db.get_engine().connect() as conn:
        now = ingest.get_sim_now(conn)
    ingest.log_event("replay", scenarios=keys, sim_now=now)
    return {"scenarios": keys, "sim_now": now, "applied": [a.get("scenario", k) for a, k in zip(applied, keys)]}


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
        if r.status_code == 200:
            out["intel_versions"] = r.json().get("versions")
    except httpx.HTTPError:
        out["intel"] = "down"
    out["intel_link"] = intel_link.status
    out["roles"] = intel_link.roles()
    out["database"] = "up"
    return out


@app.get("/api/v1/queue")
def queue():
    out = ranked.get_queue()
    src = out.get("source") or "unknown"
    queue_sources[src] = queue_sources.get(src, 0) + 1
    return out


@app.get("/api/v1/dma/{dma_id}")
def dma(dma_id: str, days: int = 60):
    out = ranked.dma_detail(dma_id, days)
    if out is None:
        raise HTTPException(404, "unknown DMA")
    return out


@app.get("/api/v1/context")
def ui_context(days: int = 60):
    return context.get_context(days)


@app.get("/api/v1/roles")
def roles():
    r = intel_link.roles()
    if r is None:
        raise HTTPException(503, "intel service unavailable")
    return r


@app.post("/api/v1/roles/{role}/{action}")
def role_switch(role: str, action: str):
    if action not in ("disable", "enable"):
        raise HTTPException(404, "use disable or enable")
    try:
        out = intel_link.set_role(role, action == "enable")
    except httpx.HTTPStatusError as e:
        raise HTTPException(e.response.status_code, "intel refused: " + e.response.text[:200])
    except httpx.HTTPError:
        raise HTTPException(503, "intel service unavailable")
    ranked.clear()
    ingest.log_event("role_switched", role=role, action=action)
    return out


@app.post("/api/v1/feeds/recover")
def recover_feeds():
    # Scenario C recovery: every pressure sensor reports live again at the sim clock.
    # Goes through the normal feed_status ingest, so it is validated and logged as a run.
    # Metric rows keep their stale flags until fresh readings arrive, so confidence
    # comes back only part of the way (no false certainty).
    import json
    with db.get_engine().connect() as conn:
        now = ingest.get_sim_now(conn)
        sensors = [dict(r._mapping) for r in conn.execute(select(db.feed_status))]
    doc = {
        "global_ingest_status": "ok",
        "sensors": [{"sensor_id": s["sensor_id"], "dma_id": s["dma_id"], "feed_status": "live",
                     "last_live_at": now} for s in sensors],
        "dma_metric_overlay": [],
    }
    res = ingest.ingest_feed_status(json.dumps(doc), kind="recover", source_name="feeds_recover")
    res["recovered"] = [s["sensor_id"] for s in sensors if s["feed_status"] != "live"]
    return res


@app.post("/api/v1/models/intent/{action}")
def intent_model_switch(action: str):
    # model-down demo: the reports role falls back to its keyword rules
    if action not in ("load", "unload"):
        raise HTTPException(404, "use load or unload")
    try:
        out = intel_link.set_intent_model(action == "load")
    except httpx.HTTPError:
        raise HTTPException(503, "intel service unavailable")
    ranked.clear()
    ingest.log_event("intent_model_switched", action=action)
    return out


def case_call(fn, *args, **kwargs):
    try:
        out = fn(*args, **kwargs)
    except cases.CaseError as e:
        raise HTTPException(e.code, e.message)
    ranked.clear()
    return out


@app.get("/api/v1/cases")
def case_list(status: str = None, dma_id: str = None):
    return cases.list_cases(status, dma_id)


@app.post("/api/v1/cases")
def case_open(body: OpenCaseBody):
    q = ranked.get_queue()
    item = next((i for i in q["items"] if i["dma_id"] == body.dma_id), None)
    return case_call(cases.open_case, body.dma_id, body.actor, queue_item=item, note=body.note)


@app.get("/api/v1/cases/{case_id}")
def case_get(case_id: str):
    out = cases.get_case(case_id)
    if out is None:
        raise HTTPException(404, "unknown case")
    return out


@app.post("/api/v1/cases/{case_id}/review")
def case_review(case_id: str, body: ReviewBody):
    return case_call(cases.review, case_id, body.actor, body.note)


@app.post("/api/v1/cases/{case_id}/transition")
def case_transition(case_id: str, body: TransitionBody):
    return case_call(cases.transition, case_id, body.action, body.actor, note=body.note,
                     owner_role=body.owner_role, crew_id=body.crew_id, resolution_code=body.resolution_code)


@app.get("/api/v1/audit.csv", response_class=PlainTextResponse)
def audit_export(case_id: str = None):
    return PlainTextResponse(cases.audit_csv(case_id), media_type="text/csv")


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
    lines.append("# TYPE api_http_requests_total counter")
    for (method, route, cls), n in sorted(status_counts.items()):
        lines.append('api_http_requests_total{method="%s",route="%s",status="%s"} %d' % (method, route, cls, n))
    lines.append("# TYPE api_request_duration_seconds histogram")
    for (method, route), h in sorted(latency.items()):
        labels = 'method="%s",route="%s"' % (method, route)
        for edge, n in zip(LATENCY_BUCKETS, h["buckets"]):
            lines.append('api_request_duration_seconds_bucket{%s,le="%s"} %d' % (labels, edge, n))
        lines.append('api_request_duration_seconds_bucket{%s,le="+Inf"} %d' % (labels, h["count"]))
        lines.append('api_request_duration_seconds_sum{%s} %.6f' % (labels, h["sum"]))
        lines.append('api_request_duration_seconds_count{%s} %d' % (labels, h["count"]))
    lines.append("# TYPE api_queue_responses_total counter")
    for src, n in sorted(queue_sources.items()):
        lines.append('api_queue_responses_total{source="%s"} %d' % (src, n))
    lines.append("# TYPE api_intel_fallbacks_total counter")
    lines.append("api_intel_fallbacks_total %d" % intel_link.status["fallbacks"])
    if intel_link.status["last_ms"] is not None:
        lines.append("# TYPE api_intel_last_call_ms gauge")
        lines.append("api_intel_last_call_ms %s" % intel_link.status["last_ms"])
    return "\n".join(lines) + "\n"
