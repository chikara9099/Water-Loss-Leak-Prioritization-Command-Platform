# Validation of the intel pipeline against data/labels (evaluation only).
# Event-level scoring, same rules as the teammate's experiments:
#   alarm episode = consecutive alarm days in one DMA; true if it touches [onset - 1 day, end + 3 days]
#   recall        = leaks with at least one alarm day inside the leak window
#   timely recall = each found leak earns max(0, 1 - delay / 14 days)
# Labels are read here only. The pipeline never sees them.
#   python scripts/validate.py            prints the tables
#   python scripts/validate.py --write    also writes docs/VALIDATION.md
import csv
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.intel import loader  # noqa: E402
from app.intel import temporal  # noqa: E402
from app.intel import hydraulic  # noqa: E402
from app.intel import reports_nlp  # noqa: E402
from app.intel import fusion  # noqa: E402

LABELS = ROOT / "data" / "labels"
TOL_BEFORE = 1
TOL_AFTER = 3
DELAY_HORIZON = 14
LEAK_PATTERNS = ["leak", "leak+demand", "night_flow_uplift"]
# a fused leak alarm = the queue recommends a field survey
# (billing review and report call-backs are other actions, not leak alarms)
FIELD_STEPS = ["acoustic_survey_verify", "pressure_survey"]


def to_day(ts):
    return date.fromisoformat(ts[:10])


def read_events():
    events = []
    with open(LABELS / "events.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            params = json.loads(r["params"]) if r["params"] else {}
            end = r["end_ts"] or r["start_ts"]
            events.append({"id": r["event_id"], "dma_id": r["dma_id"], "type": r["type"],
                           "start": to_day(r["start_ts"]), "end": to_day(end),
                           "magnitude": float(r["magnitude"] or 0), "params": params})
    return events


def size_band(e, inflow):
    frac = e["params"].get("peak_frac_of_inflow")
    if frac is None and inflow:
        frac = e["magnitude"] / inflow
    if frac is None:
        return "unknown"
    if frac < 0.03:
        return "small (<3%)"
    if frac < 0.08:
        return "medium (3-8%)"
    return "large (>=8%)"


def score_days(state, days, roles):
    # returns {(dma, day): {"temporal": t, "fused": f}} for every DMA and day
    out = {}
    dmas = list(state["master"].keys())
    for d in days:
        now = d.isoformat() + "T18:00:00Z"
        t_all = temporal.score_all(state["metrics"], dmas, now)
        h_all = None
        r_all = None
        if "hydraulic" in roles:
            h_all = hydraulic.analyse_hydraulic(state["pressure_events"], state["work_orders"], None, dmas, now)["by_dma"]
        if "reports" in roles:
            r_all = reports_nlp.analyse_reports(state["reports"], state["gazetteer"], state["master"], now)["by_dma"]
        for dma in dmas:
            t = t_all[dma]
            disabled = [x for x in ("temporal", "hydraulic", "reports") if x not in roles]
            f = fusion.fuse_dma(dma, t, h_all[dma] if h_all else None, r_all[dma] if r_all else None, disabled)
            out[(dma, d)] = {"temporal": t, "fused": f}
    return out


def alarm_of(result, mode):
    if mode == "temporal":
        t = result["temporal"]
        return t.get("day") is not None and t.get("pattern") in LEAK_PATTERNS
    return result["fused"]["next_step"] in FIELD_STEPS


def event_metrics(scores, days, events, mode, inflow_by_dma, windows=None, event_ids=None):
    # windows: {dma: (first_day, last_day)} to score only a holdout period; event_ids: leaks to count
    leaks = [e for e in events if e["type"] == "physical_leak_onset"
             and (event_ids is None or e["id"] in event_ids)]
    dmas = sorted({k[0] for k in scores})
    # alarms near ANY leak are true; only the chosen leaks count for recall
    near = set()
    leak_days = set()
    for e in [x for x in events if x["type"] == "physical_leak_onset"]:
        d = e["start"]
        while d <= e["end"]:
            leak_days.add((e["dma_id"], d))
            d += timedelta(days=1)
        d = e["start"] - timedelta(days=TOL_BEFORE)
        while d <= e["end"] + timedelta(days=TOL_AFTER):
            near.add((e["dma_id"], d))
            d += timedelta(days=1)

    true_ep = 0
    false_ep = 0
    false_list = []
    day_count = 0
    for dma in dmas:
        run = []
        dma_days = days
        if windows is not None:
            first, last = windows.get(dma, (None, None))
            dma_days = [d for d in days if first and first <= d <= last]
        day_count += len(dma_days)
        for d in dma_days + [None]:
            on = d is not None and alarm_of(scores[(dma, d)], mode)
            if on:
                run.append(d)
            elif run:
                if any((dma, x) in near for x in run):
                    true_ep += 1
                else:
                    false_ep += 1
                    first = scores[(dma, run[0])]
                    false_list.append((dma, run[0], run[-1], first["temporal"].get("pattern"),
                                       first["fused"]["next_step"]))
                run = []

    found = 0
    timely = 0.0
    delays = []
    bands = {}
    in_range = 0
    for e in leaks:
        window = [d for d in days if e["start"] <= d <= e["end"]]
        if not window:
            continue
        in_range += 1
        band = size_band(e, inflow_by_dma.get(e["dma_id"]))
        bands.setdefault(band, [0, 0])
        bands[band][1] += 1
        hits = [d for d in window if alarm_of(scores[(e["dma_id"], d)], mode)]
        if hits:
            found += 1
            bands[band][0] += 1
            delay = (hits[0] - e["start"]).days
            delays.append(delay)
            timely += max(0.0, 1 - delay / DELAY_HORIZON)

    billing = [k for k in scores if k[1] in days and (k[0], k[1]) in BILL_DAYS and k not in leak_days]
    heat = [k for k in scores if k[1] in days and (k[0], k[1]) in HEAT_DAYS and k not in leak_days]
    months = day_count / 30.0
    precision = true_ep / max(true_ep + false_ep, 1)
    trecall = timely / max(in_range, 1)
    f = 2 * precision * trecall / max(precision + trecall, 1e-9)
    delays.sort()
    return {
        "leaks": in_range,
        "found": found,
        "recall": found / max(in_range, 1),
        "timely_recall": trecall,
        "precision": precision,
        "F": f,
        "median_delay": delays[len(delays) // 2] if delays else None,
        "false_alarms_per_dma_month": false_ep / max(months, 1e-9),
        "billing_alarm_rate": sum(alarm_of(scores[k], mode) for k in billing) / max(len(billing), 1),
        "heat_alarm_rate": sum(alarm_of(scores[k], mode) for k in heat) / max(len(heat), 1),
        "by_size": {b: "%d/%d" % (v[0], v[1]) for b, v in sorted(bands.items())},
        "false_episodes": false_list,
    }


BILL_DAYS = set()
HEAT_DAYS = set()


def label_days(events):
    for e in events:
        target = BILL_DAYS if e["type"] == "billing_batch_artifact" else HEAT_DAYS if e["type"] == "heat_demand_surge" else None
        if target is None:
            continue
        d = e["start"]
        while d <= max(e["end"] - timedelta(days=1), e["start"]):
            target.add((e["dma_id"], d))
            d += timedelta(days=1)


def pattern_metrics(scores, days, events):
    # day-level check of the labels R1 puts on top of the alarm
    out = {}
    for name, etype, patterns in [("demand", "heat_demand_surge", ["demand_surge", "leak+demand"]),
                                  ("billing", "billing_batch_artifact", ["billing_artifact"])]:
        truth = BILL_DAYS if name == "billing" else HEAT_DAYS
        tp = fp = fn = 0
        for (dma, d), r in scores.items():
            got = r["temporal"].get("pattern") in patterns and r["temporal"].get("day") == d.isoformat()
            want = (dma, d) in truth
            tp += got and want
            fp += got and not want
            fn += want and not got
        out[name] = {"precision": tp / max(tp + fp, 1), "recall": tp / max(tp + fn, 1), "tp": tp, "fp": fp, "fn": fn}
    return out


def scenario_checks():
    from app.intel import pipeline
    from app.intel.ranker import build_queue
    from app.intel.main import auto_now

    def queue(names, now=None):
        st = pipeline.build_state(names)
        return build_queue(pipeline.run(st, now or auto_now(st)), st)

    def item(q, dma):
        return [i for i in q["items"] if i["dma_id"] == dma][0]

    checks = []
    q = queue([])
    checks.append(("Baseline: MDP-007 and GUL-014 on top", [i["dma_id"] for i in q["items"][:2]] == ["DMA-MDP-007", "DMA-GUL-014"]))
    q = queue(["a"])
    j = item(q, "DMA-JTR-002")
    checks.append(("A: JTR billing artifact, data review, not top 2", "billing_artifact" in j["patterns"] and j["rank"] > 2))
    q = queue(["b"])
    d = item(q, "DMA-DHN-003")
    checks.append(("B: DHN report flood is verify-first, review required", d["review_required"] and d["next_step"] == "call_back_reporters"))
    q = queue(["c"])
    checks.append(("C: stale/offline feed lowers confidence (MDP low, GUL medium)",
                   item(q, "DMA-MDP-007")["confidence_band"] == "low" and item(q, "DMA-GUL-014")["confidence_band"] == "medium"))
    q = queue(["d"])
    m = item(q, "DMA-MDP-007")
    checks.append(("D: MDP two causes (leak + demand) with narrative", "demand_surge" in m["patterns"] and bool(m["narrative"])))
    q = queue(["e"])
    checks.append(("E: GUL drops after WO-8831 repair", item(q, "DMA-GUL-014")["rank_score"] < 0.1))
    q = queue(["h"])
    checks.append(("Holdout: BRD-005 flagged, UTT-011 not",
                   item(q, "DMA-BRD-005")["likelihood"] > 0.45 and item(q, "DMA-UTT-011")["likelihood"] < 0.2))
    return checks


def main():
    write = "--write" in sys.argv
    events = read_events()
    label_days(events)
    state = {
        "metrics": loader.load_base_metrics(),
        "reports": loader.load_base_reports(),
        "pressure_events": loader.load_pressure_events(),
        "work_orders": loader.load_work_orders(),
        "master": loader.load_dma_master(),
        "gazetteer": loader.load_gazetteer(),
    }
    all_days = sorted({to_day(r["ts"]) for r in state["metrics"] if r["obs_type"] == "daily"})
    days = all_days[28:]
    inflow = {}
    for r in state["metrics"]:
        if r["inflow_kl"] is not None:
            inflow.setdefault(r["dma_id"], []).append(r["inflow_kl"])
    inflow = {k: sorted(v)[len(v) // 2] for k, v in inflow.items()}

    runs = [("R1 temporal only", ("temporal",), "temporal"),
            ("Fused: temporal + hydraulic + reports", ("temporal", "hydraulic", "reports"), "fused"),
            ("Fused without temporal", ("hydraulic", "reports"), "fused"),
            ("Fused without hydraulic", ("temporal", "reports"), "fused"),
            ("Fused without reports", ("temporal", "hydraulic"), "fused")]
    results = []
    base_scores = None
    for name, roles, mode in runs:
        scores = score_days(state, days, roles)
        if base_scores is None:
            base_scores = scores
        results.append((name, event_metrics(scores, days, events, mode, inflow)))
    splits = json.loads((LABELS / "splits.json").read_text(encoding="utf-8"))
    windows = {dma: (to_day(v["holdout"][0]), to_day(v["holdout"][1])) for dma, v in splits["metrics"].items()}
    holdout_ids = set(splits["holdout_event_ids"])
    results.append(("Fused, holdout period only (time split)",
                    event_metrics(score_days(state, days, ("temporal", "hydraulic", "reports")), days, events,
                                  "fused", inflow, windows, holdout_ids)))
    patterns = pattern_metrics(base_scores, days, events)
    checks = scenario_checks()

    lines = format_report(results, patterns, checks, days)
    print("\n".join(lines))
    if write:
        (ROOT / "docs" / "VALIDATION.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\nwrote docs/VALIDATION.md")


HEADER = """# Validation

How well the intelligence layer finds leaks, and what it gets wrong. Generated by
`python scripts/validate.py --write` (about 10 s on a laptop CPU). Labels in `data/labels/` are read
only by this script; the pipeline never sees them.

## Method

* **Data:** the committed extended dataset (`data/generated`, seed 42): 8 DMAs, 2025-08-30 to
  2025-12-01, generated history (Yorkshire-calibrated) plus the original Data_Pack rows. Scoring
  starts after 28 days of history.
* **Every day is scored as the operator would see it at 18:00 UTC**, with only the data known by
  then (causal).
* **Event-level scoring**, the same rules as the teammate's model-selection experiments
  (`docs/EXPERIMENT_TEMPORAL.md`):
  * an alarm episode is a run of alarm days in one DMA; it is true if it touches the leak window
    from 1 day before onset to 3 days after repair, otherwise it is a false alarm
  * recall = leaks with at least one alarm day inside the leak window
  * timely recall = each found leak earns max(0, 1 - delay / 14 days); F = harmonic mean of
    precision and timely recall
* **What counts as an alarm:** for R1 alone, a leak pattern (`leak`, `leak+demand`,
  `night_flow_uplift`). For the fused queue, the queue recommends a field survey
  (`acoustic_survey_verify` or `pressure_survey`). Billing review and report call-backs are other
  actions, not leak alarms.
* **Leak size** = peak leak as a share of the DMA's inflow.
* **Ablation:** the fused queue with each role switched off (the same switch as the role-down demo).

"""

LIMITS = """
## Known limits

* **Synthetic data.** All generated history comes from one generator. The original Data_Pack has
  only 4 days per DMA. These numbers show the logic works as designed; real networks will be harder.
* **Few events.** The committed build has 10 leaks in the scored period (2 in the holdout). One leak
  more or less moves recall by 0.1. The teammate's experiment (308 test leaks over 30 seeds) is the
  stronger evidence for the detector choice; this report checks the full pipeline on the data the
  platform actually serves.
* **Small leaks.** Leaks under 3% of inflow are close to the daily noise. Their alarms carry a
  "small effect" caveat and lower temporal confidence. With 2% extra metering noise the experiment
  finds only about 60% of them.
* **Demand labels.** Demand recall is low because a heat spell is labelled on every day, while R1
  calls a surge only on a fresh jump (at least +3% on the previous clean day). Several "false" demand
  days are large unlabelled spikes in the generated data.
* **Hydraulic signal is optimistic in the generator** (work orders close right after repair; see
  `docs/EXPERIMENT_HYDRAULIC.md` section 6). The ablation shows the queue relies mainly on R1.
* **Reports (R3)** are checked by the scenario tests (B: report flood is verify-first) and unit
  tests, not by an event metric here.
"""


def format_report(results, patterns, checks, days):
    out = [HEADER.rstrip(), ""]
    out.append("## Leak detection (event level, %s to %s, 8 DMAs)" % (days[0], days[-1]))
    out.append("")
    out.append("| Run | Leaks found | Recall | Timely recall | Precision | F | Median delay (d) | False alarms / DMA-month | Alarms on billing days | Alarms on heat days | By size |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for name, m in results:
        out.append("| %s | %d/%d | %.2f | %.2f | %.2f | %.2f | %s | %.3f | %.0f%% | %.0f%% | %s |" % (
            name, m["found"], m["leaks"], m["recall"], m["timely_recall"], m["precision"], m["F"],
            m["median_delay"] if m["median_delay"] is not None else "-", m["false_alarms_per_dma_month"],
            100 * m["billing_alarm_rate"], 100 * m["heat_alarm_rate"],
            ", ".join("%s %s" % (k, v) for k, v in m["by_size"].items())))
    fused = [m for name, m in results if name.startswith("Fused: temporal")][0]
    out.append("")
    out.append("### False alarm episodes of the fused queue")
    out.append("")
    out.append("| DMA | From | To | R1 pattern | Suggested step |")
    out.append("|---|---|---|---|---|")
    for dma, first, last, pattern, step in fused["false_episodes"]:
        out.append("| %s | %s | %s | %s | %s |" % (dma, first, last, pattern, step))
    out.append("")
    out.append("## Pattern labels (day level, R1)")
    out.append("")
    out.append("| Pattern | Precision | Recall | TP | FP | FN |")
    out.append("|---|---|---|---|---|---|")
    for name, m in patterns.items():
        out.append("| %s | %.2f | %.2f | %d | %d | %d |" % (name, m["precision"], m["recall"], m["tp"], m["fp"], m["fn"]))
    out.append("")
    out.append("## Scenario checks")
    out.append("")
    out.append("| Check | Result |")
    out.append("|---|---|")
    for name, ok in checks:
        out.append("| %s | %s |" % (name, "pass" if ok else "FAIL"))
    out.append(LIMITS.rstrip())
    return out


if __name__ == "__main__":
    main()
