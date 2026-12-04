# Intel service: runs the roles, fusion and ranker, and returns the ranked queue.
#   GET  /queue?scenarios=b,c   queue from the Data_Pack files (for the UI and demos)
#   POST /score                 queue from a state sent by the backend API (from the database)
#   POST /roles/{role}/disable  switch a role off (role-down demo), /enable to switch back
#   POST /models/intent/unload  run the reports role on its keyword rules (model-down demo), /load to switch back
#   POST /models/explainer/unload  drop the advisory model check (fusion runs as before), /load to switch back
#   GET  /health, /metrics
import json
import logging
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse

from app.common.clock import DEFAULT_SIM_NOW
from app.intel import pipeline
from app.intel import loader
from app.intel import intent_model
from app.intel import explainer_model
from app.intel.ranker import build_queue, RANKER_VERSION
from app.intel.fusion import POLICY_VERSION
from app.intel.temporal import ROLE_VERSION as TEMPORAL_VERSION
from app.intel.hydraulic import ROLE_VERSION as HYDRAULIC_VERSION
from app.intel.reports_nlp import ROLE_VERSION as REPORTS_VERSION
from app.intel.explain import EXPLAIN_VERSION

app = FastAPI(title="NRW Intel Service")

logger = logging.getLogger("intel")
logging.basicConfig(level=logging.INFO, format="%(message)s")

ROLES = ["temporal", "hydraulic", "reports"]
SCENARIOS = ["a", "b", "c", "d", "e", "h"]
STATE_KEYS = ["metrics", "reports", "pressure_events", "work_orders", "master",
              "gazetteer", "critical_sites", "crews"]

VERSIONS = {
    "temporal": TEMPORAL_VERSION,
    "hydraulic": HYDRAULIC_VERSION,
    "reports": REPORTS_VERSION,
    "fusion": POLICY_VERSION,
    "ranker": RANKER_VERSION,
    "explain": EXPLAIN_VERSION,
}

disabled_roles = set()
queue_cache = {}
intent_model.load()
explainer_model.load()

# simple counters, printed in Prometheus text format at /metrics
counters = {
    "requests": 0,
    "errors": 0,
    "seconds_sum": 0.0,
    "rules": {},
    "review_required": 0,
    "queue_items": 0,
}


def log_event(event, **fields):
    # one JSON line per event. Report text is never logged.
    fields["event"] = event
    logger.info(json.dumps(fields, ensure_ascii=False))


def auto_now(state):
    # move the clock forward to the newest real timestamp in the data, never back
    now = DEFAULT_SIM_NOW
    for r in state["metrics"]:
        if not r["is_generated"] and r["ts"] > now:
            now = r["ts"]
    for wo in state["work_orders"]:
        if wo.get("source", "data_pack") not in loader.REAL_SOURCES:
            continue
        if wo.get("closed_at") and wo["closed_at"] > now:
            now = wo["closed_at"]
    return now


def parse_scenarios(text):
    if not text:
        return []
    names = [x.strip().lower() for x in text.split(",") if x.strip()]
    for n in names:
        if n not in SCENARIOS:
            raise HTTPException(status_code=400, detail="unknown scenario '%s', use a-e or h" % n)
    return names


def score_state(state, now, source):
    start = time.time()
    counters["requests"] += 1
    try:
        out = pipeline.run(state, now, disabled=tuple(sorted(disabled_roles)))
        queue = build_queue(out, state)
    except Exception as e:
        counters["errors"] += 1
        log_event("score_error", source=source, error=str(e))
        raise HTTPException(status_code=500, detail="scoring failed: %s" % e)

    seconds = time.time() - start
    counters["seconds_sum"] += seconds
    counters["review_required"] = sum(1 for i in queue["items"] if i["review_required"])
    counters["queue_items"] = len(queue["items"])
    for i in queue["items"]:
        for rule in i["rules_fired"]:
            counters["rules"][rule] = counters["rules"].get(rule, 0) + 1
        if i["rules_fired"] or i["rank"] <= 3:
            log_event("fusion_decision", dma_id=i["dma_id"], rank=i["rank"], rank_score=i["rank_score"],
                      confidence=i["confidence"], band=i["confidence_band"], review_required=i["review_required"],
                      rules=i["rules_fired"], next_step=i["next_step"], policy_version=POLICY_VERSION)
    log_event("score_done", source=source, now=now, items=len(queue["items"]),
              disabled_roles=sorted(disabled_roles), ms=round(seconds * 1000, 1))

    queue["versions"] = VERSIONS
    queue["disabled_roles"] = sorted(disabled_roles)
    queue["intent_model"] = intent_model.status()
    queue["explainer_model"] = explainer_model.status()
    return queue


@app.get("/health")
def health():
    return {"status": "ok", "service": "intel", "versions": VERSIONS,
            "disabled_roles": sorted(disabled_roles), "intent_model": intent_model.status(),
            "explainer_model": explainer_model.status()}


@app.get("/queue")
def get_queue(scenarios: str = "", now: str = ""):
    names = parse_scenarios(scenarios)
    key = (tuple(names), now, tuple(sorted(disabled_roles)))
    if key in queue_cache:
        return queue_cache[key]
    state = pipeline.build_state(names)
    use_now = now or auto_now(state)
    queue = score_state(state, use_now, "data_pack:" + (",".join(names) or "baseline"))
    queue["scenarios"] = names
    queue_cache[key] = queue
    return queue


@app.post("/score")
def post_score(body: dict):
    state = body.get("state")
    if not isinstance(state, dict):
        raise HTTPException(status_code=400, detail="body needs a 'state' object")
    missing = [k for k in STATE_KEYS if k not in state]
    if missing:
        raise HTTPException(status_code=400, detail="state is missing: " + ", ".join(missing))
    state = dict(state)
    # master can come as a list of rows; the roles want it keyed by dma_id
    if isinstance(state["master"], list):
        state["master"] = {m["dma_id"]: m for m in state["master"]}
    state.setdefault("feed", None)
    now = body.get("now") or auto_now(state)
    return score_state(state, now, "api")


@app.get("/roles")
def get_roles():
    return {r: ("disabled" if r in disabled_roles else "up") for r in ROLES}


@app.post("/roles/{role}/disable")
def disable_role(role: str):
    if role not in ROLES:
        raise HTTPException(status_code=404, detail="unknown role")
    disabled_roles.add(role)
    queue_cache.clear()
    log_event("role_disabled", role=role)
    return get_roles()


@app.post("/roles/{role}/enable")
def enable_role(role: str):
    if role not in ROLES:
        raise HTTPException(status_code=404, detail="unknown role")
    disabled_roles.discard(role)
    queue_cache.clear()
    log_event("role_enabled", role=role)
    return get_roles()


@app.post("/models/intent/unload")
def unload_intent_model():
    intent_model.unload()
    queue_cache.clear()
    log_event("intent_model_unloaded")
    return intent_model.status()


@app.post("/models/intent/load")
def load_intent_model():
    intent_model.load()
    queue_cache.clear()
    log_event("intent_model_loaded", loaded=intent_model.status()["loaded"])
    return intent_model.status()


@app.post("/models/explainer/unload")
def unload_explainer_model():
    explainer_model.unload()
    queue_cache.clear()
    log_event("explainer_model_unloaded")
    return explainer_model.status()


@app.post("/models/explainer/load")
def load_explainer_model():
    explainer_model.load(force=True)
    queue_cache.clear()
    log_event("explainer_model_loaded", loaded=explainer_model.status()["available"])
    return explainer_model.status()


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    lines = []
    lines.append("# TYPE intel_score_requests_total counter")
    lines.append("intel_score_requests_total %d" % counters["requests"])
    lines.append("# TYPE intel_score_errors_total counter")
    lines.append("intel_score_errors_total %d" % counters["errors"])
    lines.append("# TYPE intel_score_seconds_sum counter")
    lines.append("intel_score_seconds_sum %.4f" % counters["seconds_sum"])
    lines.append("# TYPE intel_fusion_rules_fired_total counter")
    for rule in sorted(counters["rules"]):
        lines.append('intel_fusion_rules_fired_total{rule="%s"} %d' % (rule, counters["rules"][rule]))
    lines.append("# TYPE intel_role_up gauge")
    for r in ROLES:
        lines.append('intel_role_up{role="%s"} %d' % (r, 0 if r in disabled_roles else 1))
    lines.append("# TYPE intel_intent_model_loaded gauge")
    lines.append("intel_intent_model_loaded %d" % (1 if intent_model.get_model() else 0))
    lines.append("# TYPE intel_explainer_model_loaded gauge")
    lines.append("intel_explainer_model_loaded %d" % (1 if explainer_model.status()["available"] else 0))
    lines.append("# TYPE intel_queue_review_required gauge")
    lines.append("intel_queue_review_required %d" % counters["review_required"])
    lines.append("# TYPE intel_queue_items gauge")
    lines.append("intel_queue_items %d" % counters["queue_items"])
    return "\n".join(lines) + "\n"
