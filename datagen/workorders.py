"""Historical work orders: leak-linked, billing-linked meter audits, and
unrelated background work. Wording is neutral ("suspected", "needs
verification"); illegal_connection_review is a review category, never a finding.

sla_hours_remaining convention (documented): for closed WOs it is the SLA
budget left at closure (negative = breached); for open WOs it is the budget
left at the snapshot time 2025-12-01T12:00:00Z.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import GENERATOR_VERSION
from .calib import Calib
from .io import fmt, read_original
from .metrics import DAY, MetricsResult, ts
from .rng import stream

SNAPSHOT = pd.Timestamp("2025-12-01T12:00:00Z")
# Total SLA budget (hours) per priority, sampled uniformly from the range IMPLIED by the original
# work orders (age at 2025-12-01T16:00Z + sla_hours_remaining): WO-8831 high ~356 h,
# WO-9012 / WO-9155 medium ~222 h / ~82 h, WO-9100 low ~170 h. The originals do not follow one
# consistent rule, so sla_hours_remaining is a given field, not something to recompute.
SLA_RANGE_H = {"high": (300, 380), "medium": (80, 230), "low": (150, 240)}

NOTES = {
    "suspected_leak": ["Suspected loss; acoustic verification requested.",
                       "Night-flow uplift reported by control room; needs verification before excavation.",
                       "Citizen reports of low pressure; site check needed."],
    "pressure_survey": ["Pressure logging requested after low-pressure complaints.",
                        "Survey to confirm pressure profile at critical points."],
    "meter_audit": ["Metered consumption spike; check billing batch timing.",
                    "Routine bulk meter audit."],
    "illegal_connection_review": ["Review category only - unexplained consumption pattern; no finding implied."],
}
RESOLUTIONS = {
    "suspected_leak": ["leak_repaired"],
    "pressure_survey": ["pressure_within_normal_range", "referred_to_dma_review"],
    "meter_audit": ["billing_batch_confirmed", "meter_reading_corrected", "no_fault_found"],
    "illegal_connection_review": ["review_closed_no_finding"],
}


def _role(wtype: str, dma_id: str, rng) -> str:
    if wtype == "suspected_leak":
        return "crew_lead_night" if rng.random() < 0.6 else "crew_lead_day"
    if wtype == "pressure_survey":
        return "zone_engineer_mirpur" if dma_id.startswith("DMA-MDP") else "crew_lead_day"
    return "meter_audit_team"


def build_work_orders(seed: int, mr: MetricsResult, calib: Calib):
    rng = stream(seed, "work_orders")
    roles = set(read_original("crews")["assignee_role"])
    recs = []

    def close_time(wtype):
        p = calib.close[wtype]
        return pd.Timedelta(hours=float(np.clip(rng.lognormal(np.log(p["median_h"]), p["sigma_log_h"]), 2, 24 * 45)))

    # leak-linked: ~85% of leaks get a WO, opened after onset, closed just after repair
    for lk in mr.leaks:
        if rng.random() > 0.85:
            continue
        span = (lk["repair"] - lk["onset"]) / DAY
        lag = pd.Timedelta(days=float(np.clip(rng.lognormal(np.log(2.0), 0.6), 0.2, span * 0.7)))
        opened = lk["onset"] + lag
        closed = lk["repair"] + pd.Timedelta(hours=float(rng.uniform(0.5, 4)))
        prio = "high" if lk["peak_frac"] > 0.10 else "medium"
        recs.append(dict(dma_id=lk["dma_id"], opened=opened, type="suspected_leak", status="closed", prio=prio,
                         closed=closed, res="leak_repaired", link=lk["event_id"],
                         note=NOTES["suspected_leak"][int(rng.integers(3))]))
    # billing-linked meter audits (~30% of billing batches)
    for e in mr.events:
        if e["type"] == "billing_batch_artifact" and rng.random() < 0.3:
            opened = e["start"] + pd.Timedelta(days=float(rng.uniform(1, 3)))
            recs.append(dict(dma_id=e["dma_id"], opened=opened, type="meter_audit", status="closed", prio="low",
                             closed=opened + close_time("meter_audit"),
                             res=RESOLUTIONS["meter_audit"][int(rng.choice(3, p=[0.6, 0.25, 0.15]))],
                             link=e["event_id"], note=NOTES["meter_audit"][0]))
    # unrelated background work orders
    for d in sorted(mr.series):
        s = mr.series[d]
        n = int(rng.poisson(len(s.dates) / 30))
        for _ in range(n):
            wtype = ["pressure_survey", "meter_audit", "suspected_leak", "illegal_connection_review"][
                int(rng.choice(4, p=[0.35, 0.35, 0.22, 0.08]))]
            opened = s.dates[int(rng.integers(0, len(s.dates)))] + pd.Timedelta(hours=float(rng.uniform(2, 14)))
            closed = opened + close_time(wtype)
            res = RESOLUTIONS[wtype][int(rng.integers(len(RESOLUTIONS[wtype])))]
            if wtype == "suspected_leak":
                res = "no_leak_found"  # false positive, documented
            status = "closed"
            if closed > s.dates[-1] + DAY and wtype in ("pressure_survey", "meter_audit"):
                status = ["open", "assigned", "in_progress", "escalated"][int(rng.integers(4))]
                closed = None
            elif closed > s.dates[-1] + DAY:
                closed = s.dates[-1] + pd.Timedelta(hours=float(rng.uniform(1, 20)))
            recs.append(dict(dma_id=d, opened=opened, type=wtype, status=status,
                             prio=["low", "medium", "high"][int(rng.choice(3, p=[0.45, 0.4, 0.15]))],
                             closed=closed, res=res if closed is not None else "", link="",
                             note=NOTES[wtype][int(rng.integers(len(NOTES[wtype])))]))

    recs.sort(key=lambda r: (r["opened"], r["dma_id"], r["type"]))
    rows, labels = [], []
    for j, r in enumerate(recs, 1):
        wid = f"WO-G-{j:05d}"
        role = _role(r["type"], r["dma_id"], rng)
        if rng.random() < 0.15:
            role = "null"  # starter-data quirk: literal string null
        assert role == "null" or role in roles, role
        ref = r["closed"] if r["closed"] is not None else SNAPSHOT
        lo, hi = SLA_RANGE_H[r["prio"]]
        sla = float(rng.uniform(lo, hi)) - (ref - r["opened"]) / pd.Timedelta(hours=1)
        rows.append({"wo_id": wid, "dma_id": r["dma_id"], "opened_at": ts(r["opened"].floor("min")),
                     "type": r["type"], "status": r["status"], "priority_hint": r["prio"],
                     "sla_hours_remaining": fmt(sla, 0), "assignee_role": role,
                     "closed_at": ts(r["closed"].floor("min")) if r["closed"] is not None else "",
                     "resolution_code": r["res"], "notes": r["note"],
                     "source": "generated", "generator_version": GENERATOR_VERSION, "seed": str(seed)})
        labels.append({"wo_id": wid, "linked_event_id": r["link"],
                       "is_false_positive": str(r["type"] == "suspected_leak" and r["link"] == "").lower()})
    return pd.DataFrame(rows), pd.DataFrame(labels)
