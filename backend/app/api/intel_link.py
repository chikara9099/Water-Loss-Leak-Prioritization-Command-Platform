# Link from the backend to the intel service.
# POST /score on the intel service with the state from the database; when intel is down,
# too slow or answers with an error, the fallback ranker is used instead.
import os
import threading
import time

import httpx

from app.api import observe
from app.common.fallback import fallback_queue
from app.intel import pipeline
from app.intel.ranker import build_queue

INTEL_URL = os.getenv("INTEL_URL", "http://localhost:8001")
TIMEOUT_SECONDS = float(os.getenv("INTEL_TIMEOUT", "3"))

status = {"last_ok": None, "last_error": None, "last_ms": None, "fallbacks": 0}

# When intel fails, it is taken as down for DOWN_SECONDS and not called at all. Docker needs about
# 7 s to fail the name lookup of a stopped container (the httpx timeout does not cover it), so
# without this every request would wait that long.
DOWN_SECONDS = 10
HEALTH_CACHE_SECONDS = 3
link = {"down_until": 0.0, "health": None, "health_at": 0.0}
health_lock = threading.Lock()

# Operator switch for the resilience demo (Feeds and roles > Ranking model). While it is on the
# backend does not call intel at all and serves the fallback ranker, as if intel were stopped.
SWITCHED_OFF_REASON = "intel switched off by the operator"
switch = {"off": False}


def set_intel_off(off):
    switch["off"] = bool(off)
    link["health"] = None
    link["health_at"] = 0.0
    return {"ranker": "disabled" if switch["off"] else "up"}


def reset():
    link["down_until"] = 0.0
    link["health"] = None
    link["health_at"] = 0.0


def is_down():
    return time.time() < link["down_until"]


def mark_down(reason):
    link["down_until"] = time.time() + DOWN_SECONDS
    link["health"] = None
    status["last_error"] = reason


def score(state, now):
    start = time.time()
    if switch["off"]:
        status["fallbacks"] += 1
        return fallback_queue(state, now, SWITCHED_OFF_REASON)
    if is_down():
        status["fallbacks"] += 1
        left = link["down_until"] - time.time()
        return fallback_queue(state, now, "intel down, next try in %.0fs" % left)
    try:
        r = httpx.post(INTEL_URL + "/score", json={"state": state, "now": now}, timeout=TIMEOUT_SECONDS)
        r.raise_for_status()
        queue = r.json()
        queue["source"] = "intel"
        status["last_ok"] = time.time()
        status["last_ms"] = round((time.time() - start) * 1000, 1)
        observe.INTEL_CALL.observe(time.time() - start, result="ok")
        return queue
    except (httpx.HTTPError, ValueError) as e:
        reason = type(e).__name__
        mark_down(reason)
        status["fallbacks"] += 1
        observe.INTEL_CALL.observe(time.time() - start, result="error")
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
    note_roles(r.json())
    link["health_at"] = 0.0
    return r.json()


def note_roles(roles_now):
    for role, state in roles_now.items():
        observe.ROLE_UP.set(1 if state == "up" else 0, role=role)


def set_intent_model(load):
    action = "load" if load else "unload"
    r = httpx.post(INTEL_URL + "/models/intent/" + action, timeout=TIMEOUT_SECONDS)
    r.raise_for_status()
    return r.json()


def health():
    # {"intel": up / down / error, "versions", "roles"}, kept for a few seconds
    if link["health"] is not None and time.time() - link["health_at"] < HEALTH_CACHE_SECONDS:
        return link["health"]
    # one probe at a time: with intel stopped a probe waits ~6 s for the failed name lookup, and
    # without this every /system request in that window waited too (load test). The others get
    # the last known health; with none yet, they wait for the probe.
    if link["health"] is not None:
        if not health_lock.acquire(blocking=False):
            return link["health"]
    else:
        health_lock.acquire()
    try:
        if link["health"] is not None and time.time() - link["health_at"] < HEALTH_CACHE_SECONDS:
            return link["health"]
        return probe_health()
    finally:
        health_lock.release()


def probe_health():
    out = {"intel": "down", "versions": None, "roles": None}
    if switch["off"]:
        out["intel"] = "switched_off"
    elif not is_down():
        try:
            r = httpx.get(INTEL_URL + "/health", timeout=0.5)
            if r.status_code == 200:
                out["intel"] = "up"
                out["versions"] = r.json().get("versions")
                rr = httpx.get(INTEL_URL + "/roles", timeout=0.5)
                rr.raise_for_status()
                out["roles"] = rr.json()
                note_roles(out["roles"])
            else:
                out["intel"] = "error"
        except httpx.HTTPError as e:
            mark_down(type(e).__name__)
            out["intel"] = "down"
    link["health"] = out
    link["health_at"] = time.time()
    return out


def roles():
    return health()["roles"]
