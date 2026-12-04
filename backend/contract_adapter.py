# Adapter that runs tests/contract against the real backend ingest code.
#   PLATFORM_ADAPTER=contract_adapter:Adapter pytest tests/contract
# It uses an in-memory SQLite database, so nothing touches the real database.
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
for p in (BACKEND, BACKEND.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.api import db  # noqa: E402
from app.api import ingest  # noqa: E402
from app.api import records  # noqa: E402
from app.api import intel_link  # noqa: E402
from app.api.ingest import read_csv_rows  # noqa: E402
from app.api.seed import GENERATED  # noqa: E402
from datagen.paths import SAMPLES  # noqa: E402

# the contract tests load only the Data_Pack rows (4 days); R1 needs a baseline,
# so the generated history is added when an intelligence method is called
NOW = "2025-12-01T18:00:00Z"

TEMPORAL_TO_PATTERNS = {
    "leak": ["physical_leak"],
    "night_flow_uplift": ["physical_leak"],
    "leak+demand": ["physical_leak", "heat_demand_surge"],
    "demand_surge": ["heat_demand_surge"],
    "billing_artifact": ["billing_batch_artifact"],
}


class Adapter:
    def __init__(self):
        db.init("sqlite://")

    def reset(self):
        db.drop_all()
        ingest.ingest_csv("dma_master", SAMPLES / "dma_master.csv", kind="seed")
        self.history_loaded = False

    def load_history(self):
        if self.history_loaded:
            return
        path = GENERATED / "dma_metrics_extended.csv"
        rows = [r for r in read_csv_rows(path) if r.get("source") != "original"]
        if rows:
            header = list(rows[0].keys())
            text = ",".join(header) + "\n" + "\n".join(",".join(r[h] for h in header) for r in rows) + "\n"
            ingest.ingest_csv("metrics", text, kind="seed", source_name="generated history")
        self.history_loaded = True

    def scored(self, now):
        self.load_history()
        with db.get_engine().connect() as conn:
            state = records.build_state(conn)
        return intel_link.local_score(state, now)

    def active_patterns(self, dma_id, day):
        queue, out = self.scored(day + "T18:00:00Z")
        t = out["dmas"][dma_id]["temporal"]
        if t.get("day") != day:
            return set()
        return set(TEMPORAL_TO_PATTERNS.get(t.get("pattern"), []))

    def recommended_action(self, wo_id):
        with db.get_engine().connect() as conn:
            wo = records.work_order(conn, wo_id)
        queue, out = self.scored(NOW)
        item = [i for i in queue["items"] if i["dma_id"] == wo["dma_id"]][0]
        return {
            "wo_id": wo_id,
            "dma_id": wo["dma_id"],
            "mode": item["mode"],
            "confidence": "review_required" if item["review_required"] else item["confidence_band"],
            "confidence_band": item["confidence_band"],
            "next_step": item["next_step"],
            "rules_fired": item["rules_fired"],
            "auto_dispatch": False,
        }

    def ingest_metrics(self, path):
        res = ingest.ingest_csv("metrics", Path(path))
        return {"accepted": res["accepted"], "rejected": res["rejected"]}

    def metric_of_record(self, dma_id, day):
        with db.get_engine().connect() as conn:
            return records.metric_of_record(conn, dma_id, day)

    def point_checks(self, dma_id, day):
        with db.get_engine().connect() as conn:
            return records.point_checks(conn, dma_id, day)

    def ingest_feed_status(self, path):
        return ingest.ingest_feed_status(Path(path))

    def feed_state(self, dma_id):
        with db.get_engine().connect() as conn:
            return records.feed_state(conn, dma_id)

    def ingest_crews(self, path):
        return ingest.ingest_csv("crews", Path(path))

    def resolve_crew(self, role, at_ts, need_type=None):
        with db.get_engine().connect() as conn:
            return records.resolve_crew(conn, role, at_ts, need_type)

    def ingest_work_orders(self, path):
        return ingest.ingest_csv("work_orders", Path(path))

    def apply_work_order_update(self, path):
        return ingest.apply_work_order_update(Path(path))

    def work_order(self, wo_id):
        with db.get_engine().connect() as conn:
            return records.work_order(conn, wo_id)

    def work_order_audit(self, wo_id):
        with db.get_engine().connect() as conn:
            return records.work_order_audit(conn, wo_id)
