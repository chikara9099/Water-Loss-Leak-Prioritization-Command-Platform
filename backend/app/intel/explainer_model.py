# Explanation role, learned part: an ADVISORY model check (docs/EXPERIMENT_EXPLAINER.md §7).
#
# One LightGBM classifier per cause (physical_leak, billing_batch_artifact, heat_demand_surge,
# unverified_complaints), fed only the stored role outputs of the same run. For each DMA it gives
# a probability per cause and, per item, the fields that drove it (TreeSHAP from LightGBM's own
# pred_contrib). It never picks the next step and never changes the alert's causes: fusion keeps
# deciding. When the model and the rule clearly disagree, fusion rule F9 says so and asks for review.
#
# Trained offline by scripts/train_explainer.py on the day-by-day replay of datagen seeds
# 1001-1030 and saved as backend/app/intel/models/explainer-lgbm-1.0.json.
# If lightgbm or the model file is missing, model_check() says "unavailable" and nothing else changes.
import json
import math
import os
from pathlib import Path
from statistics import median

MODEL_PATH = Path(os.getenv("EXPLAINER_MODEL_PATH", Path(__file__).parent / "models" / "explainer-lgbm-1.0.json"))

CAUSES = ["physical_leak", "billing_batch_artifact", "heat_demand_surge", "unverified_complaints"]
PATTERNS = ["none", "leak", "leak+demand", "demand_surge", "night_flow_uplift", "loss_widening",
            "billing_artifact", "unknown"]
TOP_K = 3

# plain words for the evidence list
LABELS = {
    "t_score": "temporal score", "nf_pct": "night flow vs baseline (%)", "cons_pct": "consumption vs baseline (%)",
    "cons_jump_pct": "consumption jump since the last clean day (%)", "z_nf": "night-flow z", "z_cons": "consumption z",
    "z_loss": "apparent-loss z", "loss_missing": "inflow missing", "excess_loss_share": "excess loss / inflow",
    "inflow_pct": "inflow vs baseline", "loss_negative": "apparent loss negative",
    "dc_demand_share": "demand change since yesterday / inflow", "dc_loss_share": "loss change since yesterday / inflow",
    "det_z_alarm": "z-score detector alarm", "det_cusum_alarm": "CUSUM detector alarm", "det_z_mean": "detector mean z",
    "det_cusum": "CUSUM running sum", "det_effect": "detector effect size", "small_effect": "small effect",
    "flag_billing": "billing_batch flag", "flag_stale": "stale flag", "flag_est_interp": "estimated/interpolated flag",
    "h_score": "hydraulic score", "pressure_score": "pressure score", "wo_score": "work-order score",
    "n_wo_open": "open work orders", "wo_leak_age": "age of open suspected-leak work order (days)",
    "r_score": "reports score", "r_raw": "raw reports", "r_distinct": "distinct reports", "r_incidents": "report incidents",
    "r_weight": "report effective weight", "r_social": "social-media share of reports", "likelihood": "fusion likelihood",
    "confidence": "fusion confidence", "rule_F1": "rule F1 (report-driven)",
    "city_cons_up_share": "share of other DMAs with consumption clearly up",
    "city_cons_pct_med": "city median consumption change (%)", "city_nf_pct_med": "city median night-flow change (%)",
}
for _p in PATTERNS:
    LABELS["pat_" + _p] = "temporal pattern = " + _p

_model = None
_load_error = None


def num(x, default=0.0):
    return default if x is None else float(x)


def role_features(v):
    """Same 43 per-DMA features as experiments/explainer/run_experiment.py role_features()."""
    t, h, r, f = v["temporal"], v["hydraulic"], v["reports"], v["fusion"]
    base = t.get("baseline") or {}
    vals = t.get("values") or {}
    inflow_b = num(base.get("inflow_kl"), float("nan"))
    ok_inflow = inflow_b == inflow_b and inflow_b != 0
    det = t.get("detectors") or {}
    dc = t.get("day_change") or {}
    z = t.get("z") or {}
    flags = set(t.get("flags") or [])
    wo_open = [w for w in h.get("open_work_orders", []) if w.get("status") != "closed"]
    leak_wo = [w["age_days"] for w in wo_open if w.get("type") == "suspected_leak"]
    out = {
        "t_score": num(t.get("score")),
        "nf_pct": num(t.get("night_flow_pct")),
        "cons_pct": num(t.get("consumption_pct")),
        "cons_jump_pct": num(t.get("consumption_jump_pct")),
        "z_nf": num(z.get("night_flow")), "z_cons": num(z.get("consumption")), "z_loss": num(z.get("loss")),
        "loss_missing": float(z.get("loss") is None),
        "excess_loss_share": num(t.get("excess_loss_kl_day")) / inflow_b if ok_inflow else 0.0,
        "inflow_pct": (num(vals.get("inflow_kl"), float("nan")) / inflow_b - 1) if ok_inflow else 0.0,
        "loss_negative": float(num(vals.get("apparent_loss_kl"), 1.0) < 0),
        "dc_demand_share": num(dc.get("demand_part")) / inflow_b if ok_inflow else 0.0,
        "dc_loss_share": num(dc.get("loss_part")) / inflow_b if ok_inflow else 0.0,
        "det_z_alarm": float(bool(det.get("z_alarm"))), "det_cusum_alarm": float(bool(det.get("cusum_alarm"))),
        "det_z_mean": num(det.get("z_mean")), "det_cusum": num(det.get("cusum")),
        "det_effect": num(det.get("effect")), "small_effect": float(bool(t.get("small_effect"))),
        "flag_billing": float("billing_batch" in flags), "flag_stale": float("stale" in flags),
        "flag_est_interp": float(bool(flags & {"estimated", "interpolated"})),
        "h_score": num(h.get("score")), "pressure_score": num(h.get("pressure_score")),
        "wo_score": num(h.get("work_order_score")), "n_wo_open": float(len(wo_open)),
        "wo_leak_age": max(leak_wo) if leak_wo else 0.0,
        "r_score": num(r.get("score")), "r_raw": num(r.get("raw_count")), "r_distinct": num(r.get("distinct_count")),
        "r_incidents": num(r.get("incident_count")), "r_weight": num(r.get("effective_weight")),
        "r_social": num(r.get("social_share")),
        "likelihood": num(f.get("likelihood")), "confidence": num(f.get("confidence")),
        "rule_F1": float("F1" in (f.get("rules_fired") or [])),
    }
    for p in PATTERNS:
        out["pat_" + p] = float(t.get("pattern") == p)
    # inflow_pct stays NaN when today's inflow is missing, as in training: LightGBM handles it
    return out


def city_features(per_dma):
    """Cross-DMA context for one run: heat moves every DMA at once, a leak or billing batch one."""
    ids = list(per_dma)
    cons = {d: per_dma[d]["cons_pct"] for d in ids}
    nf = [per_dma[d]["nf_pct"] for d in ids]
    up = sum(1 for d in ids if cons[d] >= 5)
    n = len(ids)
    med_cons, med_nf = median(cons.values()), median(nf)
    out = {}
    for d in ids:
        own = 1 if cons[d] >= 5 else 0
        out[d] = {"city_cons_up_share": (up - own) / max(n - 1, 1),
                  "city_cons_pct_med": med_cons, "city_nf_pct_med": med_nf}
    return out


def load(force=False):
    """Load once (or again with force=True). Returns the model dict or None (and remembers why)."""
    global _model, _load_error
    if force:
        _model, _load_error = None, None
    if _model is not None or _load_error is not None:
        return _model
    try:
        import lightgbm as lgb
        spec = json.loads(MODEL_PATH.read_text(encoding="utf-8"))
        spec["boosters"] = {c: lgb.Booster(model_str=spec["causes"][c]["model"]) for c in CAUSES}
        _model = spec
    except Exception as e:                 # missing file, missing lightgbm, bad file: advisory only
        _load_error = "%s: %s" % (type(e).__name__, e)
    return _model


def status():
    m = load()
    if m is None:
        return {"available": False, "version": None, "error": _load_error}
    return {"available": True, "version": m["version"], "error": None}


def unload():
    """Resilience demo: drop the model; checks say unavailable, fusion runs as before."""
    global _model, _load_error
    _model, _load_error = None, "unloaded by operator"


def model_checks(results, disabled=()):
    """results: {dma_id: {"temporal", "hydraulic", "reports", "fusion"}} for one run.
    Returns {dma_id: check}. A check is advisory output only."""
    if disabled:
        # trained with all three roles: it must not read a role that fusion is leaving out
        return {d: {"available": False, "version": None,
                    "reason": "skipped: role(s) disabled (%s)" % ", ".join(sorted(disabled))} for d in results}
    m = load()
    if m is None:
        return {d: {"available": False, "version": None, "reason": "model unavailable (%s)" % _load_error}
                for d in results}
    per = {d: role_features(v) for d, v in results.items()}
    city = city_features(per)
    feats = m["features"]
    ids = list(results)
    rows = [[{**per[d], **city[d]}[k] for k in feats] for d in ids]
    out = {d: {"available": True, "version": m["version"], "causes": {}, "evidence": {}} for d in ids}
    for c in CAUSES:
        b = m["boosters"][c]
        thr = m["causes"][c]["threshold"]
        probs = b.predict(rows)
        contribs = b.predict(rows, pred_contrib=True)
        for i, d in enumerate(ids):
            p = float(probs[i])
            if c == "unverified_complaints" and per[d]["r_raw"] == 0:
                # no reports, no complaint cause: a hard gate, whatever the trees say
                # (an unusual day-to-day loss swing at the generated/original data seam made the
                # model claim complaints with zero reports)
                out[d]["causes"][c] = {"p": 0.0, "threshold": round(thr, 3), "flagged": False,
                                       "gated": "no reports for this DMA"}
                continue
            out[d]["causes"][c] = {"p": round(p, 3), "threshold": round(thr, 3), "flagged": p >= thr}
            if p >= thr:
                ctr = list(contribs[i][:-1])
                top = sorted(range(len(feats)), key=lambda j: -ctr[j])[:TOP_K]
                out[d]["evidence"][c] = [{"field": feats[j], "label": LABELS.get(feats[j], feats[j]),
                                          "value": None if math.isnan(rows[i][j]) else round(rows[i][j], 3), "contribution": round(ctr[j], 3)}
                                         for j in top if ctr[j] > 0]
    return out
