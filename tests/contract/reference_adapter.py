"""Minimal in-memory REFERENCE implementation of the platform ingest contract.

It exists to (1) prove tests/contract is consistent and passable and (2) show the backend
what each rule means. The real backend provides its own adapter with the same methods and is
selected with:  PLATFORM_ADAPTER=package.module:ClassName pytest tests/contract

Adapter interface (required):
  reset()
  ingest_metrics(path) -> {"accepted": int, "rejected": [{"row": int, "reason": str}]}
  metric_of_record(dma_id, day "YYYY-MM-DD") -> dict | None   (no ground_truth_tag key)
  point_checks(dma_id, day) -> list[dict]
  ingest_feed_status(path);  feed_state(dma_id) -> "live" | "stale" | "offline"
  ingest_crews(path);  resolve_crew(role, at_ts, need_type=None) -> crew_id | None
  ingest_work_orders(path);  apply_work_order_update(path)
  work_order(wo_id) -> dict;  work_order_audit(wo_id) -> list[dict]
Optional: active_patterns(dma_id, day) -> set[str];  recommended_action(wo_id) -> dict
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from datagen.paths import SAMPLES  # noqa: E402
FLAG_ENUM = {"ok", "estimated", "stale", "interpolated", "billing_batch"}


def _ts_ok(s: str) -> bool:
    try:
        datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
        return True
    except (ValueError, TypeError):
        return False


class ReferenceAdapter:
    def __init__(self):
        master = pd.read_csv(SAMPLES / "dma_master.csv", dtype=str)
        self.dmas = set(master["dma_id"])
        self.reset()

    def reset(self):
        self.daily: dict = {}
        self.points: dict = {}
        self.feed: dict = {}
        self.crews: list = []
        self.wos: dict = {}
        self.audit: dict = {}
        self.log: list = []

    # ---------------------------------------------------------------- metrics (C01, C02, C06)
    def _validate(self, r: dict) -> str | None:
        if r.get("dma_id") not in self.dmas:
            return "unknown or empty dma_id"
        if not _ts_ok(r.get("ts")):
            return "invalid timestamp"
        for c in ("metered_consumption_kl", "night_flow_kl_h", "inflow_kl"):
            try:
                v = float(r[c])
            except (ValueError, TypeError, KeyError):
                return f"non-numeric {c}"
            if v < 0:
                return f"negative {c}"
        flags = [t for t in str(r.get("data_quality_flags", "")).split("|") if t]
        if not flags or set(flags) - FLAG_ENUM:
            return "unknown data_quality_flags token"
        return None

    def ingest_metrics(self, path) -> dict:
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        res = {"accepted": 0, "rejected": []}
        for i, r in enumerate(df.to_dict("records"), 1):
            reason = self._validate(r)
            if reason:  # rejected BEFORE merge: never touches stored values
                res["rejected"].append({"row": i, "reason": reason})
                self.log.append(("reject", str(path), i, reason))
                continue
            rec = {"ts": r["ts"], "metered_consumption_kl": float(r["metered_consumption_kl"]),
                   "night_flow_kl_h": float(r["night_flow_kl_h"]), "inflow_kl": float(r["inflow_kl"]),
                   "data_quality_flags": r["data_quality_flags"].split("|")}
            key = (r["dma_id"], r["ts"][:10])
            if r["ts"].endswith("T00:00:00Z"):
                self.daily[key] = rec
            else:
                self.points.setdefault(key, []).append(rec)
            res["accepted"] += 1
        return res

    def metric_of_record(self, dma_id, day):
        rec = self.daily.get((dma_id, day))
        return dict(rec) if rec else None

    def point_checks(self, dma_id, day):
        return [dict(p) for p in self.points.get((dma_id, day), [])]

    # ---------------------------------------------------------------- feed status (C05)
    def ingest_feed_status(self, path):
        js = json.loads(Path(path).read_text(encoding="utf-8"))
        for s in js["sensors"]:
            self.feed[s["dma_id"]] = s["feed_status"]
        for o in js["dma_metric_overlay"]:
            last = sorted((k for k in self.daily if k[0] == o["dma_id"]), key=lambda k: k[1])
            if last:  # keep last values + original ts, add flags
                rec = self.daily[last[-1]]
                rec["data_quality_flags"] = sorted(set(rec["data_quality_flags"]) - {"ok"} | set(o["data_quality_flags"]))
                rec["flags_applied_at"] = o["ts"]

    def feed_state(self, dma_id):
        return self.feed.get(dma_id, "live")

    # ---------------------------------------------------------------- crews (C03)
    def ingest_crews(self, path):
        self.crews = pd.read_csv(path, dtype=str, keep_default_na=False).to_dict("records")

    def resolve_crew(self, role, at_ts, need_type=None):
        for c in sorted(self.crews, key=lambda c: c["crew_id"]):
            if (c["assignee_role"] == role and c["status"] == "available"
                    and c["shift_start"] <= at_ts < c["shift_end"]
                    and (need_type is None or c["crew_type"] == need_type)):
                return c["crew_id"]
        return None

    # ---------------------------------------------------------------- work orders (C04)
    def ingest_work_orders(self, path):
        for r in pd.read_csv(path, dtype=str, keep_default_na=False).to_dict("records"):
            r["assignee_role"] = None if r.get("assignee_role") in ("", "null") else r["assignee_role"]
            r["sla_hours_remaining"] = float(r["sla_hours_remaining"])  # stored as given
            self.wos[r["wo_id"]] = r
            self.audit[r["wo_id"]] = [{"event": "ingested", "status": r["status"]}]

    def apply_work_order_update(self, path):
        u = json.loads(Path(path).read_text(encoding="utf-8"))
        wo = self.wos[u["wo_id"]]
        before = wo["status"]
        for k, v in u.items():
            if k != "wo_id":
                wo[k] = v
        self.audit[u["wo_id"]].append({"event": "status_change", "from": before, "to": u["status"],
                                       "closed_at": u.get("closed_at"), "resolution_code": u.get("resolution_code"),
                                       "notes": u.get("notes")})

    def work_order(self, wo_id):
        return dict(self.wos[wo_id])

    def work_order_audit(self, wo_id):
        return list(self.audit[wo_id])
