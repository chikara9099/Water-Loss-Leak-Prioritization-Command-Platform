# Fallback ranker: used by the backend when the intel service is down or too slow.
# Simple and safe: night-flow rise against the DMA's own recent days, times population.
# Every item is marked review_required, and the source says "fallback".
from statistics import median

FALLBACK_VERSION = "fallback-1.0"
RECENT_DAYS = 28


def night_flow_rise(metrics, dma_id, now):
    rows = sorted([m for m in metrics if m["dma_id"] == dma_id and m["obs_type"] == "daily"
                   and m["ts"] <= now and m["night_flow_kl_h"] is not None], key=lambda m: m["ts"])
    if len(rows) < 8:
        return None, None
    today = rows[-1]
    past = [m["night_flow_kl_h"] for m in rows[-RECENT_DAYS - 1:-1]]
    base = median(past)
    if base <= 0:
        return None, today
    return today["night_flow_kl_h"] / base - 1, today


def fallback_queue(state, now, reason):
    master = state["master"]
    if isinstance(master, dict):
        master = list(master.values())
    max_pop = max([m.get("population_est") or 0 for m in master] or [1]) or 1
    items = []
    for m in master:
        rise, today = night_flow_rise(state["metrics"], m["dma_id"], now)
        rise_score = max(0.0, min(1.0, (rise or 0.0) / 0.20))
        pop = (m.get("population_est") or 0) / max_pop
        score = rise_score * (0.7 + 0.3 * pop)
        evidence = []
        if rise is not None:
            evidence.append("night_flow_kl_h %.1f on %s, %+.0f%% vs recent median (fallback rule)"
                            % (today["night_flow_kl_h"], today["ts"][:10], 100 * rise))
        else:
            evidence.append("not enough daily data for the fallback rule")
        items.append({
            "dma_id": m["dma_id"],
            "name": m.get("name"),
            "rank_score": round(score, 3),
            "likelihood": round(rise_score, 3),
            "confidence": 0.3,
            "confidence_band": "low",
            "review_required": True,
            "mode": "verify_first",
            "auto_dispatch": False,
            "patterns": ["night_flow_uplift"] if rise_score > 0 else [],
            "evidence": evidence,
            "caveats": ["Intelligence service unavailable (%s): simple fallback ranking, review everything" % reason],
            "next_step": "pressure_survey" if rise_score >= 0.25 else "monitor",
            "suggested_crew": None,
            "ranker_version": FALLBACK_VERSION,
        })
    items.sort(key=lambda i: (-i["rank_score"], i["dma_id"]))
    for n, item in enumerate(items, 1):
        item["rank"] = n
    return {"now": now, "source": "fallback", "fallback_reason": reason, "items": items,
            "ranker_version": FALLBACK_VERSION}
