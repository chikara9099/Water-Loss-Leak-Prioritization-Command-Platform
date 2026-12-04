import json

import pytest
from fastapi.testclient import TestClient

from app.api import db
from app.api import main
from app.intel import main as intel_main
from datagen.paths import SAMPLES

client = TestClient(main.app)


@pytest.fixture(autouse=True)
def fresh_db():
    db.init("sqlite://")
    db.drop_all()
    client.post("/api/v1/seed")
    yield


def upload(entity, name, content):
    return client.post("/api/v1/ingest/" + entity, files={"file": (name, content)}).json()


def test_seed_loads_extended_data_once():
    s = client.get("/api/v1/system").json()
    assert s["seeded"] is True
    assert s["counts"]["dma_master"] == 8
    assert s["counts"]["dma_metrics"] > 700
    assert s["generated_metric_rows"] > 0
    assert s["counts"]["ingest_rejects"] == 0
    again = client.post("/api/v1/seed").json()
    assert again["seeded"] is False


def test_invalid_rows_rejected_and_logged():
    res = upload("metrics", "invalid_ingest.csv", (SAMPLES / "invalid_ingest.csv").read_bytes())
    assert res["accepted"] == 0
    assert len(res["rejected"]) == 6
    rejects = client.get("/api/v1/ingest/rejects", params={"run_id": res["run_id"]}).json()
    assert len(rejects) == 6
    assert all(r["reason"] for r in rejects)
    reasons = " ".join(r["reason"] for r in rejects)
    assert "negative" in reasons and "timestamp" in reasons and "unknown dma_id" in reasons


def test_report_text_hidden_in_reject_log():
    csv = ("report_id,ts,channel,text,language,landmark,dma_id_hint,lat,lon,duplicate_of\n"
           "RPT-X1,2025-12-01T17:00:00Z,app,secret words here,en,,DMA-ZZZ-999,,,\n")
    res = upload("reports", "r.csv", csv)
    assert res["accepted"] == 0
    rejects = client.get("/api/v1/ingest/rejects", params={"run_id": res["run_id"]}).json()
    assert "secret" not in json.dumps(rejects)


def test_scenario_b_overlay_is_point_check():
    client.post("/api/v1/scenarios/b/apply")
    m = client.get("/api/v1/metrics/DMA-DHN-003/2025-12-01").json()
    assert m["record"]["metered_consumption_kl"] == 382.5
    assert len(m["point_checks"]) == 1
    assert m["point_checks"][0]["metered_consumption_kl"] == 382.0


def test_scenario_c_keeps_values_and_adds_flags():
    r = client.post("/api/v1/scenarios/c/apply").json()
    assert r["applied"] is True
    m = client.get("/api/v1/metrics/DMA-GUL-014/2025-12-01").json()["record"]
    assert m["ts"] == "2025-12-01T00:00:00Z"
    assert (m["metered_consumption_kl"], m["night_flow_kl_h"], m["inflow_kl"]) == (706.0, 21.5, 778.0)
    assert {"stale", "estimated"} <= set(m["data_quality_flags"])
    s = client.get("/api/v1/system").json()
    assert s["global_ingest_status"] == "degraded"
    state = client.get("/api/v1/state").json()["state"]
    assert state["feed"]["global_ingest_status"] == "degraded"
    flags_only = [x for x in state["metrics"] if x["obs_type"] == "flags_only"]
    assert flags_only and flags_only[0]["metered_consumption_kl"] is None


def test_scenario_e_merges_work_order_and_audits():
    client.post("/api/v1/scenarios/e/apply")
    wo = client.get("/api/v1/work_orders/WO-8831").json()
    assert wo["status"] == "closed"
    assert wo["assignee_role"] == "crew_lead_night"
    assert wo["sla_hours_remaining"] == 36
    change = [a for a in wo["audit"] if a["event"] == "status_change"]
    assert change[-1]["from"] == "open" and change[-1]["to"] == "closed"


def test_scenario_applied_once_and_clock_moves_forward():
    first = client.post("/api/v1/scenarios/d/apply").json()
    assert first["sim_now"] == "2025-12-03T00:00:00Z"
    second = client.post("/api/v1/scenarios/d/apply").json()
    assert second["applied"] is False
    back = client.post("/api/v1/clock", json={"to": "2025-12-01T00:00:00Z"}).json()
    assert back["sim_now"] == "2025-12-03T00:00:00Z"
    assert client.post("/api/v1/scenarios/z/apply").status_code == 404


def test_real_row_replaces_generated_row():
    state = client.get("/api/v1/state").json()["state"]
    gen = [m for m in state["metrics"] if m["is_generated"]][0]
    csv = ("dma_id,ts,metered_consumption_kl,night_flow_kl_h,inflow_kl,data_quality_flags\n"
           + gen["dma_id"] + "," + gen["ts"] + ",111.0,11.0,120.0,ok\n")
    res = upload("metrics", "fix.csv", csv)
    assert res["accepted"] == 1
    m = client.get("/api/v1/metrics/" + gen["dma_id"] + "/" + gen["ts"][:10]).json()["record"]
    assert m["metered_consumption_kl"] == 111.0 and m["is_generated"] is False
    # a second real copy of the same key is a duplicate, the first stays
    res = upload("metrics", "fix2.csv", csv.replace("111.0", "999.0"))
    assert res["duplicates"] == 1


def test_state_has_no_ground_truth_and_real_nulls():
    client.post("/api/v1/scenarios/a/apply")
    text = client.get("/api/v1/state").text
    assert "ground_truth" not in text
    assert "physical_leak_onset" not in text
    state = json.loads(text)["state"]
    wo = [w for w in state["work_orders"] if w["wo_id"] == "WO-9100"][0]
    assert wo["assignee_role"] is None
    assert all(isinstance(m["flags"], list) for m in state["metrics"])


def test_bad_json_upload_rejected():
    res = upload("work_order_update", "u.json", json.dumps({"wo_id": "WO-0000", "status": "closed"}))
    assert res["accepted"] == 0 and "unknown wo_id" in res["rejected"][0]["reason"]
    res = upload("feed_status", "f.json", json.dumps({"sensors": []}))
    assert res["accepted"] == 0


def test_state_is_accepted_by_intel_score():
    for key in ("b", "c"):
        client.post("/api/v1/scenarios/" + key + "/apply")
    body = client.get("/api/v1/state").json()
    r = TestClient(intel_main.app).post("/score", json=body)
    assert r.status_code == 200
    assert len(r.json()["items"]) == 8


def test_ready_and_metrics():
    assert client.get("/ready").status_code == 200
    text = client.get("/metrics").text
    assert 'ingest_rows_total{entity="metrics",status="accepted"}' in text
    assert 'http_request_duration_seconds_count{service="api",method="GET",path="/ready",status="200"}' in text
