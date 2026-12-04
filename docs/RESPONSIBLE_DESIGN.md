# Responsible design note

What the platform is allowed to decide, what it must leave to people, and how it behaves when it is
unsure or broken. Deliverable 6 of the problem statement (human review boundaries), with the
guardrails of section 15.

## 1. The boundary in one line

**The platform ranks and suggests. A person reviews, assigns, acts and closes.** Nothing is sent to
a crew, a customer or a billing system by the software.

| The platform does | Only a person does |
|---|---|
| Score each DMA from metrics, pressure, work orders and reports | Decide whether a DMA gets a crew |
| Rank DMAs and show the factors behind the rank | Assign a case to a crew and a person |
| Say how sure it is (confidence band) and why | Tick "reviewed" when the platform asks for review |
| Suggest the gentlest next step (monitor, billing review, call back, pressure or acoustic survey) | Order excavation, valve work or any billing change |
| Suggest crews that are on shift and free | Acknowledge, start, escalate and close a case |
| Write a short alert from stored fields | Talk to customers or the public |

Every queue item carries `auto_dispatch: false` (`backend/app/intel/fusion.py`,
`backend/app/intel/ranker.py`, and the fallback ranker in `backend/app/common/fallback.py`).

## 2. Human review gate

`review_required` is set by fusion when any of these is true (`docs/FUSION_POLICY.md` section 5):

* the confidence band is low (< 0.45)
* two signals disagree (rules F1, F7, F8, F9)
* the pressure feed of the DMA is stale or offline (F4)
* a role is switched off or missing (F5)
* the answer comes from the fallback ranker (intel down): every item needs review

When a case needs review, the API refuses to assign it until someone ticks the review box:
HTTP 409 "review required: tick the review before assigning" (`backend/app/api/cases.py`). The UI
disables the assign button too. Starting work needs an owner, and an unavailable crew cannot be
assigned.

Every case action (open, review, assign, unassign, acknowledge, start, note, escalate, close) is written to
the append-only `case_audit` table and to the JSON log. The audit can be exported as CSV:
`GET /api/v1/audit.csv`.

## 3. Limits on what any one signal can do

* **Reports alone cannot make a DMA urgent.** The reports role has the lowest weight (0.40, against
  0.85 for night flow and 0.50 for pressure). A viral post is not the truth.
* **Copies are counted once.** Near-identical reports are grouped into one message, and messages
  about the same place and time into one incident. Extra copies add only a little
  (`1 + 0.25 × log(copies)`), and social media counts half (`CHANNEL_WEIGHT` in
  `backend/app/intel/reports_nlp.py`). Scenario B (a report flood) becomes 6 distinct messages, not 10.
* **Reports that are not about water supply** (classified "other") get no weight and never form a
  cluster. When the intent model is unsure (p < 0.5) the report counts half and is marked for review.
* **Work-order age is not evidence.** An old suspected-leak order with no support from meters or
  pressure is capped at confidence 0.40 and goes verification first (F7).
* **A billing batch is not a leak.** Consumption up with inflow flat is labelled a billing artifact and
  the temporal score is set to 0 (F2), unless night flow is also up, which billing cannot cause (F8).
* **The LightGBM model check is advisory.** It can lower confidence and force review when it disagrees
  with the rules (F9), but it never changes the suggested step or raises the rank.

## 4. Saying how sure it is

* Confidence is the lower of data quality and evidence certainty (`docs/FUSION_POLICY.md` section 4).
* Caps: any conflict 0.55, stale or offline feed 0.60, mostly generated history 0.85, unsupported work
  order 0.40. A missing role multiplies confidence by 0.7.
* The queue shows the band (high, medium, low), the roles that were missing, and plain caveats such as
  "pressure feed stale since 14:32" or "intel down, next try in 10 s".
* The queue response carries `versions` (temporal, hydraulic, reports, fusion, ranker, explain), the
  intent and explainer model status, and `source` (intel or fallback), so an answer can be traced to
  the code that made it.

## 5. Wording

The platform uses only "suspected", "unusual pattern", "needs verification", "likely" and
"suggested". It never says a leak is confirmed, never names a customer, and makes **no theft claims**:
a loss can be leaks, metering error, billing timing or demand, and the alert says which of these the
evidence points to. Labels live in `ui/src/labels.ts`; backend alert text is in
`backend/app/intel/explain.py`.

Alert text is built from **templates only**. Every number in it comes from a stored field, and the
field is listed in `cited_fields` so the UI can show where each number came from. There is no free LLM text in the product.

## 6. Failing safely

| Failure | Behaviour |
|---|---|
| Intel service down | API serves the last intel queue while data is unchanged, then the fallback ranker: every item `review_required`, `source: "fallback"`, banner in the UI |
| One role off | Fusion uses the remaining roles, names the gap, confidence × 0.7, review |
| Pressure feed stale for one DMA | Only that DMA is degraded: pressure frozen at the last live time, confidence ≤ 0.60, review |
| Intent model missing | R3 falls back to keyword rules; the status shows RULES |
| Bad rows on ingest | Rejected with a reason, stored in `ingest_rejects`, logged, counted in a metric |
| Database down | `/ready` returns 503; `/health` stays up |
| API unreachable from the UI | The UI shows bundled snapshot data and says "Snapshot" |

## 7. Privacy and data use

* All identities in the data are synthetic. There are no real customers, phone numbers or addresses.
* Report text and case notes never go into the logs (`[hidden]`), and digit runs of 7 or more are
  masked, so a phone number pasted into a report does not leak (`mask_log_fields` in
  `backend/app/common/metrics.py`).
* `ground_truth_tag` is removed on ingest and kept in a separate `validation_labels` table. Intel
  never receives it (`backend/app/api/records.py`). The files in `data/labels/` are read only by the
  tests, the evaluation scripts and the offline training scripts (`docs/DATA_NOTE.md` 2.10).
* The Data_Pack is mounted read-only and is not served over the web.
* The public demo site has no login on purpose (anyone can replay scenarios). A real deployment would
  need sign-in and role checks on the case actions; the "Acting as" roles in the UI are a view, not
  security.

## 8. Known false positives and limits

Documented in detail in `docs/VALIDATION.md` and `docs/ARCHITECTURE.md` section 9. The main ones:

* **Billing spikes and demand surges** look like loss. F2 and F3 label them, but a billing batch on the
  same day as a small leak can hide the leak until night flow moves.
* **Small leaks** (under about 3% of inflow) are close to daily noise.
* **Report flood with no leak**: confidence stays low and the step is "call back reporters", but the
  DMA still moves up the queue a little.
* **Evaluation is on synthetic data** from one generator, so real accuracy will be lower. The report
  texts are generated; on a different writing style intent macro-F1 drops to about 0.60.
* **Ranker weights were set by hand** and checked on queue metrics, not learned.

## 9. Before using this for real

* Sign-in, role-based permissions on case actions, and an audit of who did what (today the audit
  records the action and actor name, not a verified identity).
* Calibration and thresholds refit on the utility's own history and repaired leaks.
* A review of the report classifier on real complaints in Bangla, English and Banglish.
* Agreement with the utility on which steps may ever be automated. Our default is none.
