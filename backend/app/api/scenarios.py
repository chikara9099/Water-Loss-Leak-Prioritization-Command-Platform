# Scenario replay: apply the Data_Pack scenario files to the stored data.
# Each scenario goes through the same ingest checks as an upload.

from sqlalchemy import select

from app.api import db
from app.api import ingest
from app.api import cases
from app.common.clock import parse_ts
from datagen.paths import DATA_PACK
from app.api.seed import GENERATED

SCENARIO_DIR = DATA_PACK / "scenarios"

# key -> (folder, [(entity, file)])
SCENARIOS = {
    "a": ("scenario_a_billing_spike", [("metrics", "dma_metrics_overlay.csv")]),
    "b": ("scenario_b_report_flood", [("reports", "citizen_reports_burst.csv"),
                                      ("metrics", "dma_metrics_overlay.csv")]),
    "c": ("scenario_c_stale_pressure", [("feed_status", "pressure_feed_status.json")]),
    "d": ("scenario_d_combined_stress", [("metrics", "dma_metrics_overlay.csv")]),
    "e": ("scenario_e_case_closure", [("metrics", "dma_metrics_normalize.csv"),
                                      ("work_order_update", "work_order_update.json")]),
    # holdout self-test: the teammate's completed holdout rows (inflow and consumption filled)
    "h": (None, [("metrics", "holdout_injection_completed.csv")]),
}

TITLES = {
    "a": "Billing spike (JTR)",
    "b": "Report flood (DHN)",
    "c": "Stale pressure feed",
    "d": "Combined stress (MDP)",
    "e": "Case closure (WO-8831)",
    "h": "Holdout injection",
}


def scenario_path(key, filename):
    folder = SCENARIOS[key][0]
    if folder is None:
        return GENERATED / filename
    return SCENARIO_DIR / folder / filename


def newest_ts(results_rows):
    newest = None
    for ts in results_rows:
        if ts and ingest.ts_ok(ts) and (newest is None or ts > newest):
            newest = ts
    return newest


def file_times(entity, path):
    # timestamps in a scenario file, used to move the clock forward
    if entity == "feed_status":
        doc = ingest.read_json(path)
        return [s["last_live_at"] for s in doc["sensors"]] + [o["ts"] for o in doc["dma_metric_overlay"]]
    if entity == "work_order_update":
        return [ingest.read_json(path).get("closed_at")]
    return [r.get("ts") for r in ingest.read_csv_rows(path)]


def move_clock(conn, ts):
    now = ingest.get_sim_now(conn)
    if ts and parse_ts(ts) > parse_ts(now):
        ingest.set_state(conn, "sim_now", ts)
        return ts
    return now


def applied(conn):
    return [r.scenario for r in conn.execute(select(db.scenario_log.c.scenario))]


def apply(key):
    key = key.lower()
    if key not in SCENARIOS:
        raise ValueError("unknown scenario " + key)
    with db.get_engine().begin() as conn:
        if key in applied(conn):
            return {"scenario": key, "applied": False, "reason": "already applied",
                    "sim_now": ingest.get_sim_now(conn)}

    results = []
    times = []
    for entity, filename in SCENARIOS[key][1]:
        path = scenario_path(key, filename)
        if not path.exists():
            results.append({"entity": entity, "file": filename, "error": "file not found"})
            continue
        with db.get_engine().begin() as conn:
            move_clock(conn, newest_ts(file_times(entity, path)))
        if entity == "feed_status":
            res = ingest.ingest_feed_status(path, kind="scenario", source_name=filename)
        elif entity == "work_order_update":
            res = ingest.apply_work_order_update(path, kind="scenario", source_name=filename)
            if res["accepted"]:
                closed = cases.sync_work_order_update(ingest.read_json(path)["wo_id"], actor="replay")
                if closed:
                    res["case_closed"] = closed["case_id"]
        else:
            res = ingest.ingest_csv(entity, path, kind="scenario", source_name=filename)
        times += file_times(entity, path)
        results.append({"entity": entity, "file": filename, "accepted": res["accepted"],
                        "duplicates": res["duplicates"], "rejected": res["rejected"],
                        "case_closed": res.get("case_closed")})

    with db.get_engine().begin() as conn:
        now = move_clock(conn, newest_ts(times))
        conn.execute(db.scenario_log.insert().values(scenario=key, applied_at=now, summary=results))
    ingest.log_event("scenario_applied", scenario=key, sim_now=now,
                     accepted=sum(r.get("accepted", 0) for r in results))
    return {"scenario": key, "title": TITLES[key], "applied": True, "sim_now": now, "files": results}


def advance_clock(ts):
    if not ingest.ts_ok(ts):
        raise ValueError("invalid timestamp")
    with db.get_engine().begin() as conn:
        return move_clock(conn, ts)
