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
    intel_link.reset()
    intel_link.set_intel_off(False)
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


# ---------- UI support (step 8a)

def test_context_for_ui():
    ctx = client.get("/api/v1/context").json()
    assert len(ctx["dma_master"]) == 8 and "centroid_lat" in ctx["dma_master"][0]
    assert ctx["dma_boundaries"]["features"]
    assert {s["site_type"] for s in ctx["critical_sites"]} <= {"clinic", "hospital", "school"}
    assert all(w["source"] != "generated" for w in ctx["work_orders"])
    gul = [r for r in ctx["metrics_history"] if r["dma_id"] == "DMA-GUL-014"]
    assert len(gul) == 60 and gul[-1]["day"] <= ctx["now"][:10]


def test_context_shows_applied_scenarios():
    client.post("/api/v1/scenarios/b/apply")
    client.post("/api/v1/scenarios/c/apply")
    ctx = client.get("/api/v1/context").json()
    assert ctx["scenarios_applied"] == ["b", "c"]
    assert any(p["obs_type"] == "intraday_check" for p in ctx["point_checks"])
    assert any(s["feed_status"] != "live" for s in ctx["feed_status"]["sensors"])
    stale = [r for r in ctx["metrics_history"] if "flags_applied_at" in r]
    assert stale


def test_priority_bands_match_ui():
    assert ranked.priority_level(0.5) == "P1"
    assert ranked.priority_level(0.2) == "P2"
    assert ranked.priority_level(0.05) == "P3"
    assert ranked.priority_level(0.01) == "P4"


def test_cors_allows_vite_dev_server():
    r = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
    r = client.get("/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_ui_flow_assign_acknowledge_start_note():
    mdp = [c for c in client.get("/api/v1/cases").json() if c["dma_id"] == "DMA-MDP-007"][0]
    cid = mdp["case_id"]
    assert mdp["status"] == "assigned"
    r = client.post("/api/v1/cases/%s/transition" % cid, json={"action": "acknowledge", "actor": "crew_lead_night"})
    assert r.json()["status"] == "acknowledged" and r.json()["owner_role"] == "zone_engineer_mirpur"
    r = client.post("/api/v1/cases/%s/transition" % cid, json={"action": "note", "actor": "crew_lead_night"})
    assert r.status_code == 400
    r = client.post("/api/v1/cases/%s/transition" % cid,
                    json={"action": "note", "actor": "crew_lead_night", "note": "on site 21:40"})
    assert r.json()["status"] == "acknowledged"
    r = client.post("/api/v1/cases/%s/transition" % cid, json={"action": "start", "actor": "crew_lead_night"})
    assert r.json()["status"] == "in_progress"
    actions = [a["action"] for a in client.get("/api/v1/cases/" + cid).json()["audit"]]
    assert actions[-3:] == ["acknowledge", "note", "start"]


def test_start_needs_an_owner():
    case = [c for c in client.get("/api/v1/cases").json() if c["dma_id"] == "DMA-DHN-003"][0]
    assert case["owner_role"] is None
    client.post("/api/v1/cases/%s/transition" % case["case_id"], json={"action": "acknowledge", "actor": "coord"})
    r = client.post("/api/v1/cases/%s/transition" % case["case_id"], json={"action": "start", "actor": "coord"})
    assert r.status_code == 409 and "owner" in r.json()["detail"]


def test_replay_resets_and_applies_in_order():
    client.post("/api/v1/scenarios/d/apply")
    r = client.post("/api/v1/replay", json={"scenarios": ["b", "c"]}).json()
    assert r["scenarios"] == ["b", "c"]
    assert client.get("/api/v1/system").json()["scenarios_applied"] == ["b", "c"]
    q = client.get("/api/v1/queue").json()
    direct = intel_client.get("/queue", params={"scenarios": "b,c"}).json()
    assert q["now"] == direct["now"]
    assert q["scenarios"] == ["b", "c"]
    assert order(q)[:3] == order(direct)[:3]
    assert client.post("/api/v1/replay", json={"scenarios": ["z"]}).status_code == 404


def test_replay_e_closes_the_case():
    client.post("/api/v1/replay", json={"scenarios": ["e"]})
    gul = [c for c in client.get("/api/v1/cases").json() if c["wo_id"] == "WO-8831"][0]
    assert gul["status"] == "closed"


def test_feeds_recover_after_scenario_c():
    client.post("/api/v1/scenarios/c/apply")
    before = {i["dma_id"]: i for i in client.get("/api/v1/queue").json()["items"]}
    assert client.get("/api/v1/system").json()["global_ingest_status"] == "degraded"

    r = client.post("/api/v1/feeds/recover").json()
    assert r["rejected"] == [] and sorted(r["recovered"]) == ["SNS-GUL-14A", "SNS-MDP-07B"]
    system = client.get("/api/v1/system").json()
    assert system["global_ingest_status"] == "ok"
    assert all(f["feed_status"] == "live" for f in system["feed"])

    q = client.get("/api/v1/queue").json()
    after = {i["dma_id"]: i for i in q["items"]}
    for dma in ("DMA-MDP-007", "DMA-GUL-014"):
        # confidence comes back, but not to high: the readings are still flagged stale
        assert after[dma]["confidence"] > before[dma]["confidence"]
        assert after[dma]["confidence_band"] != "high"
    assert "hydraulic" not in after["DMA-MDP-007"]["roles_missing"]
    runs = client.get("/api/v1/ingest/runs").json()
    runs = runs.get("runs", runs) if isinstance(runs, dict) else runs
    assert any(x.get("kind") == "recover" for x in runs)


# ---------- metrics (step 8b)

def test_metrics_cover_queue_cases_and_routes():
    client.get("/api/v1/queue")
    client.get("/api/v1/queue")
    client.get("/api/v1/dma/DMA-GUL-014")
    gul = [c for c in client.get("/api/v1/cases").json() if c["wo_id"] == "WO-8831"][0]
    client.post("/api/v1/cases/%s/review" % gul["case_id"], json={"actor": "coord"})
    text = client.get("/metrics").text
    assert 'queue_cache_total{result="hit"}' in text
    assert 'queue_builds_total{source="intel"}' in text
    assert 'case_transitions_total{action="review",to="new"}' in text
    # ids are folded into the route template
    assert 'path="/api/v1/dma/{dma_id}"' in text and "DMA-GUL-014" not in text.split("feed_staleness")[0]


def test_fallback_is_cached_briefly(monkeypatch):
    monkeypatch.setattr(intel_link.httpx, "post", intel_down)
    client.get("/api/v1/queue")
    client.get("/api/v1/queue")
    text = client.get("/metrics").text
    assert "queue_fallback_active 1" in text
    assert ranked.cache["queue"]["source"] == "fallback"
    ranked.cache["built_at"] -= ranked.FALLBACK_RETRY_SECONDS + 1
    intel_link.link["down_until"] = 0.0
    monkeypatch.setattr(intel_link.httpx, "post", intel_post)
    assert client.get("/api/v1/queue").json()["source"] == "intel"


def test_feed_staleness_after_scenario_c():
    client.post("/api/v1/scenarios/c/apply")
    client.get("/api/v1/queue")
    text = client.get("/metrics").text
    line = [x for x in text.splitlines() if x.startswith("feed_staleness_seconds{") and "GUL-014" in x][0]
    assert float(line.split()[-1]) > 3600


def test_logs_hide_text_and_phone_numbers():
    from app.common.metrics import mask_log_fields
    out = mask_log_fields({"text": "পানি নেই", "reason": "call 01712345678", "row": 3})
    assert out["text"] == "[hidden]" and "12345678" not in out["reason"] and out["row"] == 3


def test_intel_marked_down_is_not_called_again(monkeypatch):
    tries = {"n": 0}

    def slow_down(url, json, timeout):
        tries["n"] += 1
        raise httpx.ConnectError("name lookup failed")

    monkeypatch.setattr(intel_link.httpx, "post", slow_down)
    client.get("/api/v1/queue")
    client.post("/api/v1/clock", json={"to": "2025-12-01T18:05:00Z"})
    q = client.get("/api/v1/queue").json()
    assert q["source"] == "fallback" and tries["n"] == 1
    assert "next try" in q["items"][0]["caveats"][0]


def test_operator_can_switch_ranking_model_off_and_on():
    assert client.get("/api/v1/queue").json()["source"] == "intel"
    assert client.post("/api/v1/roles/ranker/disable").json() == {"ranker": "disabled"}
    n = calls["n"]
    q = client.get("/api/v1/queue").json()
    assert q["source"] == "fallback"
    assert q["fallback_reason"] == intel_link.SWITCHED_OFF_REASON
    assert all(i["review_required"] for i in q["items"])
    assert calls["n"] == n  # intel is not called while switched off
    assert client.get("/api/v1/system").json()["intel"] == "switched_off"
    assert client.post("/api/v1/roles/ranker/enable").json() == {"ranker": "up"}
    assert client.get("/api/v1/queue").json()["source"] == "intel"
