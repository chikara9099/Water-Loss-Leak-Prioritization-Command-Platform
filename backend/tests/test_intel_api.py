from fastapi.testclient import TestClient

from app.intel import main, pipeline

client = TestClient(main.app)


def setup_function():
    main.disabled_roles.clear()
    main.queue_cache.clear()


def order(q):
    return [i["dma_id"] for i in q["items"]]


def test_health_has_versions():
    r = client.get("/health").json()
    assert r["status"] == "ok"
    assert r["versions"]["fusion"] == "fusion-1.2"


def test_queue_baseline():
    q = client.get("/queue").json()
    assert q["now"] == "2025-12-01T18:00:00Z"
    assert order(q)[:2] == ["DMA-MDP-007", "DMA-GUL-014"]
    assert q["versions"]["ranker"] == "ranker-1.2"


def test_queue_scenario_b():
    q = client.get("/queue?scenarios=b").json()
    assert order(q)[2] == "DMA-DHN-003"
    assert "F1" in q["items"][2]["rules_fired"]


def test_queue_b_and_c():
    q = client.get("/queue?scenarios=b,c").json()
    assert q["global_ingest_status"] == "degraded"
    gul = [i for i in q["items"] if i["dma_id"] == "DMA-GUL-014"][0]
    assert gul["confidence_band"] == "medium"


def test_clock_moves_forward_for_later_scenarios():
    assert client.get("/queue?scenarios=d").json()["now"] == "2025-12-03T00:00:00Z"
    assert client.get("/queue?scenarios=e").json()["now"] == "2025-12-02T00:00:00Z"


def test_unknown_scenario_rejected():
    r = client.get("/queue?scenarios=z")
    assert r.status_code == 400


def test_role_disable_changes_queue_and_metrics():
    client.post("/roles/temporal/disable")
    q = client.get("/queue").json()
    assert q["disabled_roles"] == ["temporal"]
    assert order(q)[:2] == ["DMA-GUL-014", "DMA-MDP-007"]
    assert 'intel_role_up{role="temporal"} 0' in client.get("/metrics").text
    client.post("/roles/temporal/enable")
    assert order(client.get("/queue").json())[:2] == ["DMA-MDP-007", "DMA-GUL-014"]


def test_unknown_role_404():
    assert client.post("/roles/magic/disable").status_code == 404


def test_post_score_with_state():
    state = pipeline.build_state(["b"])
    state["master"] = list(state["master"].values())   # backend may send a list
    r = client.post("/score", json={"state": state, "now": "2025-12-01T18:00:00Z"})
    assert r.status_code == 200
    assert order(r.json())[:3] == ["DMA-MDP-007", "DMA-GUL-014", "DMA-DHN-003"]


def test_post_score_missing_keys():
    r = client.post("/score", json={"state": {"metrics": []}})
    assert r.status_code == 400
    assert "missing" in r.json()["detail"]


def test_metrics_text():
    client.get("/queue?scenarios=b")
    text = client.get("/metrics").text
    assert "intel_score_duration_seconds_count" in text
    assert 'fusion_rules_fired_total{rule="F1"}' in text
    assert 'http_request_duration_seconds_bucket{service="intel",method="GET",path="/queue",status="200",le="+Inf"}' in text


def test_intent_model_switch():
    r = client.post("/models/intent/unload").json()
    assert r["loaded"] is False and r["fallback"] == "rules"
    q = client.get("/queue", params={"scenarios": "b"}).json()
    assert q["intent_model"]["loaded"] is False
    r = client.post("/models/intent/load").json()
    assert r["loaded"] is True
    assert client.get("/health").json()["intent_model"]["loaded"] is True
