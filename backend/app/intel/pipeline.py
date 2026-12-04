# Runs all roles and fusion for one state.
# A state is everything the roles need. GET /queue builds it from the CSV files
# (extended data + scenario files); the backend sends the same state from the database.
from app.intel import loader
from app.intel import temporal
from app.intel import hydraulic
from app.intel import reports_nlp
from app.intel import fusion
from app.intel import explainer_model


def build_state(scenarios=()):
    # extended data plus the chosen scenario files; "h" adds the holdout rows
    metrics = loader.load_base_metrics()
    reports = loader.load_base_reports()
    work_orders = loader.load_work_orders()
    feed = None
    for name in scenarios:
        if name in ("a", "b", "c", "d", "e"):
            metrics = metrics + loader.load_scenario_metrics(name)
        if name == "b":
            reports = reports + loader.load_burst_reports()
        if name == "c":
            feed = loader.load_feed_status()
        if name == "e":
            work_orders = loader.merge_work_order_update(work_orders, loader.load_work_order_update())
        if name == "h":
            metrics = metrics + loader.load_holdout(metrics)
    return {
        "metrics": metrics,
        "reports": reports,
        "pressure_events": loader.load_pressure_events(),
        "work_orders": work_orders,
        "feed": feed,
        "master": loader.load_dma_master(),
        "gazetteer": loader.load_gazetteer(),
        "critical_sites": loader.load_critical_sites(),
        "crews": loader.load_crews(),
    }


def run(state, now_ts, disabled=()):
    dma_ids = list(state["master"].keys())
    t_out = temporal.score_all(state["metrics"], dma_ids, now_ts)
    h_out = hydraulic.analyse_hydraulic(state["pressure_events"], state["work_orders"], state["feed"], dma_ids, now_ts)
    r_out = reports_nlp.analyse_reports(state["reports"], state["gazetteer"], state["master"], now_ts)

    results = {}
    for dma_id in dma_ids:
        results[dma_id] = {
            "temporal": t_out[dma_id],
            "hydraulic": h_out["by_dma"][dma_id],
            "reports": r_out["by_dma"][dma_id],
            "fusion": fusion.fuse_dma(dma_id, t_out[dma_id], h_out["by_dma"][dma_id],
                                      r_out["by_dma"][dma_id], disabled),
        }
    # advisory model check (explainer role): needs every DMA's role outputs for the city context
    checks = explainer_model.model_checks(results, disabled)
    for dma_id in dma_ids:
        results[dma_id]["explainer"] = checks[dma_id]
        fusion.apply_model_check(results[dma_id]["fusion"], checks[dma_id])
    return {
        "now": now_ts,
        "global_ingest_status": h_out["global_ingest_status"],
        "reports_needing_review": [x["report_id"] for x in r_out["needs_review"]],
        "dmas": results,
    }
