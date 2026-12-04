# Fusion policy: combines R1 temporal, R2 hydraulic and R3 reports for one DMA.
# Gives likelihood (is something physical wrong?), confidence (how much to trust
# that), the rules that fired, review_required and the safe next step.
#
# fusion-1.2 (docs/EXPERIMENT_EXPLAINER.md section 8, experiments/fusion_policy/):
#  * confidence = min(data_quality, evidence certainty). data_quality is the old confidence
#    (history, stale, estimated, conflicts, missing roles); evidence certainty comes from a
#    calibrated P(leak | likelihood). The old number alone did not separate right from wrong
#    field calls (ROC-AUC 0.47 on unseen seeds).
#  * acoustic crew from likelihood 0.30 when R1 says leak (was 0.50)
#  * F8: billing batch, but night flow (which billing cannot move) is up: pressure survey

from app.intel.temporal import MIN_NIGHT_FLOW_PCT, Z_LIMIT

POLICY_VERSION = "fusion-1.2"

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

# acoustic crew when R1 says leak and likelihood reaches this (tuned on seeds 1001-1030:
# leak days given an acoustic crew 0.24 -> 0.66, acoustic precision 0.998 -> 0.988)
ACOUSTIC_MIN_LIKELIHOOD = 0.30

# P(leak | likelihood): isotonic fit on seeds 1001-1030, every DMA-day
# (experiments/fusion_policy/results/confidence_calibration.json). Linear between knots.
CALIBRATION_X = [0.0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.7, 0.8, 0.9, 1.0]
CALIBRATION_P = [0.009, 0.125, 0.271, 0.503, 0.553, 0.553, 0.619, 0.89, 0.937, 0.994, 0.997, 0.999,
                 0.999, 0.999, 0.999, 1.0, 1.0]
CALIBRATION_VERSION = "isotonic-seeds1001-1030"


def p_leak(likelihood):
    x = clip(likelihood)
    for i in range(1, len(CALIBRATION_X)):
        if x <= CALIBRATION_X[i]:
            x0, x1 = CALIBRATION_X[i - 1], CALIBRATION_X[i]
            p0, p1 = CALIBRATION_P[i - 1], CALIBRATION_P[i]
            return p0 + (p1 - p0) * (x - x0) / (x1 - x0)
    return CALIBRATION_P[-1]


def night_flow_up(temporal):
    # R1's own test for "night flow is up" (temporal.py nf_up). A billing batch moves metered
    # consumption, never night flow, so this still means something on a billing day.
    z = (temporal.get("z") or {}).get("night_flow")
    pct = temporal.get("night_flow_pct")
    return z is not None and pct is not None and z >= Z_LIMIT and pct >= MIN_NIGHT_FLOW_PCT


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

    # F8: billing batch, but night flow is up as well. Billing only moves metered consumption,
    # so a leak can hide behind the artifact: check pressure instead of only reviewing data.
    # (on unseen seeds, 87% of such days were real leaks)
    billing_leak = billing and night_flow_up(temporal)
    if billing_leak:
        rules.append("F8")
        conflicts.append("Billing batch on this day, but night flow is %+.0f%% above baseline, which billing "
                         "cannot cause: a leak may be hidden behind the data issue" % temporal["night_flow_pct"])
        humans_decide.append("Decide if the night-flow rise is a leak once the billing batch is checked")

    # F1: many reports, but meters and pressure are quiet
    report_driven = (available["reports"] and scores["reports"] > 0.5
                     and scores["temporal"] < 0.2 and pressure < 0.3 and not billing)
    if report_driven:
        rules.append("F1")
        # reports often arrive before a leak shows in the meters, so this is "not confirmed yet",
        # not "false": on unseen seeds most F1 days were early real leaks
        conflicts.append("Reports are high but night flow, loss and pressure do not show it yet: "
                         "verify before sending a crew")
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
        if hydraulic.get("stale_minutes") is not None:
            caveats.append("Pressure feed stale since %s (%dh%02dm): pressure factor frozen at that time"
                           % (hydraulic["last_live_at"], hydraulic["stale_minutes"] // 60, hydraulic["stale_minutes"] % 60))
        else:
            # status came from a pressure event, which carries no last-live time
            caveats.append("Pressure feed reported stale (last live time unknown): pressure factor may be out of date")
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

    # everything above is about the DATA (history, freshness, conflicts, missing roles).
    # The evidence itself can still be ambiguous: certainty = how far the calibrated P(leak)
    # is from a coin flip, in either direction. The final confidence is the lower of the two.
    data_quality = confidence
    p = p_leak(likelihood)
    certainty = max(p, 1 - p)
    confidence = min(data_quality, certainty)

    band = band_of(confidence)
    review = band == "low" or bool(conflicts) or stale or offline or bool(missing)
    mode = "verify_first" if review else "assign_after_review"

    next_step, alternatives = choose_action(likelihood, scores, pattern, billing, report_driven, pressure,
                                            billing_leak)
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
        "data_quality": round(data_quality, 3),
        "evidence_certainty": round(certainty, 3),
        "p_leak": round(p, 3),
        "calibration_version": CALIBRATION_VERSION,
        "review_required": review,
        "role_scores": {r: round(scores[r], 3) for r in WEIGHTS},
        "role_confidence": rconf,
        "roles_used": used,
        "roles_missing": missing,
        "rules_fired": rules,
        "conflicts": conflicts,
        "caveats": caveats,
        "patterns": patterns_of(temporal, hydraulic, reports, available, stale),
        "active_patterns": active_patterns_of(temporal, billing, report_driven, billing_leak),
        "hypotheses": hypotheses_of(temporal, scores, billing, report_driven, billing_leak),
        "narrative": narrative_of(temporal) if pattern == "leak+demand" else None,
        "next_step": next_step,
        "alternatives": alternatives,
        "mode": mode,
        "auto_dispatch": False,
        "unsupported_work_order": unsupported_wo,
        "humans_decide": humans_decide,
        "as_of": hydraulic["as_of"] if hydraulic and stale else None,
    }


def choose_action(likelihood, scores, pattern, billing, report_driven, pressure, billing_leak=False):
    if billing_leak:
        return "pressure_survey", ["data_billing_review", "monitor"]
    if billing:
        return "data_billing_review", ["monitor"]
    if report_driven:
        return "call_back_reporters", ["pressure_survey", "monitor"]
    if likelihood >= ACOUSTIC_MIN_LIKELIHOOD and "leak" in pattern:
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


def active_patterns_of(temporal, billing, report_driven, billing_leak=False):
    # every cause that is active on the day, in the label names of the data note
    # (more than one can be active, contract C08)
    out = []
    pattern = temporal.get("pattern", "") if temporal else ""
    if pattern in ("leak", "leak+demand", "night_flow_uplift") or billing_leak:
        out.append("physical_leak")
    if pattern in ("demand_surge", "leak+demand"):
        out.append("heat_demand_surge")
    if billing:
        out.append("billing_batch_artifact")
    if report_driven:
        out.append("unverified_complaints")
    return out


def hypotheses_of(temporal, scores, billing, report_driven, billing_leak=False):
    pattern = temporal.get("pattern", "") if temporal else ""
    demand = 0.0
    if "demand" in pattern:
        demand = clip(temporal["consumption_pct"] / 15.0)
    physical = scores["temporal"]
    if billing_leak:
        # F2 zeroed the temporal score; night flow alone still points at physical loss
        physical = clip(temporal["night_flow_pct"] / 20.0)
    items = [
        {"cause": "physical_loss", "score": round(physical, 2)},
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


# ---------------------------------------------------------------- F9: advisory model check
# The explainer model (app/intel/explainer_model.py, LightGBM per cause) never decides anything.
# When it clearly disagrees with the rules about a cause, that is shown as a conflict and the
# item goes to review. On unseen seeds, when they disagreed this clearly the model was right
# 94-99.7% of the time (docs/EXPERIMENT_EXPLAINER.md §7). The next step is never changed.
MODEL_STRONG = 0.90          # model sees a cause the rules do not
MODEL_WEAK = 0.10            # rules name a cause the model does not
# heat never sends a crew, and it is where rules and model disagree most (4-7% of DMA-days):
# shown as a note, no forced review
MODEL_REVIEW_CAUSES = ("physical_leak", "billing_batch_artifact", "unverified_complaints")
CAUSE_WORDS = {"physical_leak": "a physical leak", "billing_batch_artifact": "a billing data issue",
               "heat_demand_surge": "a demand surge", "unverified_complaints": "unconfirmed complaints"}


def apply_model_check(f, check):
    """Add the advisory model check to one fusion output (in place). Returns f."""
    f["model_check"] = check
    f["model_notes"] = []
    if not check or not check.get("available"):
        return f
    rule_causes = set(f["active_patterns"])
    review_msgs = []
    for cause, v in check["causes"].items():
        if v["p"] >= MODEL_STRONG and cause not in rule_causes:
            why = ", ".join(e["label"] for e in check["evidence"].get(cause, []))
            msg = ("Model check (advisory) sees %s at p %.2f, which the rules do not name%s"
                   % (CAUSE_WORDS[cause], v["p"], (": driven by " + why) if why else ""))
        elif v["p"] <= MODEL_WEAK and cause in rule_causes and cause != "heat_demand_surge":
            # (the model learned heat as a city-wide surge, so it cannot rule out a local one)
            msg = ("Rules name %s, but the model check (advisory) gives it only p %.2f"
                   % (CAUSE_WORDS[cause], v["p"]))
        else:
            continue
        if cause in MODEL_REVIEW_CAUSES:
            review_msgs.append(msg)
        else:
            f["model_notes"].append(msg)
    if review_msgs:
        f["rules_fired"].append("F9")
        f["conflicts"].extend(review_msgs)
        f["humans_decide"].append("Decide between the rules and the model check before acting")
        # same treatment as any other conflict
        f["data_quality"] = round(min(f["data_quality"] * CONFLICT_FACTOR, CONFLICT_CAP), 3)
        f["confidence"] = round(min(f["data_quality"], f["evidence_certainty"]), 3)
        f["confidence_band"] = band_of(f["confidence"])
        if not f["review_required"]:
            f["review_required"] = True
            f["mode"] = "verify_first"
            f["humans_decide"].append("Review the evidence before assigning: confidence is %s" % f["confidence_band"])
    return f
