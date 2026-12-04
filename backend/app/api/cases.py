# Cases: what the control room decides about a DMA, with an append-only audit trail.
#   new -> acknowledged -> assigned -> in_progress -> closed   (escalate from any open state)
# The system only suggests. A person assigns, and a review tick is needed first
# when the queue said review_required.
import csv
import io

from sqlalchemy import select, func

from app.api import db
from app.api import observe
from app.api.ingest import get_sim_now, log_event

STATUSES = ["new", "acknowledged", "assigned", "in_progress", "escalated", "closed"]
OPEN_STATUSES = ["new", "acknowledged", "assigned", "in_progress", "escalated"]

# action -> (states it is allowed from, new state). None = status stays.
# acknowledge from assigned = the crew lead accepts the job (the UI flow: assign -> acknowledge -> start)
TRANSITIONS = {
    "acknowledge": (["new", "assigned"], "acknowledged"),
    "assign": (["new", "acknowledged", "escalated"], "assigned"),
    "unassign": (["assigned", "acknowledged"], "acknowledged"),
    "start": (["assigned", "acknowledged"], "in_progress"),
    "escalate": (["new", "acknowledged", "assigned", "in_progress"], "escalated"),
    "close": (OPEN_STATUSES, "closed"),
    "note": (OPEN_STATUSES, None),
}
RESOLUTION_CODES = ["leak_repaired", "no_leak_found", "billing_corrected", "duplicate", "false_alarm",
                    "monitoring_only", "other"]

WO_STATUS_TO_CASE = {"open": "new", "assigned": "assigned", "in_progress": "in_progress",
                     "escalated": "escalated", "closed": "closed"}


class CaseError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def next_case_id(conn):
    n = conn.execute(select(func.count()).select_from(db.cases)).scalar() or 0
    return "CASE-%04d" % (n + 1)


def add_audit(conn, case_id, actor, action, from_status, to_status, note=None, details=None):
    conn.execute(db.case_audit.insert().values(
        case_id=case_id, ts=get_sim_now(conn), actor=actor, action=action, from_status=from_status,
        to_status=to_status, note=note, details=details or {}))
    log_event("case_transition", action=action, case_id=case_id, actor=actor, from_status=from_status,
              to_status=to_status)
    observe.CASE_TRANSITIONS.inc(action=action, to=to_status)


def case_row(conn, case_id):
    row = conn.execute(select(db.cases).where(db.cases.c.case_id == case_id)).first()
    return dict(row._mapping) if row else None


def open_case_for_dma(conn, dma_id):
    row = conn.execute(select(db.cases).where(db.cases.c.dma_id == dma_id,
                                              db.cases.c.status.in_(OPEN_STATUSES))
                       .order_by(db.cases.c.case_id)).first()
    return dict(row._mapping) if row else None


def open_case(dma_id, actor, queue_item=None, wo_id=None, note=None, source="queue"):
    with db.get_engine().begin() as conn:
        dmas = set(r[0] for r in conn.execute(select(db.dma_master.c.dma_id)))
        if dma_id not in dmas:
            raise CaseError(404, "unknown dma_id " + dma_id)
        existing = open_case_for_dma(conn, dma_id)
        if existing:
            raise CaseError(409, "DMA already has open case %s" % existing["case_id"])
        case_id = next_case_id(conn)
        now = get_sim_now(conn)
        item = queue_item or {}
        values = {
            "case_id": case_id, "dma_id": dma_id, "wo_id": wo_id, "status": "new", "owner_role": None,
            "crew_id": None, "priority_level": item.get("priority_level"), "rank_score": item.get("rank_score"),
            "review_required": bool(item.get("review_required", True)), "reviewed": False,
            "next_step": item.get("next_step"), "resolution_code": None, "opened_at": now, "updated_at": now,
            "source": source,
        }
        conn.execute(db.cases.insert().values(**values))
        add_audit(conn, case_id, actor, "open", None, "new", note,
                  {"rank": item.get("rank"), "rank_score": item.get("rank_score"),
                   "confidence_band": item.get("confidence_band"), "review_required": values["review_required"],
                   "next_step": item.get("next_step"), "rules_fired": item.get("rules_fired"), "wo_id": wo_id})
        return case_row(conn, case_id)


def review(case_id, actor, note=None):
    with db.get_engine().begin() as conn:
        case = case_row(conn, case_id)
        if case is None:
            raise CaseError(404, "unknown case")
        if case["status"] == "closed":
            raise CaseError(409, "case is closed")
        conn.execute(db.cases.update().where(db.cases.c.case_id == case_id).values(
            reviewed=True, updated_at=get_sim_now(conn)))
        add_audit(conn, case_id, actor, "review", case["status"], case["status"], note)
        return case_row(conn, case_id)


def crew_on_shift(conn, crew_id, now):
    t = db.crews
    row = conn.execute(select(t).where(t.c.crew_id == crew_id, t.c.shift_start <= now, t.c.shift_end > now)).first()
    return dict(row._mapping) if row else None


def transition(case_id, action, actor, note=None, owner_role=None, crew_id=None, resolution_code=None):
    if action not in TRANSITIONS:
        raise CaseError(400, "unknown action " + action)
    allowed, new_status = TRANSITIONS[action]
    with db.get_engine().begin() as conn:
        case = case_row(conn, case_id)
        if case is None:
            raise CaseError(404, "unknown case")
        if case["status"] not in allowed:
            raise CaseError(409, "cannot %s a case that is %s" % (action, case["status"]))
        now = get_sim_now(conn)
        if new_status is None:
            if not note:
                raise CaseError(400, "a note needs text")
            new_status = case["status"]
        changes = {"status": new_status, "updated_at": now}
        details = {}

        if action == "assign":
            if case["review_required"] and not case["reviewed"]:
                raise CaseError(409, "review required: tick the review before assigning")
            if not owner_role:
                raise CaseError(400, "owner_role is needed to assign")
            if crew_id:
                crew = crew_on_shift(conn, crew_id, now)
                if crew is None:
                    raise CaseError(409, "crew %s is not on shift at %s" % (crew_id, now))
                if crew["status"] != "available":
                    raise CaseError(409, "crew %s is %s" % (crew_id, crew["status"]))
            changes["owner_role"] = owner_role
            changes["crew_id"] = crew_id
            details = {"owner_role": owner_role, "crew_id": crew_id}
        if action == "unassign":
            changes["crew_id"] = None
            changes["owner_role"] = None
        if action == "start" and not case["owner_role"]:
            raise CaseError(409, "assign an owner before starting work")
        if action == "close":
            if resolution_code not in RESOLUTION_CODES:
                raise CaseError(400, "resolution_code must be one of: " + ", ".join(RESOLUTION_CODES))
            changes["resolution_code"] = resolution_code
            details = {"resolution_code": resolution_code}

        conn.execute(db.cases.update().where(db.cases.c.case_id == case_id).values(**changes))
        add_audit(conn, case_id, actor, action, case["status"], new_status, note, details)

        # closing a case closes its work order too (merge by wo_id, owner kept, audited)
        if action == "close" and case["wo_id"]:
            close_work_order(conn, case["wo_id"], now, resolution_code, actor, note)
        return case_row(conn, case_id)


def close_work_order(conn, wo_id, now, resolution_code, actor, note):
    wo = conn.execute(select(db.work_orders).where(db.work_orders.c.wo_id == wo_id)).first()
    if wo is None or wo.status == "closed":
        return
    conn.execute(db.work_orders.update().where(db.work_orders.c.wo_id == wo_id).values(
        status="closed", closed_at=now, resolution_code=resolution_code, notes=note))
    conn.execute(db.work_order_audit.insert().values(
        wo_id=wo_id, ts=now, actor=actor, event="status_change", from_status=wo.status, to_status="closed",
        details={"closed_at": now, "resolution_code": resolution_code, "via": "case"}))


def cases_from_work_orders(actor="seed"):
    # every open work order becomes a case, so the control room sees the existing workload
    opened = 0
    with db.get_engine().connect() as conn:
        orders = [dict(r._mapping) for r in conn.execute(
            select(db.work_orders).where(db.work_orders.c.status != "closed").order_by(db.work_orders.c.opened_at))]
    for wo in orders:
        with db.get_engine().connect() as conn:
            linked = conn.execute(select(db.cases.c.case_id).where(db.cases.c.wo_id == wo["wo_id"])).first()
            busy = open_case_for_dma(conn, wo["dma_id"])
        if linked or busy:
            continue
        case = open_case(wo["dma_id"], actor, wo_id=wo["wo_id"], source="work_order",
                         note="from %s (%s, %s)" % (wo["wo_id"], wo["type"], wo["status"]))
        status = WO_STATUS_TO_CASE.get(wo["status"], "new")
        if wo.get("assignee_role"):
            with db.get_engine().begin() as conn:
                conn.execute(db.cases.update().where(db.cases.c.case_id == case["case_id"]).values(
                    owner_role=wo["assignee_role"]))
        if status != "new":
            with db.get_engine().begin() as conn:
                conn.execute(db.cases.update().where(db.cases.c.case_id == case["case_id"]).values(
                    status=status, owner_role=wo.get("assignee_role")))
                add_audit(conn, case["case_id"], actor, "imported_status", "new", status,
                          "status taken from " + wo["wo_id"], {"owner_role": wo.get("assignee_role")})
        opened += 1
    return opened


def sync_work_order_update(wo_id, actor):
    # scenario E and WO uploads: a closed work order closes its open case the same way a person would
    with db.get_engine().connect() as conn:
        wo = conn.execute(select(db.work_orders).where(db.work_orders.c.wo_id == wo_id)).first()
        case = conn.execute(select(db.cases).where(db.cases.c.wo_id == wo_id,
                                                   db.cases.c.status.in_(OPEN_STATUSES))).first()
    if wo is None or case is None or wo.status != "closed":
        return None
    code = wo.resolution_code if wo.resolution_code in RESOLUTION_CODES else "other"
    return transition(case.case_id, "close", actor, note=wo.notes, resolution_code=code)


def list_cases(status=None, dma_id=None):
    q = select(db.cases).order_by(db.cases.c.case_id)
    if status:
        q = q.where(db.cases.c.status == status)
    if dma_id:
        q = q.where(db.cases.c.dma_id == dma_id)
    with db.get_engine().connect() as conn:
        return [dict(r._mapping) for r in conn.execute(q)]


def audit_rows(conn, case_id=None):
    q = select(db.case_audit).order_by(db.case_audit.c.id)
    if case_id:
        q = q.where(db.case_audit.c.case_id == case_id)
    return [dict(r._mapping) for r in conn.execute(q)]


def get_case(case_id):
    with db.get_engine().connect() as conn:
        case = case_row(conn, case_id)
        if case is None:
            return None
        case["audit"] = audit_rows(conn, case_id)
        return case


def audit_csv(case_id=None):
    with db.get_engine().connect() as conn:
        rows = audit_rows(conn, case_id)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["id", "case_id", "ts", "actor", "action", "from_status", "to_status", "note"])
    for r in rows:
        w.writerow([r["id"], r["case_id"], r["ts"], r["actor"], r["action"], r["from_status"], r["to_status"],
                    r["note"] or ""])
    return out.getvalue()
