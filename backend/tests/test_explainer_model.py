import copy

from fastapi.testclient import TestClient

from app.intel import explainer_model as em
from app.intel import fusion, main, pipeline
from app.intel.ranker import build_queue

NOW = "2025-12-01T18:00:00Z"
CASES = [((), NOW), (("a",), "2025-12-02T06:00:00Z"), (("b", "c"), NOW),
         (("d",), "2025-12-03T06:00:00Z"), (("e",), "2025-12-02T06:00:00Z")]


def setup_function():
    em.load(force=True)
    main.disabled_roles.clear()
    main.queue_cache.clear()


def teardown_function():
    em.load(force=True)


def queue(scen, now, disabled=()):
    st = pipeline.build_state(scen)
    return build_queue(pipeline.run(st, now, disabled), st)


def test_model_loads_and_uses_only_role_output_features():
    m = em.load()
    assert m is not None, em.status()
    assert m["version"] == "explainer-lgbm-1.0"
    known = set(em.LABELS)
    assert set(m["features"]) <= known
    # contract C09: work-order age is not leak evidence, so the model never sees it
    assert not {"wo_leak_age", "wo_score", "n_wo_open"} & set(m["features"])


def test_every_item_has_an_advisory_check_with_evidence():
    q = queue((), NOW)
    for it in q["items"]:
        mc = it["model_check"]
        assert mc["available"] is True
        assert set(mc["causes"]) == set(em.CAUSES)
        for cause, v in mc["causes"].items():
            assert 0.0 <= v["p"] <= 1.0
            if v["flagged"]:
                assert mc["evidence"][cause], cause          # a flagged cause always says why
                assert all(e["contribution"] > 0 for e in mc["evidence"][cause])
    top = {i["dma_id"]: i for i in q["items"]}
    assert top["DMA-MDP-007"]["model_check"]["causes"]["physical_leak"]["flagged"]
    assert "Model check (advisory" in top["DMA-MDP-007"]["alert_en"]


def test_model_never_changes_the_next_step_or_rank():
    for scen, now in CASES:
        with_model = queue(scen, now)
        em.unload()
        without = queue(scen, now)
        em.load(force=True)
        a = {i["dma_id"]: (i["rank"], i["next_step"]) for i in with_model["items"]}
        b = {i["dma_id"]: (i["rank"], i["next_step"]) for i in without["items"]}
        assert a == b, scen


def test_model_unloaded_is_safe_and_said():
    em.unload()
    q = queue((), NOW)
    for it in q["items"]:
        assert it["model_check"]["available"] is False
        assert "F9" not in it["rules_fired"]
        assert "Model check: unavailable, rules only" in it["alert_en"]


def test_disabled_role_skips_the_model():
    q = queue((), NOW, disabled=("reports",))
    assert all(it["model_check"]["available"] is False for it in q["items"])
    assert "role(s) disabled" in q["items"][0]["model_check"]["reason"]


def _fused(cause_ps, active=("physical_leak",)):
    out = pipeline.run(pipeline.build_state(()), NOW)
    f = copy.deepcopy(out["dmas"]["DMA-UTT-011"]["fusion"])
    f["active_patterns"] = list(active)
    check = {"available": True, "version": "test", "evidence": {},
             "causes": {c: {"p": cause_ps.get(c, 0.5), "threshold": 0.5, "flagged": cause_ps.get(c, 0.5) >= 0.5}
                        for c in em.CAUSES}}
    return fusion.apply_model_check(f, check)


def test_f9_strong_disagreement_forces_review():
    # rules say leak, model clearly does not
    f = _fused({"physical_leak": 0.02}, active=("physical_leak",))
    assert "F9" in f["rules_fired"]
    assert f["review_required"] is True and f["mode"] == "verify_first"
    assert f["confidence"] <= fusion.CONFLICT_CAP
    assert any("model check" in c for c in f["conflicts"])
    # model clearly sees a billing issue the rules do not name
    f = _fused({"billing_batch_artifact": 0.97}, active=())
    assert "F9" in f["rules_fired"]


def test_f9_does_not_fire_on_mild_disagreement_or_heat():
    f = _fused({"physical_leak": 0.3}, active=("physical_leak",))
    assert "F9" not in f["rules_fired"]
    # heat: a note only, and a missing city-wide surge never argues against a local one
    f = _fused({"heat_demand_surge": 0.97}, active=())
    assert "F9" not in f["rules_fired"] and f["model_notes"]
    f = _fused({"heat_demand_surge": 0.01}, active=("heat_demand_surge",))
    assert "F9" not in f["rules_fired"] and not f["model_notes"]


def test_intel_api_model_endpoints():
    client = TestClient(main.app)
    assert client.get("/health").json()["explainer_model"]["available"] is True
    assert client.post("/models/explainer/unload").json()["available"] is False
    q = client.get("/queue").json()
    assert q["explainer_model"]["available"] is False
    assert all(not i["model_check"]["available"] for i in q["items"])
    assert client.post("/models/explainer/load").json()["available"] is True
    assert "intel_explainer_model_loaded 1" in client.get("/metrics").text
