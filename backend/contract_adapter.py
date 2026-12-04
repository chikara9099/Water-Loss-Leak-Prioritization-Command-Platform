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
from datagen.paths import SAMPLES  # noqa: E402


class Adapter:
    def __init__(self):
        db.init("sqlite://")

    def reset(self):
        db.drop_all()
        ingest.ingest_csv("dma_master", SAMPLES / "dma_master.csv", kind="seed")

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
