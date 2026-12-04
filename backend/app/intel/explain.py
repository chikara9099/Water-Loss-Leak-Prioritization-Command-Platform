# Explanation: English and Bangla alert text for one queue item.
# Templates only. Every number comes from a stored field, and the field is listed
# in "cited_fields" so the UI can show where each number came from.
import math
from datetime import datetime, timezone

EXPLAIN_VERSION = "explain-1.0"

BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
RECENT_HOURS = 12   # the alert talks only about reports from the last 12 hours

STEP_EN = {
    "acoustic_survey_verify": "Acoustic crew - verify before excavation",
    "pressure_survey": "Pressure survey in the area",
    "call_back_reporters": "Call back reporters to confirm before sending a crew",
    "data_billing_review": "Check meter and billing data - not a field job",
    "monitor": "Keep monitoring",
}
STEP_BN = {
    "acoustic_survey_verify": "শব্দ শনাক্তকারী যন্ত্র দিয়ে পাইপে লিক আছে কি না যাচাই করতে মাঠে দল পাঠানো",
    "pressure_survey": "এলাকায় পানির চাপ মেপে দেখা",
    "call_back_reporters": "অভিযোগকারীদের সাথে যোগাযোগ করে সমস্যা নিশ্চিত করা",
    "data_billing_review": "মিটার ও বিলিং তথ্য যাচাই করা",
    "monitor": "পর্যবেক্ষণ চালিয়ে যাওয়া",
}
SYMPTOM_BN = {
    "low_pressure": "পানির চাপ কম থাকার",
    "no_water": "পানি না আসার",
    "visible_leak": "পাইপ লিকের",
    "dirty_water": "ময়লা পানির",
    "ambiguous": "পানি সংক্রান্ত",
    "unclear": "পানি সংক্রান্ত",
}
SYMPTOM_EN = {
    "low_pressure": "low pressure",
    "no_water": "no water",
    "visible_leak": "visible leak",
    "dirty_water": "dirty water",
    "ambiguous": "unclear water",
    "unclear": "unclear water",
}
BAND_BN = {"high": "উচ্চ", "medium": "মাঝারি", "low": "কম"}

PATTERN_EN = {
    "night_flow_uplift": "night-flow uplift",
    "loss_widening": "loss widening",
    "billing_artifact": "suspected billing data issue",
    "demand_surge": "demand surge",
    "report_cluster": "report cluster",
    "pressure_event": "pressure event",
    "stale_data": "stale data",
}


def parse_ts(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def bn_num(value):
    return str(value).translate(BN_DIGITS)


def bangla_landmark(dma_id, gazetteer):
    # first alias written in Bangla script
    for g in gazetteer:
        if g["dma_id"] != dma_id:
            continue
        for a in g["aliases"]:
            if any("ঀ" <= ch <= "৿" for ch in a):
                return a
    return dma_id


def recent_reports(reports, now_ts):
    # messages from the last RECENT_HOURS, with raw count, distinct count, hours and main symptom
    now = parse_ts(now_ts)
    recent = []
    for m in reports.get("messages", []):
        age = (now - parse_ts(m["first_ts"])).total_seconds() / 3600
        if age <= RECENT_HOURS:
            recent.append(m)
    if not recent:
        return None
    first = min(m["first_ts"] for m in recent)
    hours = max(1, int(math.ceil((now - parse_ts(first)).total_seconds() / 3600)))
    # main symptom counted by copies, so a repeated message counts for what people say most
    counts = {}
    for m in recent:
        if m["symptom"] in ("ambiguous", "unclear"):
            continue
        counts[m["symptom"]] = counts.get(m["symptom"], 0) + m["copies"]
    main = max(counts, key=counts.get) if counts else "unclear"
    return {
        "raw": sum(m["copies"] for m in recent),
        "distinct": len(recent),
        "hours": hours,
        "symptom": main,
    }


def plural(n, word):
    return "%d %s" % (n, word if n == 1 else word + "s")


MODEL_CAUSE_EN = {"physical_leak": "physical leak", "billing_batch_artifact": "billing data issue",
                  "heat_demand_surge": "demand surge", "unverified_complaints": "unconfirmed complaints"}


def model_check_line(check):
    # advisory LightGBM check: flagged causes with p, and the top TreeSHAP fields behind each
    if not check:
        return None
    if not check.get("available"):
        return "Model check: unavailable, rules only (%s)" % check.get("reason", "")
    parts = []
    for cause, v in check["causes"].items():
        if not v["flagged"]:
            continue
        why = ", ".join(e["label"] for e in check["evidence"].get(cause, []))
        parts.append("%s p %.2f%s" % (MODEL_CAUSE_EN[cause], v["p"], (" (driven by " + why + ")") if why else ""))
    return "Model check (advisory, %s): %s" % (check["version"], "; ".join(parts) if parts else "no cause flagged")


def explain_item(item, roles, gazetteer, now_ts):
    t = roles["temporal"]
    h = roles["hydraulic"]
    r = roles["reports"]
    f = roles["fusion"]
    cited = {}

    # ---------- English ----------
    en = []
    en.append("PRIORITY CASE: %s | Rank #%d" % (item["dma_id"], item["rank"]))
    pattern_names = [PATTERN_EN.get(p, p) for p in item["patterns"]] or ["no unusual pattern"]
    en.append("Pattern: " + " + ".join(pattern_names))

    ev = []
    if t.get("pattern") in ("leak", "leak+demand", "night_flow_uplift"):
        ev.append("night flow %+.0f%% vs %dd baseline" % (t["night_flow_pct"], t["history_days"]))
        cited["night_flow_pct"] = "temporal.night_flow_pct"
        cited["history_days"] = "temporal.history_days"
    if t.get("pattern") == "billing_artifact":
        ev.append("consumption %+.0f%% with inflow flat" % t["consumption_pct"])
        cited["consumption_pct"] = "temporal.consumption_pct"
    rec = recent_reports(r, now_ts)
    if rec:
        ev.append("%s (%d raw) in %dh, mostly %s" % (plural(rec["distinct"], "distinct report"), rec["raw"],
                                                     rec["hours"], SYMPTOM_EN.get(rec["symptom"], "water")))
        cited["distinct_reports"] = "reports.messages[first_ts within %dh]" % RECENT_HOURS
        cited["raw_reports"] = "reports.messages[].copies"
        if r.get("social_share", 0) >= 0.5:
            ev.append("%.0f%% of reports from social media" % (100 * r["social_share"]))
            cited["social_share"] = "reports.social_share"
    for wo in h.get("open_work_orders", []):
        ev.append("%s open %.0fd" % (wo["wo_id"], wo["age_days"]))
        cited[wo["wo_id"]] = "hydraulic.open_work_orders.age_days"
    if ev:
        en.append("Evidence: " + "; ".join(ev))

    impact = []
    if item.get("nrw_band_kl_day"):
        lo, hi = item["nrw_band_kl_day"]
        impact.append("NRW band %d-%d kL/day" % (lo, hi))
        cited["nrw_band_kl_day"] = "temporal.nrw_band_kl_day"
    if item["factors"]["critical_sites"] > 0:
        impact.append("critical site in DMA")
    if impact:
        en.append("Impact: " + "; ".join(impact))

    if f.get("narrative"):
        en.append("Causes: " + f["narrative"])
    for c in f["conflicts"]:
        en.append("Signals disagree: " + c)

    en.append("Next step: " + STEP_EN.get(item["next_step"], item["next_step"]))
    en.append("Confidence: %s (%.2f)%s" % (item["confidence_band"], item["confidence"],
                                          ", review required" if item["review_required"] else ""))
    for c in f["caveats"]:
        en.append("Caveat: " + c)
    model_line = model_check_line(f.get("model_check"))
    if model_line:
        en.append(model_line)
        cited["model_check"] = "explainer.causes[].p, explainer.evidence"
    for note in f.get("model_notes", []):
        en.append("Model note: " + note)

    # ---------- Bangla ----------
    bn = []
    landmark = bangla_landmark(item["dma_id"], gazetteer)
    if rec:
        bn.append("%s এলাকায় গত %s ঘণ্টায় %s %sটি আলাদা অভিযোগ এসেছে (মোট %sটি)।"
                  % (landmark, bn_num(rec["hours"]), SYMPTOM_BN.get(rec["symptom"], "পানি সংক্রান্ত"),
                     bn_num(rec["distinct"]), bn_num(rec["raw"])))
        if r.get("social_share", 0) >= 0.5:
            bn.append("এর মধ্যে %s%% অভিযোগ সামাজিক মাধ্যম থেকে এসেছে।" % bn_num(round(100 * r["social_share"])))
    if t.get("pattern") in ("leak", "leak+demand", "night_flow_uplift"):
        bn.append("%s এলাকায় রাতে পানির প্রবাহ স্বাভাবিকের চেয়ে %s%% বেশি।"
                  % (item["dma_id"], bn_num(round(t["night_flow_pct"]))))
    if t.get("pattern") == "leak+demand":
        bn.append("একই সাথে পানির চাহিদাও বেড়েছে, তবে চাহিদা দিয়ে এই ক্ষতি ব্যাখ্যা হয় না।")
    if t.get("pattern") == "billing_artifact":
        bn.append("বিলিং তথ্যে হঠাৎ বেশি ব্যবহার দেখা যাচ্ছে কিন্তু সরবরাহ বাড়েনি; এটি সম্ভবত তথ্যের ত্রুটি, পাইপ লিক নয়।")
    if "F1" in f["rules_fired"]:
        bn.append("মিটার ও পানির চাপের তথ্য স্বাভাবিক আছে, তাই আগে অভিযোগগুলো যাচাই করা দরকার।")
    if h.get("feed_status") == "stale" and h.get("stale_minutes") is not None:
        m = h["stale_minutes"]
        bn.append("পানির চাপ মাপার সেন্সর থেকে তথ্য আসতে %s ঘণ্টা %s মিনিট দেরি হচ্ছে।"
                  % (bn_num(m // 60), bn_num(m % 60)))
        cited["stale_minutes"] = "hydraulic.stale_minutes"
    if h.get("feed_status") == "offline":
        bn.append("পানির চাপ মাপার সেন্সর বন্ধ আছে, তাই চাপের তথ্য ছাড়াই মূল্যায়ন করা হয়েছে।")
    bn.append("তাই এই মূল্যায়নের ওপর আস্থা %s।" % BAND_BN[item["confidence_band"]])
    bn.append("পরবর্তী নিরাপদ পদক্ষেপ: %s।" % STEP_BN.get(item["next_step"], item["next_step"]))

    return {
        "alert_en": "\n".join(en),
        "alert_bn": " ".join(bn),
        "cited_fields": cited,
        "explain_version": EXPLAIN_VERSION,
    }
