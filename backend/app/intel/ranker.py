# R4: Impact ranker + crew limit.
# Turns the fused result of every DMA into one ranked queue:
#   priority   = likelihood x (0.4 + 0.6 x consequence) + 0.1 x urgency
#   rank_score = priority x (0.6 + 0.4 x confidence)
# then suggests crews for the top items, inside each crew's job limit.
import math
from datetime import datetime, timezone

from app.intel.fusion import WEIGHTS
from app.intel.explain import explain_item

RANKER_VERSION = "ranker-1.2"

SITE_WEIGHT = {"hospital": 1.0, "clinic": 0.8, "school": 0.6, "other": 0.3}
# given sites count fully. OSM sites are only placed near the DMA centroid,
# so they count less, and many of them cannot fill the factor alone.
GIVEN_ASSIGNMENTS = ["given"]
APPROX_SITE_SHARE = 0.5
EXTRA_GIVEN_SITE = 0.1
EXTRA_APPROX_SITE = 0.01
MAX_APPROX_EXTRA = 0.15
CONSEQUENCE_WEIGHTS = {"critical_sites": 0.4, "loss_volume": 0.4, "population": 0.2}
FULL_LOSS_SHARE = 0.20     # extra loss of 20% of normal inflow = full loss_volume
SLA_WINDOW_HOURS = 120.0
URGENCY_WEIGHT = 0.1

# which crew type can do which next step. call-backs need no field crew.
CREW_FOR_STEP = {
    "acoustic_survey_verify": "acoustic_survey",
    "pressure_survey": "pressure_survey",
    "data_billing_review": "meter_audit",
}
MIN_LIKELIHOOD_FOR_CREW = 0.2


def parse_ts(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def clip(x, low=0.0, high=1.0):
    return max(low, min(high, x))


def site_is_given(site):
    return site.get("dma_assignment", "given") in GIVEN_ASSIGNMENTS


def site_factor(dma_id, sites):
    weights = []
    for s in sites:
        if s["dma_id"] != dma_id:
            continue
        w = SITE_WEIGHT.get(s["site_type"], 0.3)
        if site_is_given(s):
            weights.append((w, EXTRA_GIVEN_SITE))
        else:
            weights.append((w * APPROX_SITE_SHARE, EXTRA_APPROX_SITE))
    if not weights:
        return 0.0
    weights.sort(reverse=True)
    given_extra = sum(extra for w, extra in weights[1:] if extra == EXTRA_GIVEN_SITE)
    approx_extra = sum(extra for w, extra in weights[1:] if extra == EXTRA_APPROX_SITE)
    return clip(weights[0][0] + given_extra + min(approx_extra, MAX_APPROX_EXTRA))


def loss_volume_factor(temporal):
    excess = temporal.get("excess_loss_kl_day")
    inflow = temporal.get("baseline", {}).get("inflow_kl")
    if excess is None or not inflow or excess <= 0:
        return 0.0
    return clip(excess / inflow / FULL_LOSS_SHARE)


def urgency_factor(hydraulic):
    best = 0.0
    for wo in hydraulic.get("open_work_orders", []):
        sla = wo.get("sla_hours_remaining")
        if sla is None:
            continue
        best = max(best, clip(1 - sla / SLA_WINDOW_HOURS))
    return best


def role_contributions(fusion):
    # share of the likelihood that came from each role
    parts = {}
    for role in WEIGHTS:
        s = fusion["role_scores"][role] if role in fusion["roles_used"] else 0.0
        parts[role] = -math.log(max(1e-9, 1 - WEIGHTS[role] * s))
    total = sum(parts.values())
    if total == 0:
        return {r: 0.0 for r in parts}
    return {r: round(v / total, 3) for r, v in parts.items()}


def score_item(dma_id, roles, master, sites, max_pop):
    t = roles["temporal"]
    h = roles["hydraulic"]
    r = roles["reports"]
    f = roles["fusion"]

    sites_f = site_factor(dma_id, sites)
    loss_f = loss_volume_factor(t)
    pop = master[dma_id].get("population_est") or 0
    pop_f = pop / max_pop if max_pop else 0.0
    consequence = (CONSEQUENCE_WEIGHTS["critical_sites"] * sites_f
                   + CONSEQUENCE_WEIGHTS["loss_volume"] * loss_f
                   + CONSEQUENCE_WEIGHTS["population"] * pop_f)
    urgency = urgency_factor(h)

    likelihood = f["likelihood"]
    # urgency only counts fully when there is some real suspicion
    urgency_part = URGENCY_WEIGHT * urgency * (1.0 if likelihood > 0.05 else 0.3)
    priority = likelihood * (0.4 + 0.6 * consequence) + urgency_part
    rank_score = priority * (0.6 + 0.4 * f["confidence"])

    evidence = []
    evidence += t.get("evidence", [])[:3]
    evidence += h.get("evidence", [])
    if r.get("raw_count"):
        evidence.append(r["evidence"][0])
        # source mix matters for trust: mostly social media means verify before acting
        evidence.append("%.0f%% of reports from social media (%d of %d)"
                        % (100 * r.get("social_share", 0), round(r.get("social_share", 0) * r["raw_count"]),
                           r["raw_count"]))

    given = [s["name"] + " (" + s["site_type"] + ")" for s in sites if s["dma_id"] == dma_id and site_is_given(s)]
    nearby = [s for s in sites if s["dma_id"] == dma_id and not site_is_given(s)]
    if given or nearby:
        line = "critical sites in DMA: " + (", ".join(given) if given else "none listed")
        if nearby:
            hospitals = sum(1 for s in nearby if s["site_type"] == "hospital")
            line += "; plus %d mapped facilities near the centroid (%d hospitals, OSM, approximate)" % (len(nearby), hospitals)
        evidence.append(line)

    return {
        "dma_id": dma_id,
        "name": master[dma_id]["name"],
        "rank_score": round(rank_score, 3),
        "priority": round(priority, 3),
        "likelihood": likelihood,
        "consequence": round(consequence, 3),
        "urgency": round(urgency, 3),
        "confidence": f["confidence"],
        "confidence_band": f["confidence_band"],
        # fusion-1.2: the two parts of the confidence (data vs evidence) and the calibrated P(leak)
        "data_quality": f.get("data_quality"),
        "evidence_certainty": f.get("evidence_certainty"),
        "p_leak": f.get("p_leak"),
        "review_required": f["review_required"],
        "factors": {
            "temporal": f["role_scores"]["temporal"],
            "hydraulic": f["role_scores"]["hydraulic"],
            "reports": f["role_scores"]["reports"],
            "critical_sites": round(sites_f, 3),
            "loss_volume": round(loss_f, 3),
            "population": round(pop_f, 3),
            "urgency": round(urgency, 3),
        },
        "role_contributions": role_contributions(f),
        "role_confidence": f["role_confidence"],
        "patterns": f["patterns"],
        "hypotheses": f["hypotheses"],
        "narrative": f["narrative"],
        "nrw_band_kl_day": t.get("nrw_band_kl_day"),
        "evidence": evidence,
        "conflicts": f["conflicts"],
        "caveats": f["caveats"],
        "rules_fired": f["rules_fired"],
        "active_patterns": f["active_patterns"],
        "next_step": f["next_step"],
        "alternatives": f["alternatives"],
        "mode": f["mode"],
        "auto_dispatch": False,
        "unsupported_work_order": f["unsupported_work_order"],
        "humans_decide": f["humans_decide"],
        # advisory LightGBM check per cause + per-item TreeSHAP evidence (never decides the step)
        "model_check": f.get("model_check"),
        "model_notes": f.get("model_notes", []),
        "roles_used": f["roles_used"],
        "roles_missing": f["roles_missing"],
        "as_of": f["as_of"],
        "suggested_crew": None,
        "crew_note": None,
        "policy_version": f["policy_version"],
        "model_version": t.get("version"),
        "ranker_version": RANKER_VERSION,
    }


def crews_on_shift(crews, now):
    out = []
    for c in crews:
        if c["status"] != "available":
            continue
        if parse_ts(c["shift_start"]) <= now < parse_ts(c["shift_end"]):
            out.append({"crew": c, "slots": c["max_jobs_per_shift"]})
    return out


def assign_crews(queue, crews, now_ts):
    # walk down the ranked list and give each item the first free crew of the right type.
    # these are suggestions only: a human confirms every dispatch.
    now = parse_ts(now_ts)
    free = crews_on_shift(crews, now)
    for item in queue:
        crew_type = CREW_FOR_STEP.get(item["next_step"])
        if crew_type is None:
            if item["next_step"] == "call_back_reporters":
                item["crew_note"] = "call centre verification, no field crew needed"
            continue
        if item["likelihood"] < MIN_LIKELIHOOD_FOR_CREW:
            continue
        picked = None
        for f in free:
            if f["crew"]["crew_type"] == crew_type and f["slots"] > 0:
                picked = f
                break
        if picked is None:
            item["crew_note"] = "no %s crew free on shift now: carry to next shift" % crew_type
            continue
        picked["slots"] -= 1
        item["suggested_crew"] = picked["crew"]["crew_id"]
        note = "suggested %s (%s), %d slot(s) left after this" % (
            picked["crew"]["crew_id"], picked["crew"]["crew_name"], picked["slots"])
        if item["review_required"]:
            note += ". Review the evidence before dispatch"
        item["crew_note"] = note
    return queue


def build_queue(run_output, state):
    master = state["master"]
    sites = state["critical_sites"]
    max_pop = max((m.get("population_est") or 0) for m in master.values())

    items = []
    for dma_id, roles in run_output["dmas"].items():
        items.append(score_item(dma_id, roles, master, sites, max_pop))

    items.sort(key=lambda x: (-x["rank_score"], x["dma_id"]))
    for i, item in enumerate(items, 1):
        item["rank"] = i

    assign_crews(items, state["crews"], run_output["now"])

    for item in items:
        text = explain_item(item, run_output["dmas"][item["dma_id"]], state["gazetteer"], run_output["now"])
        item.update(text)

    return {
        "now": run_output["now"],
        "global_ingest_status": run_output["global_ingest_status"],
        "reports_needing_review": run_output["reports_needing_review"],
        "ranker_version": RANKER_VERSION,
        "items": items,
    }
