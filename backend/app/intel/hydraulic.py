# R2: Hydraulic / stress role.
# Pressure events + open work orders, and how fresh the pressure feed is.
# Stale feed: the pressure part is frozen at the last live time.
# Offline feed: the role says it cannot judge this DMA.
from datetime import datetime, timezone

from app.common.clock import DEFAULT_SIM_NOW

ROLE_VERSION = "hydraulic-1.5"

# a stale / offline status written on a pressure event describes the feed for this long
EVENT_FEED_STATUS_HOURS = 24.0

# weights re-tuned in the teammate's experiment (docs/EXPERIMENT_HYDRAULIC.md section 8):
# pressure counts far more than work orders, events fade faster, audits barely count
SEVERITY = {"low": 0.3, "medium": 0.6, "high": 1.0}
WO_TYPE = {"suspected_leak": 1.0, "pressure_survey": 0.49, "meter_audit": 0.04, "illegal_connection_review": 0.03}
WO_FULL_AGE_DAYS = 3.3
ENDED_HALF_LIFE_HOURS = 12.0
# an event with no end time counts fully for 48h, then fades like an ended one
OPEN_FULL_HOURS = 48.0
PRESSURE_WEIGHT = 0.89
WO_WEIGHT = 0.11
FRESHNESS = {"live": 1.0, "stale": 0.4, "offline": 0.0}

# sla_hours_remaining is the budget left at the snapshot 2025-12-01T12:00:00Z
# (docs/schema_extensions.md). It is stored as given and counted down from there.
SLA_REFERENCE_TS = "2025-12-01T12:00:00Z"


def parse_ts(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def clip(x, low=0.0, high=1.0):
    return max(low, min(high, x))


def feed_for_dma(dma_id, feed, pressure_events, now):
    # scenario C sensor status wins, else the status written on the pressure events, else live.
    # A feed snapshot from after `now` is not known yet, so it is skipped (replays and validation
    # score past days with the whole dataset loaded).
    if feed:
        for s in feed["sensors"]:
            if s["dma_id"] != dma_id:
                continue
            if s["last_live_at"] and parse_ts(s["last_live_at"]) > now:
                continue
            return {"status": s["feed_status"], "last_live_at": s["last_live_at"], "sensor_id": s["sensor_id"]}
    # Without a feed file, the LATEST known event says how the feed is now (the first one is
    # months old). A non-live status only counts while it is recent: an old stale flag does not
    # describe the feed today. No last_live_at is known from an event, so nothing is frozen.
    latest = None
    for e in pressure_events:
        if e["dma_id"] == dma_id and e.get("feed_status") and parse_ts(e["ts_start"]) <= now:
            if latest is None or e["ts_start"] > latest["ts_start"]:
                latest = e
    if latest and latest["feed_status"] != "live":
        if (now - parse_ts(latest["ts_start"])).total_seconds() <= EVENT_FEED_STATUS_HOURS * 3600:
            return {"status": latest["feed_status"], "last_live_at": None, "sensor_id": latest.get("sensor_id")}
    sensor = latest.get("sensor_id") if latest else None
    return {"status": "live", "last_live_at": None, "sensor_id": sensor}


def repair_time(orders, as_of):
    # latest repair of a suspected leak in this DMA, if any
    latest = None
    for wo in orders:
        if wo["type"] == "suspected_leak" and wo["status"] == "closed" and wo.get("closed_at"):
            closed = parse_ts(wo["closed_at"])
            if closed <= as_of and (latest is None or closed > latest[0]):
                latest = (closed, wo["wo_id"])
    return latest


def pressure_part(events, as_of, repair):
    best = 0.0
    best_event = None
    lines = []
    for e in events:
        start = parse_ts(e["ts_start"])
        if start > as_of:
            continue
        sev = SEVERITY.get(e["severity"], 0.3)
        # an event still open when the leak was repaired is taken as solved by that repair
        if e["ts_end"] is None and repair is not None and start < repair[0]:
            lines.append("%s treated as solved at %s (%s repaired)"
                         % (e["event_id"], repair[0].strftime("%Y-%m-%dT%H:%M:%SZ"), repair[1]))
            continue
        if e["ts_end"] is None and (as_of - start).total_seconds() / 3600 > OPEN_FULL_HOURS:
            hours_open = (as_of - start).total_seconds() / 3600
            value = sev * 0.5 ** ((hours_open - OPEN_FULL_HOURS) / ENDED_HALF_LIFE_HOURS)
            lines.append("%s %s pressure event with no end reported, started %.0fh ago (%s kPa)"
                         % (e["event_id"], e["severity"], hours_open, fmt_kpa(e)))
        elif e["ts_end"] is None or parse_ts(e["ts_end"]) > as_of:
            value = sev
            hours_open = (as_of - start).total_seconds() / 3600
            lines.append("%s %s pressure event open %.1fh at %s kPa" % (e["event_id"], e["severity"], hours_open, fmt_kpa(e)))
        else:
            age = (as_of - parse_ts(e["ts_end"])).total_seconds() / 3600
            value = sev * 0.5 ** (age / ENDED_HALF_LIFE_HOURS)
            lines.append("%s %s pressure event ended %.0fh ago (%s kPa)" % (e["event_id"], e["severity"], age, fmt_kpa(e)))
        if value > best:
            best = value
            best_event = e["event_id"]
    return best, best_event, lines


def fmt_kpa(e):
    if e.get("pressure_kpa") is None:
        return "?"
    return "%.0f" % e["pressure_kpa"]


def sla_left(wo, now):
    sla = wo.get("sla_hours_remaining")
    if sla is None:
        return None
    passed = (now - parse_ts(SLA_REFERENCE_TS)).total_seconds() / 3600
    return round(sla - max(0.0, passed), 1)


def work_order_part(orders, now):
    best = 0.0
    best_wo = None
    lines = []
    open_orders = []
    for wo in orders:
        closed_at = wo.get("closed_at")
        if wo["status"] == "closed" and (closed_at is None or parse_ts(closed_at) <= now):
            lines.append("%s closed (%s)" % (wo["wo_id"], wo.get("resolution_code") or "no code"))
            continue
        opened = parse_ts(wo["opened_at"])
        if opened > now:
            continue
        age_days = (now - opened).total_seconds() / 86400
        value = WO_TYPE.get(wo["type"], 0.3) * clip(age_days / WO_FULL_AGE_DAYS)
        open_orders.append({
            "wo_id": wo["wo_id"],
            "type": wo["type"],
            "status": wo["status"],
            "age_days": round(age_days, 1),
            "sla_hours_remaining": sla_left(wo, now),
            "assignee_role": wo.get("assignee_role"),
            "priority_hint": wo.get("priority_hint"),
        })
        owner = wo.get("assignee_role") or "unassigned"
        line = "%s %s, status %s, %.0f days old, owner %s" % (wo["wo_id"], wo["type"], wo["status"], age_days, owner)
        left = sla_left(wo, now)
        if left is not None and left <= 0:
            line += ", SLA overdue"
        elif left is not None:
            line += ", SLA %.0fh left" % left
        lines.append(line)
        if value > best:
            best = value
            best_wo = wo["wo_id"]
    return best, best_wo, lines, open_orders


def score_dma(dma_id, pressure_events, work_orders, feed, now_ts):
    now = parse_ts(now_ts)
    events = [e for e in pressure_events if e["dma_id"] == dma_id]
    orders = [w for w in work_orders if w["dma_id"] == dma_id]
    fs = feed_for_dma(dma_id, feed, pressure_events, now)
    status = fs["status"]

    evidence = []
    stale_minutes = None
    as_of = now
    if status == "stale" and fs["last_live_at"]:
        as_of = parse_ts(fs["last_live_at"])
        stale_minutes = int((now - as_of).total_seconds() // 60)
        evidence.append("pressure feed %s stale since %s (%dh%02dm): pressure part frozen"
                        % (fs["sensor_id"], fs["last_live_at"], stale_minutes // 60, stale_minutes % 60))
    elif status == "offline":
        if fs["last_live_at"]:
            stale_minutes = int((now - parse_ts(fs["last_live_at"])).total_seconds() // 60)
        evidence.append("pressure feed %s offline since %s: cannot judge pressure"
                        % (fs["sensor_id"], fs["last_live_at"] or "unknown"))

    if status == "offline":
        p_value, p_event, p_lines = 0.0, None, []
    else:
        p_value, p_event, p_lines = pressure_part(events, as_of, repair_time(orders, as_of))

    w_value, w_id, w_lines, open_orders = work_order_part(orders, now)

    evidence.extend(p_lines)
    evidence.extend(w_lines)

    score = PRESSURE_WEIGHT * p_value + WO_WEIGHT * w_value

    return {
        "role": "hydraulic",
        "version": ROLE_VERSION,
        "dma_id": dma_id,
        "score": round(score, 3),
        "available": status != "offline",
        "pressure_score": round(p_value, 3),
        "pressure_event": p_event,
        "work_order_score": round(w_value, 3),
        "work_order": w_id,
        "open_work_orders": open_orders,
        "feed_status": status,
        "freshness": FRESHNESS.get(status, 1.0),
        "sensor_id": fs["sensor_id"],
        "last_live_at": fs["last_live_at"],
        "stale_minutes": stale_minutes,
        "as_of": as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "evidence": evidence,
    }


def analyse_hydraulic(pressure_events, work_orders, feed, dma_ids, now_ts):
    by_dma = {}
    for dma_id in dma_ids:
        by_dma[dma_id] = score_dma(dma_id, pressure_events, work_orders, feed, now_ts)
    # same rule as the sensors: a feed snapshot from after now is not known yet
    global_status = "ok"
    if feed:
        now = parse_ts(now_ts)
        known = [x for x in feed["sensors"] if not x["last_live_at"] or parse_ts(x["last_live_at"]) <= now]
        if known or not feed["sensors"]:
            global_status = feed["global_ingest_status"]
    return {"by_dma": by_dma, "global_ingest_status": global_status}
