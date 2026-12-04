# Ranked queue for the backend: state from the database -> intel /score (or fallback).
# The result is cached until new data arrives, the clock moves, or a role is switched.
import threading
import time
from datetime import datetime, timezone
from statistics import median

from sqlalchemy import select, func

from app.api import db
from app.api import observe
from app.api import intel_link
from app.api import records
from app.api.ingest import get_sim_now, log_event
from app.common.schema import DAILY

# same bands as the operator UI (natural breaks in the ranker output)
PRIORITY_LEVELS = [(0.5, "P1"), (0.15, "P2"), (0.03, "P3"), (0.0, "P4")]
FALLBACK_RETRY_SECONDS = 10

cache = {"key": None, "queue": None, "built_at": 0.0, "state": None, "now": None}
previous_ranks = {}
# one rebuild at a time. Without it, when the fallback queue expires every concurrent request
# retries intel at once, and with intel stopped each of them waits ~6 s for the failed lookup.
rebuild_lock = threading.Lock()


def data_version(conn):
    last_run = conn.execute(select(func.max(db.ingest_runs.c.run_id))).scalar() or 0
    last_case = conn.execute(select(func.max(db.case_audit.c.id))).scalar() or 0
    return (last_run, last_case, get_sim_now(conn))


def clear():
    # other caches keyed on the data (the UI context) include this, so they drop too
    cache["generation"] = cache.get("generation", 0) + 1
    cache["key"] = None
    cache["queue"] = None
    cache["built_at"] = 0.0
    cache["state"] = None
    cache["now"] = None


def priority_level(score):
    for limit, name in PRIORITY_LEVELS:
        if score >= limit:
            return name
    return "P4"


def cached(key):
    # the cached queue if it is still good for this data version, else None.
    # A fallback queue is kept only a few seconds, then intel is tried again.
    if cache["key"] == key and cache["queue"] is not None:
        if cache["queue"].get("source") == "intel" or time.time() - cache["built_at"] < FALLBACK_RETRY_SECONDS:
            return cache["queue"]
    return None


def get_queue():
    with db.get_engine().connect() as conn:
        key = data_version(conn)
    queue = cached(key)
    if queue is not None:
        observe.QUEUE_CACHE.inc(result="hit")
        return queue
    if cache["key"] == key and cache["queue"] is not None:
        # same data, only the intel retry is due: one request retries, the others keep the
        # fallback queue meanwhile instead of all waiting on intel
        if not rebuild_lock.acquire(blocking=False):
            observe.QUEUE_CACHE.inc(result="hit")
            return cache["queue"]
    else:
        # new data: wait for the one rebuild, then use its result
        rebuild_lock.acquire()
    try:
        queue = cached(key)
        if queue is not None:
            observe.QUEUE_CACHE.inc(result="hit")
            return queue
        observe.QUEUE_CACHE.inc(result="miss")
        return build(key)
    finally:
        rebuild_lock.release()


def build(key):
    with db.get_engine().connect() as conn:
        state = records.build_state(conn)
        now = get_sim_now(conn)
        open_cases = records.open_cases_by_dma(conn)
        applied = [r.scenario for r in conn.execute(select(db.scenario_log).order_by(db.scenario_log.c.id))]

    queue = intel_link.score(state, now)
    queue["scenarios"] = applied
    for item in queue["items"]:
        item["priority_level"] = priority_level(item["rank_score"])
        old = previous_ranks.get(item["dma_id"])
        item["rank_change"] = (old - item["rank"]) if old is not None else 0
        case = open_cases.get(item["dma_id"])
        item["case"] = case
        item["owner"] = case["owner"] if case else None
        item["status"] = case["status"] if case else "new"
    if queue.get("source") == "intel":
        for item in queue["items"]:
            previous_ranks[item["dma_id"]] = item["rank"]
    cache["key"] = key
    cache["queue"] = queue
    cache["built_at"] = time.time()
    # DMA detail reads the same state, so it is kept with the queue
    cache["state"] = state
    cache["now"] = now
    note_queue(queue, state, now)
    log_event("queue_built", source=queue.get("source"), now=now, items=len(queue["items"]))
    return queue


def note_queue(queue, state, now):
    source = queue.get("source", "intel")
    observe.QUEUE_BUILDS.inc(source=source)
    observe.FALLBACK_ACTIVE.set(1 if source == "fallback" else 0)
    observe.QUEUE_ITEMS.set(len(queue["items"]))
    observe.QUEUE_REVIEW.set(sum(1 for i in queue["items"] if i["review_required"]))
    observe.FEED_STALENESS.clear()
    for s in (state.get("feed") or {}).get("sensors", []):
        seconds = 0
        if s["feed_status"] != "live" and s["last_live_at"] and s["last_live_at"] <= now:
            seconds = (parse_ts(now) - parse_ts(s["last_live_at"])).total_seconds()
        observe.FEED_STALENESS.set(seconds, dma_id=s["dma_id"], sensor_id=s["sensor_id"], status=s["feed_status"])


def parse_ts(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def baseline_band(rows, days=28):
    # rolling median and MAD band of night flow and apparent loss, for the detail chart
    out = []
    for i, r in enumerate(rows):
        past = [x for x in rows[max(0, i - days):i] if "billing_batch" not in x["flags"]]
        point = {"ts": r["ts"], "night_flow_kl_h": r["night_flow_kl_h"],
                 "metered_consumption_kl": r["metered_consumption_kl"], "inflow_kl": r["inflow_kl"],
                 "apparent_loss_kl": None, "flags": r["flags"], "is_generated": r["is_generated"]}
        if r["inflow_kl"] is not None and r["metered_consumption_kl"] is not None:
            point["apparent_loss_kl"] = round(r["inflow_kl"] - r["metered_consumption_kl"], 1)
        if len(past) >= 7:
            nf = [x["night_flow_kl_h"] for x in past]
            m = median(nf)
            mad = median([abs(v - m) for v in nf]) * 1.4826
            point["night_flow_band"] = [round(m - 2 * mad, 2), round(m, 2), round(m + 2 * mad, 2)]
        out.append(point)
    return out


def dma_detail(dma_id, days=60):
    queue = get_queue()
    items = [i for i in queue["items"] if i["dma_id"] == dma_id]
    with db.get_engine().connect() as conn:
        if cache["state"] is not None and cache["queue"] is queue:
            state, now = cache["state"], cache["now"]
        else:
            state = records.build_state(conn)
            now = get_sim_now(conn)
        audit = records.cases_for_dma(conn, dma_id)
    master = [m for m in state["master"] if m["dma_id"] == dma_id]
    if not master:
        return None
    daily = sorted([m for m in state["metrics"] if m["dma_id"] == dma_id and m["obs_type"] == DAILY
                    and m["ts"] <= now], key=lambda m: m["ts"])
    overlays = [m for m in state["metrics"] if m["dma_id"] == dma_id and m["obs_type"] != DAILY]
    sites = [s for s in state["critical_sites"] if s["dma_id"] == dma_id]
    return {
        "dma": master[0],
        "now": now,
        "queue_item": items[0] if items else None,
        "queue_source": queue.get("source"),
        "series": baseline_band(daily)[-days:],
        "point_checks_and_overlays": overlays,
        "reports": sorted([r for r in state["reports"] if r["dma_id_hint"] == dma_id and r["ts"] <= now],
                          key=lambda r: r["ts"])[-30:],
        "pressure_events": [e for e in state["pressure_events"] if e["dma_id"] == dma_id and e["ts_start"] <= now][-20:],
        "work_orders": [w for w in state["work_orders"] if w["dma_id"] == dma_id],
        "critical_sites": {
            "given": [s for s in sites if s.get("dma_assignment", "given") == "given"],
            "nearby_count": sum(1 for s in sites if s.get("dma_assignment", "given") != "given"),
        },
        "feed": [s for s in (state["feed"] or {}).get("sensors", []) if s["dma_id"] == dma_id],
        "cases": audit,
    }
