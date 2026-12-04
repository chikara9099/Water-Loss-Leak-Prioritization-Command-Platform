# Link from the backend to the intel service.
# POST /score on the intel service with the state from the database; when intel is down,
# too slow or answers with an error, the fallback ranker is used instead.
import os
import time

import httpx

from app.common.fallback import fallback_queue
from app.intel import pipeline
from app.intel.ranker import build_queue

INTEL_URL = os.getenv("INTEL_URL", "http://localhost:8001")
TIMEOUT_SECONDS = float(os.getenv("INTEL_TIMEOUT", "3"))

status = {"last_ok": None, "last_error": None, "last_ms": None, "fallbacks": 0}


def score(state, now):
    start = time.time()
    try:
        r = httpx.post(INTEL_URL + "/score", json={"state": state, "now": now}, timeout=TIMEOUT_SECONDS)
        r.raise_for_status()
        queue = r.json()
        queue["source"] = "intel"
        status["last_ok"] = time.time()
        status["last_ms"] = round((time.time() - start) * 1000, 1)
        return queue
    except (httpx.HTTPError, ValueError) as e:
        reason = type(e).__name__
        status["last_error"] = reason
        status["fallbacks"] += 1
        return fallback_queue(state, now, reason)


def local_score(state, now, disabled=()):
    # in-process scoring, used by the contract adapter and tests (no HTTP)
    state = dict(state)
    if isinstance(state["master"], list):
        state["master"] = {m["dma_id"]: m for m in state["master"]}
    state.setdefault("feed", None)
    out = pipeline.run(state, now, disabled)
    return build_queue(out, state), out


def set_role(role, enabled):
    action = "enable" if enabled else "disable"
    r = httpx.post(INTEL_URL + "/roles/" + role + "/" + action, timeout=TIMEOUT_SECONDS)
    r.raise_for_status()
    return r.json()


def set_intent_model(load):
    action = "load" if load else "unload"
    r = httpx.post(INTEL_URL + "/models/intent/" + action, timeout=TIMEOUT_SECONDS)
    r.raise_for_status()
    return r.json()


def roles():
    try:
        r = httpx.get(INTEL_URL + "/roles", timeout=1.0)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError:
        return None
