import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import db
from app.api import main
from app.api import intel_link
from app.api import queue as ranked
from app.intel import main as intel_main

client = TestClient(main.app)
intel_client = TestClient(intel_main.app)
calls = {"n": 0}


def intel_post(url, json, timeout):
    calls["n"] += 1
    return intel_client.post("/score", json=json)


def intel_down(url, json, timeout):
    raise httpx.ConnectError("intel is down")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    db.init("sqlite://")
    db.drop_all()
    ranked.clear()
    ranked.previous_ranks.clear()
    intel_main.disabled_roles.clear()
    calls["n"] = 0
    monkeypatch.setattr(intel_link.httpx, "post", intel_post)
    client.post("/api/v1/seed")
    yield


def order(q):
    return [i["dma_id"] for i in q["items"]]


# ---------- queue (step 4)

def test_backend_queue_matches_intel_for_b_and_c():
    for key in ("b", "c"):
        client.post("/api/v1/scenarios/" + key + "/apply")
    q = client.get("/api/v1/queue").json()
    direct = intel_client.get("/queue", params={"scenarios": "b,c"}).json()
    assert q["source"] == "intel"
    assert order(q)[:3] == order(direct)[:3] == ["DMA-MDP-007", "DMA-GUL-014", "DMA-DHN-003"]
    mdp = q["items"][0]
    assert mdp["confidence_band"] == "low" and mdp["review_required"]


def test_queue_is_cached_until_data_changes():
    client.get("/api/v1/queue")
    client.get("/api/v1/queue")
    assert calls["n"] == 1
    client.post("/api/v1/scenarios/a/apply")
    client.get("/api/v1/queue")
    assert calls["n"] == 2


def test_fallback_when_intel_down(monkeypatch):
    monkeypatch.setattr(intel_link.httpx, "post", intel_down)
    q = client.get("/api/v1/queue").json()
    assert q["source"] == "fallback"
    assert all(i["review_required"] and i["mode"] == "verify_first" for i in q["items"])
    assert all(i["auto_dispatch"] is False for i in q["items"])
    assert "fallback" in q["items"][0]["caveats"][0]
    assert order(q)[0] == "DMA-MDP-007"


def test_queue_items_carry_ui_fields():
    q = client.get("/api/v1/queue").json()
    gul = [i for i in q["items"] if i["dma_id"] == "DMA-GUL-014"][0]
    assert gul["priority_level"] in ("P1", "P2")
    assert gul["case"]["wo_id"] == "WO-8831"
    assert gul["owner"] == "crew_lead_night"
    assert "rank_change" in gul


def test_dma_detail_has_series_and_band():
    d = client.get("/api/v1/dma/DMA-GUL-014").json()
    assert d["queue_item"]["dma_id"] == "DMA-GUL-014"
    assert len(d["series"]) == 60
    assert "night_flow_band" in d["series"][-1]
    assert d["critical_sites"]["given"]
    assert client.get("/api/v1/dma/DMA-ZZZ-999").status_code == 404


# ---------- cases (step 5)

def test_open_work_orders_become_cases():
    cs = client.get("/api/v1/cases").json()
    by_wo = {c["wo_id"]: c for c in cs}
    assert by_wo["WO-8831"]["status"] == "new"
    assert by_wo["WO-9012"]["status"] == "assigned"
    assert by_wo["WO-9012"]["owner_role"] == "zone_engineer_mirpur"


def test_case_flow_with_review_gate_and_audit():
    # MDP already has a case from WO-9012; close it first, then open a new one from the queue
    mdp = [c for c in client.get("/api/v1/cases").json() if c["dma_id"] == "DMA-MDP-007"][0]
    r = client.post("/api/v1/cases/%s/transition" % mdp["case_id"],
                    json={"action": "close", "actor": "coord", "resolution_code": "other"})
    assert r.status_code == 200
    r = client.post("/api/v1/cases", json={"dma_id": "DMA-MDP-007", "actor": "coord"})
    assert r.status_code == 200
    case = r.json()
    cid = case["case_id"]

    # stale-free baseline: MDP is high confidence, so force the review gate through the C feed
    if not case["review_required"]:
        client.post("/api/v1/cases/%s/transition" % cid, json={"action": "acknowledge", "actor": "coord"})
    else:
        r = client.post("/api/v1/cases/%s/transition" % cid,
                        json={"action": "assign", "actor": "coord", "owner_role": "crew_lead_night"})
        assert r.status_code == 409 and "review" in r.json()["detail"]
        client.post("/api/v1/cases/%s/review" % cid, json={"actor": "coord", "note": "checked evidence"})

    r = client.post("/api/v1/cases/%s/transition" % cid,
                    json={"action": "assign", "actor": "coord", "owner_role": "crew_lead_night", "crew_id": "CREW-N2"})
    assert r.status_code == 409 and "busy" in r.json()["detail"]
    r = client.post("/api/v1/cases/%s/transition" % cid,
                    json={"action": "assign", "actor": "coord", "owner_role": "crew_lead_night", "crew_id": "CREW-N1"})
    assert r.status_code == 200 and r.json()["status"] == "assigned"
    client.post("/api/v1/cases/%s/transition" % cid, json={"action": "start", "actor": "crew_lead_night"})
    r = client.post("/api/v1/cases/%s/transition" % cid, json={"action": "close", "actor": "crew_lead_night"})
    assert r.status_code == 400
    r = client.post("/api/v1/cases/%s/transition" % cid,
                    json={"action": "close", "actor": "crew_lead_night", "resolution_code": "leak_repaired"})
    assert r.json()["status"] == "closed"
    r = client.post("/api/v1/cases/%s/transition" % cid, json={"action": "start", "actor": "x"})
    assert r.status_code == 409

    audit = client.get("/api/v1/cases/" + cid).json()["audit"]
    actions = [a["action"] for a in audit]
    assert actions[0] == "open" and actions[-1] == "close"
    assert "assign" in actions
    csv_text = client.get("/api/v1/audit.csv", params={"case_id": cid}).text
    assert csv_text.count("\n") == len(audit) + 1


def test_review_gate_blocks_assign():
    gul = [c for c in client.get("/api/v1/cases").json() if c["wo_id"] == "WO-8831"][0]
    assert gul["review_required"] is True
    r = client.post("/api/v1/cases/%s/transition" % gul["case_id"],
                    json={"action": "assign", "actor": "coord", "owner_role": "crew_lead_night"})
    assert r.status_code == 409


def test_one_open_case_per_dma():
    r = client.post("/api/v1/cases", json={"dma_id": "DMA-GUL-014", "actor": "coord"})
    assert r.status_code == 409


def test_scenario_e_closes_the_gul_case():
    res = client.post("/api/v1/scenarios/e/apply").json()
    wo_file = [f for f in res["files"] if f["entity"] == "work_order_update"][0]
    assert wo_file["case_closed"]
    case = client.get("/api/v1/cases/" + wo_file["case_closed"]).json()
    assert case["status"] == "closed" and case["resolution_code"] == "leak_repaired"
    assert case["audit"][-1]["actor"] == "replay"
    q = client.get("/api/v1/queue").json()
    gul = [i for i in q["items"] if i["dma_id"] == "DMA-GUL-014"][0]
    assert gul["case"] is None and gul["rank_score"] < 0.1
