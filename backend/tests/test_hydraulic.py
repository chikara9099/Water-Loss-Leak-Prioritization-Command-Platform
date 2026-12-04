from app.intel import loader
from app.intel.hydraulic import analyse_hydraulic, score_dma

NOW = "2025-12-01T18:00:00Z"
DMAS = list(loader.load_dma_master().keys())


def run(now=NOW, feed=None, work_orders=None, pressure=None):
    if pressure is None:
        pressure = loader.load_pressure_events()
    if work_orders is None:
        work_orders = loader.load_work_orders()
    return analyse_hydraulic(pressure, work_orders, feed, DMAS, now)


def test_gul_open_event_and_old_work_order():
    r = run()["by_dma"]["DMA-GUL-014"]
    assert r["pressure_event"] == "PE-4401"
    assert r["pressure_score"] == 0.6
    assert r["work_order"] == "WO-8831"
    assert r["work_order_score"] > 0.9
    assert 0.6 < r["score"] < 0.7     # 0.89 x 0.6 + 0.11 x 1.0 (re-tuned weights)
    text = " ".join(r["evidence"])
    assert "PE-4401" in text and "WO-8831" in text and "13 days old" in text


def test_mdp_ended_event_fades():
    r = run()["by_dma"]["DMA-MDP-007"]
    assert r["pressure_event"] == "PE-4402"
    assert 0.25 < r["pressure_score"] < 0.4   # high event ended 20h ago, 12h half-life
    later = run("2025-12-03T18:00:00Z")["by_dma"]["DMA-MDP-007"]
    assert later["pressure_score"] < r["pressure_score"] / 3


def test_dhn_is_quiet():
    r = run()["by_dma"]["DMA-DHN-003"]
    assert r["score"] < 0.15


def test_no_data_scores_zero():
    r = run()["by_dma"]["DMA-UTT-011"]
    assert r["score"] == 0.0
    assert r["available"] is True
    assert r["feed_status"] == "live"


def test_future_event_ignored():
    # Data_Pack events only: the generated history has older GUL events of its own
    r = run("2025-12-01T13:00:00Z", pressure=loader.load_sample_pressure_events())["by_dma"]["DMA-GUL-014"]
    assert r["pressure_event"] is None
    assert r["pressure_score"] == 0.0


def test_unassigned_null_owner():
    r = run()["by_dma"]["DMA-JTR-002"]
    assert r["open_work_orders"][0]["assignee_role"] is None
    assert "owner unassigned" in " ".join(r["evidence"])


def test_scenario_c_feed_states():
    out = run(feed=loader.load_feed_status())
    assert out["global_ingest_status"] == "degraded"

    gul = out["by_dma"]["DMA-GUL-014"]
    assert gul["feed_status"] == "stale"
    assert gul["available"] is True
    assert gul["freshness"] == 0.4
    assert gul["as_of"] == "2025-12-01T14:32:00Z"
    assert gul["stale_minutes"] == 208
    # PE-4401 started 14:00, so it was already open at the last live time
    assert gul["pressure_event"] == "PE-4401"
    assert "stale since 2025-12-01T14:32:00Z (3h28m)" in gul["evidence"][0]

    mdp = out["by_dma"]["DMA-MDP-007"]
    assert mdp["feed_status"] == "offline"
    assert mdp["available"] is False
    assert mdp["pressure_score"] == 0.0
    assert "offline since 2025-12-01T10:05:00Z" in mdp["evidence"][0]

    dhn = out["by_dma"]["DMA-DHN-003"]
    assert dhn["feed_status"] == "live"
    assert dhn["freshness"] == 1.0


def test_stale_feed_freezes_pressure():
    # an event that starts after the last live time must not be seen
    feed = {"global_ingest_status": "degraded",
            "sensors": [{"sensor_id": "S1", "dma_id": "DMA-UTT-011", "feed_status": "stale",
                         "last_live_at": "2025-12-01T12:00:00Z"}]}
    pressure = loader.load_pressure_events() + [{
        "event_id": "PE-X", "dma_id": "DMA-UTT-011", "ts_start": "2025-12-01T15:00:00Z", "ts_end": None,
        "severity": "high", "pressure_kpa": 90.0, "sensor_id": "S1", "feed_status": "live"}]
    r = score_dma("DMA-UTT-011", pressure, loader.load_work_orders(), feed, NOW)
    assert r["pressure_score"] == 0.0
    live = score_dma("DMA-UTT-011", pressure, loader.load_work_orders(), None, NOW)
    assert live["pressure_score"] == 1.0


def test_scenario_e_closed_work_order():
    later = "2025-12-01T21:00:00Z"      # WO-8831 closes at 20:15
    before = run(later)["by_dma"]["DMA-GUL-014"]
    wos = loader.merge_work_order_update(loader.load_work_orders(), loader.load_work_order_update())
    closed = [w for w in wos if w["wo_id"] == "WO-8831"][0]
    assert closed["status"] == "closed"
    assert closed["assignee_role"] == "crew_lead_night"
    after = run(later, work_orders=wos)["by_dma"]["DMA-GUL-014"]
    assert after["work_order_score"] == 0.0
    assert after["score"] < before["score"]
    assert "WO-8831 closed (leak_repaired)" in " ".join(after["evidence"])


def test_repair_solves_open_pressure_event():
    # PE-4401 has no ts_end in the data; WO-8831 repair at 20:15 should end it
    wos = loader.merge_work_order_update(loader.load_work_orders(), loader.load_work_order_update())
    r = run("2025-12-02T06:00:00Z", work_orders=wos)["by_dma"]["DMA-GUL-014"]
    assert r["pressure_score"] == 0.0
    assert "PE-4401 treated as solved at 2025-12-01T20:15:00Z (WO-8831 repaired)" in r["evidence"]
    # before the repair time the event still counts
    before = run("2025-12-01T20:00:00Z", work_orders=wos)["by_dma"]["DMA-GUL-014"]
    assert before["pressure_score"] == 0.6


def test_closure_not_seen_before_closed_at():
    wos = loader.merge_work_order_update(loader.load_work_orders(), loader.load_work_order_update())
    at_18 = run(work_orders=wos)["by_dma"]["DMA-GUL-014"]
    assert at_18["work_order"] == "WO-8831"


def test_sla_counts_down():
    # 36h left at the snapshot 2025-12-01T12:00Z
    snap = run("2025-12-01T12:00:00Z")["by_dma"]["DMA-GUL-014"]["open_work_orders"][0]
    assert snap["sla_hours_remaining"] == 36
    now = run()["by_dma"]["DMA-GUL-014"]["open_work_orders"][0]
    assert now["sla_hours_remaining"] == 30
    later = run("2025-12-02T18:00:00Z")["by_dma"]["DMA-GUL-014"]
    assert later["open_work_orders"][0]["sla_hours_remaining"] == 6
    overdue = run("2025-12-03T18:00:00Z")["by_dma"]["DMA-GUL-014"]
    assert "SLA overdue" in " ".join(overdue["evidence"])


def test_future_feed_snapshot_is_not_used():
    # scenario C's 12-01 feed must not freeze or degrade an earlier day
    feed = {"global_ingest_status": "degraded",
            "sensors": [{"sensor_id": "SNS-GUL-14A", "dma_id": "DMA-GUL-014", "feed_status": "stale",
                         "last_live_at": "2025-12-01T14:32:00Z"}]}
    events = [{"event_id": "PE-X", "dma_id": "DMA-GUL-014", "ts_start": "2025-12-01T17:30:00Z", "ts_end": None,
               "severity": "medium", "pressure_kpa": 142, "sensor_id": "SNS-GUL-14A", "feed_status": "stale"}]
    out = analyse_hydraulic(events, [], feed, ["DMA-GUL-014"], "2025-09-10T06:00:00Z")
    gul = out["by_dma"]["DMA-GUL-014"]
    assert gul["feed_status"] == "live" and gul["pressure_score"] == 0.0
    assert out["global_ingest_status"] == "ok"
    later = analyse_hydraulic(events, [], feed, ["DMA-GUL-014"], "2025-12-01T18:00:00Z")
    assert later["by_dma"]["DMA-GUL-014"]["feed_status"] == "stale"
    assert later["global_ingest_status"] == "degraded"


def _event(eid, ts, status):
    return {"event_id": eid, "dma_id": "DMA-UTT-011", "ts_start": ts, "ts_end": "2025-12-01T00:00:00Z",
            "severity": "low", "pressure_kpa": 160.0, "sensor_id": "SNS-UTT-11A", "feed_status": status}


def test_feed_status_from_latest_recent_event_not_first():
    # no feed file: the latest event describes the feed; an old stale flag no longer does
    old_stale = [_event("PE-1", "2025-11-01T10:00:00Z", "stale"), _event("PE-2", "2025-11-20T10:00:00Z", "live")]
    r = score_dma("DMA-UTT-011", old_stale, [], None, NOW)
    assert r["feed_status"] == "live"
    fresh_stale = [_event("PE-1", "2025-11-01T10:00:00Z", "live"), _event("PE-2", "2025-12-01T10:00:00Z", "stale")]
    r = score_dma("DMA-UTT-011", fresh_stale, [], None, NOW)
    assert r["feed_status"] == "stale"
    assert r["stale_minutes"] is None      # an event carries no last-live time


def test_stale_event_without_last_live_time_does_not_crash_fusion():
    # regression: fusion used to compute None // 60 here (first-known event stale, no feed file)
    from app.intel.fusion import fuse_dma
    from app.intel.temporal import score_dma as temporal_score
    events = [_event("PE-1", "2025-12-01T10:00:00Z", "stale")]
    h = score_dma("DMA-UTT-011", events, [], None, NOW)
    t = temporal_score(loader.load_base_metrics(), "DMA-UTT-011", NOW)
    f = fuse_dma("DMA-UTT-011", t, h, {"score": 0.0, "social_share": 0.0, "distinct_count": 0})
    assert "F4" in f["rules_fired"]
    assert any("last live time unknown" in c for c in f["caveats"])
    assert f["confidence"] <= 0.60
