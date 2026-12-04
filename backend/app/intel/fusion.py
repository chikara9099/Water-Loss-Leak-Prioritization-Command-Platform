# Fusion policy: combines R1 temporal, R2 hydraulic and R3 reports for one DMA.
# Gives likelihood (is something physical wrong?), confidence (how much to trust
# that), the rules that fired, review_required and the safe next step.

POLICY_VERSION = "fusion-1.1"

# how strongly each role alone can raise suspicion.
# reports alone can never go above 0.40: a viral post is not the truth.
WEIGHTS = {"temporal": 0.85, "hydraulic": 0.50, "reports": 0.40}

HIGH = 0.70
MEDIUM = 0.45
CONFLICT_CAP = 0.55
STALE_CAP = 0.60
GENERATED_CAP = 0.85
UNSUPPORTED_WO_CAP = 0.40     # F7: low band
MISSING_ROLE_FACTOR = 0.7
CONFLICT_FACTOR = 0.75

ACTION_LADDER = ["monitor", "data_billing_review", "call_back_reporters",
                 "pressure_survey", "acoustic_survey_verify"]


def clip(x, low=0.0, high=1.0):
    return max(low, min(high, x))


def band_of(conf):
    if conf >= HIGH:
        return "high"
    if conf >= MEDIUM:
        return "medium"
    return "low"


def role_scores(temporal, hydraulic, reports, disabled):
    # which roles can be used for this DMA, and their scores
    available = {
        "temporal": "temporal" not in disabled and temporal is not None and not temporal.get("error"),
        "hydraulic": "hydraulic" not in disabled and hydraulic is not None and hydraulic.get("available", False),
        "reports": "reports" not in disabled and reports is not None,
    }
    scores = {
        "temporal": temporal["score"] if available["temporal"] else 0.0,
        "hydraulic": hydraulic["score"] if available["hydraulic"] else 0.0,
        "reports": reports["score"] if available["reports"] else 0.0,
    }
    return available, scores


def role_confidence(temporal, hydraulic, reports, available):
    conf = {}
    if available["temporal"]:
        c = min(1.0, temporal["history_days"] / 28.0)
        flags = temporal.get("flags", [])
        if "stale" in flags:
            c *= 0.6
        if "estimated" in flags:
            c *= 0.8
        if temporal.get("night_flow_only"):
            c *= 0.7
        if temporal.get("small_effect"):
            c *= 0.8
        conf["temporal"] = round(c, 3)
    if available["hydraulic"]:
        conf["hydraulic"] = hydraulic["freshness"]
    if available["reports"]:
        conf["reports"] = round(1 - 0.5 * reports["social_share"], 3)
    return conf


def fuse_dma(dma_id, temporal, hydraulic, reports, disabled=()):
    available, scores = role_scores(temporal, hydraulic, reports, disabled)
    used = [r for r in WEIGHTS if available[r]]
    missing = [r for r in WEIGHTS if not available[r]]

    rules = []
    conflicts = []
    caveats = []
    humans_decide = ["Confirm any crew dispatch: the system only suggests"]

    pattern = temporal.get("pattern", "unknown") if temporal else "unknown"
    flags = temporal.get("flags", []) if temporal else []
    pressure = hydraulic["pressure_score"] if hydraulic and available["hydraulic"] else 0.0

    # F2: billing artifact, data issue not a leak
    billing = available["temporal"] and pattern == "billing_artifact"
    if billing:
        scores["temporal"] = 0.0
        rules.append("F2")
        conflicts.append("Consumption jumped but inflow did not: suspected billing data issue, not physical loss")
        humans_decide.append("Check the billing batch with the metering team")

    # F1: many reports, but meters and pressure are quiet
    report_driven = (available["reports"] and scores["reports"] > 0.5
                     and scores["temporal"] < 0.2 and pressure < 0.3 and not billing)
    if report_driven:
        rules.append("F1")
        conflicts.append("Reports are high but night flow, loss and pressure look normal: verify before sending a crew")
        humans_decide.append("Decide if the reports point to a real supply problem after call-backs")

    # F7: a suspected-leak work order with no metric or pressure evidence (contract C09):
    # verification first, low confidence, never escalated. Work-order age is not leak evidence.
    unsupported_wo = None
    if hydraulic and available["hydraulic"] and not billing:
        for wo in hydraulic.get("open_work_orders", []):
            if wo["type"] == "suspected_leak":
                unsupported_wo = wo["wo_id"]
                break
    if unsupported_wo and scores["temporal"] < 0.2 and pressure < 0.3:
        rules.append("F7")
        conflicts.append("%s is a suspected leak, but night flow, loss and pressure show no sign of it: verify first"
                         % unsupported_wo)
        humans_decide.append("Verify %s in the field before any repair is planned" % unsupported_wo)
    else:
        unsupported_wo = None

    # F3: leak and demand surge at the same time
    if pattern == "leak+demand":
        rules.append("F3")

    # F4: stale feed
    stale = False
    if hydraulic and hydraulic.get("feed_status") == "stale":
        stale = True
        rules.append("F4")
        caveats.append("Pressure feed stale since %s (%dh%02dm): pressure factor frozen at that time"
                       % (hydraulic["last_live_at"], hydraulic["stale_minutes"] // 60, hydraulic["stale_minutes"] % 60))
    if "stale" in flags:
        stale = True
        caveats.append("Metric readings flagged stale since %s: showing last known values from %s"
                       % (temporal.get("overlay_ts") or "?", temporal.get("obs_ts")))
    if "estimated" in flags:
        caveats.append("Some readings are estimated")

    # F5: offline feed or a role that is down
    offline = hydraulic is not None and hydraulic.get("feed_status") == "offline"
    if missing:
        rules.append("F5")
        for r in missing:
            if r == "hydraulic" and offline:
                caveats.append("Pressure feed offline since %s: hydraulic role left out" % hydraulic.get("last_live_at"))
            else:
                caveats.append("%s role unavailable: ranked on the remaining roles" % r)

    # F6: all roles agree
    if all(available.values()) and all(scores[r] >= 0.3 for r in WEIGHTS):
        rules.append("F6")

    if temporal and temporal.get("night_flow_only"):
        caveats.append("Inflow missing: judged on night flow only")

    # likelihood: each role can raise suspicion alone, agreement raises it more
    keep = 1.0
    for r in used:
        keep *= 1 - WEIGHTS[r] * scores[r]
    likelihood = 1 - keep

    # confidence: roles that drive the result also drive the trust in it
    rconf = role_confidence(temporal, hydraulic, reports, available)
    top = 0.0
    bottom = 0.0
    for r in used:
        w = WEIGHTS[r] * scores[r] + 0.05
        top += w * rconf[r]
        bottom += w
    confidence = top / bottom if bottom > 0 else 0.0

    if missing:
        confidence *= MISSING_ROLE_FACTOR
    if conflicts:
        confidence *= CONFLICT_FACTOR ** len(conflicts)
        confidence = min(confidence, CONFLICT_CAP)
    if stale or offline:
        confidence = min(confidence, STALE_CAP)
    if temporal and temporal.get("generated_share", 0) > 0.5:
        confidence = min(confidence, GENERATED_CAP)
        caveats.append("Baseline is mostly generated history (%d of %d days)"
                       % (round(temporal["generated_share"] * temporal["history_days"]), temporal["history_days"]))

    if unsupported_wo:
        confidence = min(confidence, UNSUPPORTED_WO_CAP)

    band = band_of(confidence)
    review = band == "low" or bool(conflicts) or stale or offline or bool(missing)
    mode = "verify_first" if review else "assign_after_review"

    next_step, alternatives = choose_action(likelihood, scores, pattern, billing, report_driven, pressure)
    if next_step == "acoustic_survey_verify":
        humans_decide.append("Excavation only after the acoustic survey confirms a leak")
    if review:
        humans_decide.append("Review the evidence before assigning: confidence is %s" % band)

    return {
        "dma_id": dma_id,
        "policy_version": POLICY_VERSION,
        "likelihood": round(likelihood, 3),
        "confidence": round(confidence, 3),
        "confidence_band": band,
        "review_required": review,
        "role_scores": {r: round(scores[r], 3) for r in WEIGHTS},
        "role_confidence": rconf,
        "roles_used": used,
        "roles_missing": missing,
        "rules_fired": rules,
        "conflicts": conflicts,
        "caveats": caveats,
        "patterns": patterns_of(temporal, hydraulic, reports, available, stale),
        "active_patterns": active_patterns_of(temporal, billing, report_driven),
        "hypotheses": hypotheses_of(temporal, scores, billing, report_driven),
        "narrative": narrative_of(temporal) if pattern == "leak+demand" else None,
        "next_step": next_step,
        "alternatives": alternatives,
        "mode": mode,
        "auto_dispatch": False,
        "unsupported_work_order": unsupported_wo,
        "humans_decide": humans_decide,
        "as_of": hydraulic["as_of"] if hydraulic and stale else None,
    }


def choose_action(likelihood, scores, pattern, billing, report_driven, pressure):
    if billing:
        return "data_billing_review", ["monitor"]
    if report_driven:
        return "call_back_reporters", ["pressure_survey", "monitor"]
    if likelihood >= 0.5 and "leak" in pattern:
        return "acoustic_survey_verify", ["pressure_survey", "monitor"]
    if likelihood >= 0.5 and pressure >= 0.3:
        return "pressure_survey", ["acoustic_survey_verify", "monitor"]
    if likelihood >= 0.2:
        return "pressure_survey", ["monitor"]
    return "monitor", []


def patterns_of(temporal, hydraulic, reports, available, stale):
    out = []
    pattern = temporal.get("pattern") if temporal else None
    if pattern in ("leak", "leak+demand"):
        out += ["night_flow_uplift", "loss_widening"]
    elif pattern in ("night_flow_uplift", "loss_widening"):
        out.append(pattern)
    if pattern == "billing_artifact":
        out.append("billing_artifact")
    if pattern in ("demand_surge", "leak+demand"):
        out.append("demand_surge")
    if available["reports"] and reports["distinct_count"] >= 2:
        out.append("report_cluster")
    if available["hydraulic"] and hydraulic["pressure_score"] >= 0.3:
        out.append("pressure_event")
    if stale:
        out.append("stale_data")
    return out


def active_patterns_of(temporal, billing, report_driven):
    # every cause that is active on the day, in the label names of the data note
    # (more than one can be active, contract C08)
    out = []
    pattern = temporal.get("pattern", "") if temporal else ""
    if pattern in ("leak", "leak+demand", "night_flow_uplift"):
        out.append("physical_leak")
    if pattern in ("demand_surge", "leak+demand"):
        out.append("heat_demand_surge")
    if billing:
        out.append("billing_batch_artifact")
    if report_driven:
        out.append("unverified_complaints")
    return out


def hypotheses_of(temporal, scores, billing, report_driven):
    pattern = temporal.get("pattern", "") if temporal else ""
    demand = 0.0
    if "demand" in pattern:
        demand = clip(temporal["consumption_pct"] / 15.0)
    items = [
        {"cause": "physical_loss", "score": round(scores["temporal"], 2)},
        {"cause": "demand_surge", "score": round(demand, 2)},
        {"cause": "data_artifact", "score": 1.0 if billing else 0.0},
        {"cause": "unverified_complaints", "score": round(scores["reports"], 2) if report_driven else 0.0},
    ]
    return sorted(items, key=lambda h: -h["score"])


def narrative_of(t):
    text = ("Two causes: suspected physical loss of about %.0f kL/day above baseline "
            "(night flow %+.0f%%), plus higher demand (consumption %+.0f%%)."
            % (t["excess_loss_kl_day"], t["night_flow_pct"], t["consumption_pct"]))
    dc = t.get("day_change")
    if dc and dc["demand_part"] > 20 and abs(dc["loss_part"]) < 10:
        text += (" Since yesterday demand rose %+.0f kL while loss moved only %+.0f kL: "
                 "the new rise is demand, the leak is unchanged." % (dc["demand_part"], dc["loss_part"]))
    return text
