# Fusion policy (fusion-1.2)

Code: `backend/app/intel/fusion.py` (`fuse_dma`). Tests: `backend/tests/test_fusion.py`.
Evaluation: `docs/EXPERIMENT_EXPLAINER.md` §8, `experiments/fusion_policy/`.

Fusion is the policy layer the brief requires: it takes the three roles' outputs for one DMA and
decides **how likely** something physical is wrong, **how much to trust** that, **which signals
disagree**, and the **safe next step**. It never dispatches anything: `auto_dispatch` is always
`false`, and a person assigns every case.

It is a **rule-based policy with two learned parts**, neither of which can send a crew:
* a calibration curve that turns likelihood into P(leak) for the confidence (§4)
* an advisory LightGBM model check whose clear disagreements force review (§5a)

There is no black box deciding the step. Every number on the output can be traced to a rule below.

```
R1 temporal  ─┐                         ┌─ likelihood          (is something physically wrong?)
R2 hydraulic ─┼─► rules F1–F8 ─► fusion ┼─ confidence + band   (how much to trust it)
R3 reports   ─┘   (conflicts)           ├─ rules_fired, conflicts, caveats, humans_decide
                                        ├─ active_patterns, hypotheses  (causes considered)
                                        └─ next_step, alternatives, review_required, mode
```

## 1. Inputs

| Role | Score used | Also used |
|---|---|---|
| R1 temporal | `score` (night flow / loss vs the DMA's own baseline) | `pattern` (leak, leak+demand, demand_surge, billing_artifact, …), flags, history length, night-flow z and % |
| R2 hydraulic | `score` (pressure events + open work orders) | `pressure_score`, feed status (live / stale / offline), open suspected-leak orders |
| R3 reports | `score` (deduplicated citizen reports) | `social_share` |

A role is **unavailable** if it is switched off, errored, or (for hydraulic) its feed is offline.
Fusion then works on the remaining roles and says so (F5).

## 2. Likelihood: is something physically wrong?

A noisy-OR: each role can raise suspicion on its own, and agreement raises it more.

```
likelihood = 1 − Π over available roles of (1 − weight × score)
weights: temporal 0.85, hydraulic 0.50, reports 0.40
```

Reports alone can never push likelihood above **0.40**: a viral post is not evidence of a leak.
On 30 unseen synthetic test datasets, likelihood ranks leak days first with PR-AUC 0.882
(ROC-AUC 0.953), better than any single role.

## 3. Rules: where signals agree or conflict

| Rule | Fires when | Effect |
|---|---|---|
| **F1** report-driven | reports score > 0.5, but temporal < 0.2 and pressure < 0.3 | conflict: "meters do not show it yet"; step `call_back_reporters` |
| **F2** billing artifact | R1 says `billing_artifact` (consumption up, inflow flat) | temporal score set to 0; step `data_billing_review` |
| **F3** two causes | R1 says `leak+demand` | two-cause narrative (scenario D) |
| **F4** stale feed | pressure feed stale | caveat with the stale time; pressure frozen at last live time |
| **F5** role missing | a role is off or the feed is offline | caveat naming the gap; confidence × 0.7 |
| **F6** agreement | all three roles available and each ≥ 0.3 | marked as corroborated |
| **F7** unsupported work order | open suspected-leak order, but temporal < 0.2 and pressure < 0.3 | conflict; confidence capped at 0.40; verify first |
| **F8** leak behind billing (new in 1.2) | F2, and night flow up by R1's own test (z ≥ 3, ≥ +5%) | conflict: billing cannot move night flow; step `pressure_survey`; `physical_leak` added to causes |
| **F9** model check disagrees (new in 1.2) | the advisory LightGBM check gives ≥ 0.90 to a leak / billing / complaints cause the rules do not name, or ≤ 0.10 to one they do (§5a) | conflict; confidence × 0.75, capped at 0.55; review. Next step **not** changed |

Every conflict adds a "Signals disagree" line, a "humans decide" line, and forces review.

## 4. Confidence: data quality × evidence clarity

Confidence answers "how far should the operator trust this call?". In 1.2 it has two parts, and
the final value is the **lower** of the two.

**a) `data_quality`: is the data good enough?** (this was the whole confidence in 1.1)

1. Per-role trust:
   * temporal: history / 28 days, × 0.6 if stale, × 0.8 if estimated, × 0.7 if night-flow only,
     × 0.8 if the effect is small
   * hydraulic: feed freshness (live 1.0, stale 0.4)
   * reports: 1 − 0.5 × social share
2. Averaged with weights that follow the roles driving the result (weight × score + 0.05).
3. Penalties and caps:

   | Condition | Effect |
   |---|---|
   | missing role | × 0.7 |
   | each conflict | × 0.75, capped at **0.55** |
   | stale or offline feed | capped at **0.60** |
   | mostly generated baseline | capped at **0.85** |
   | F7 | capped at **0.40** |

**b) `evidence_certainty`: is the evidence clear-cut?**

* `p_leak` = calibrated probability of a real leak given the likelihood. It comes from an
  **isotonic regression** fitted on 42,480 DMA-days of synthetic history (tune seeds 1001–1030) and
  stored as 17 knots (`CALIBRATION_X / CALIBRATION_P`, `calibration_version`).
* `evidence_certainty = max(p_leak, 1 − p_leak)`. It is high when the evidence clearly says
  "leak" *or* clearly says "no leak", and near 0.5 when it is a coin flip.

**c) `confidence = min(data_quality, evidence_certainty)`**

| Band | Confidence |
|---|---|
| high | ≥ 0.70 |
| medium | ≥ 0.45 |
| low | < 0.45 |

**Why the change:** in 1.1, confidence did not separate right from wrong field calls on unseen
data (ROC-AUC 0.475). The low band was actually the most precise. With 1.2 the ROC-AUC is 0.728,
and high-band field calls are right 94.6% of the time.

## 5. Next step and human review

The step is chosen from the gentlest action that fits:

```
monitor → data_billing_review → call_back_reporters → pressure_survey → acoustic_survey_verify
```

| Order | Condition | Step |
|---|---|---|
| 1 | F8 | `pressure_survey` |
| 2 | F2 | `data_billing_review` |
| 3 | F1 | `call_back_reporters` |
| 4 | likelihood ≥ **0.30** and R1 says leak | `acoustic_survey_verify` (was 0.50 in 1.1) |
| 5 | likelihood ≥ 0.50 and pressure ≥ 0.3 | `pressure_survey` |
| 6 | likelihood ≥ 0.20 | `pressure_survey` |
| 7 | otherwise | `monitor` |

* **`review_required`** is true when the band is low, any signal conflicts, the feed is stale or
  offline, or a role is missing. Then `mode = verify_first`, and the UI needs a review tick before
  assigning.
* Never suggested: excavation (only after an acoustic survey confirms), valve control, billing
  changes.

## 5a. Advisory model check (explainer role, F9)

After fusion, an **advisory model check** runs: `app/intel/explainer_model.py`, model
`explainer-lgbm-1.0`.

**What it is**
* One LightGBM classifier per cause: physical leak, billing data issue, demand surge, unconfirmed
  complaints.
* Inputs: only the stored role outputs of the same run, plus city-wide context (how many other
  DMAs show demand up today).
* Work-order features are left out: contract C09 says work-order age is not leak evidence.
* Trained offline by `scripts/train_explainer.py` on the replay of seeds 1001–1030.
* Test F1 on seeds 2001–2030: leak 0.936, billing 0.985, demand surge 0.790, complaints 0.907. The
  rule's own cause list scores 0.79 / 0.83 / 0.30 / 0.15.

**What it adds**
* Each queue item gets `model_check`: a probability per cause, plus, for each flagged cause, the
  three fields that pushed it up most (TreeSHAP, from LightGBM's `pred_contrib`). The alert shows
  a "Model check (advisory)" line.
* **It never picks the causes the alert names, the next step or the rank.** A test checks that
  rank and step are identical with the model on and off.

**F9: when the model and the rules clearly disagree** (p ≥ 0.90 for a cause the rules do not
name, or p ≤ 0.10 for one they do):
* The disagreement is shown under "Signals disagree" and the item goes to review.
* On unseen seeds this fires on about 4.6% of DMA-days. In those cases the model was right
  93–99.6% of the time.
* Demand-surge disagreements are only a `model_notes` line, because a surge never sends a crew.
  "Model sees no surge" is never used against the rules: the model learned surges as city-wide,
  so it cannot rule out a local one (scenario D).

**When it is not available**
* If LightGBM or the model file is missing, or the operator unloads it (`POST
  /models/explainer/unload`), the check says "unavailable, rules only" and fusion runs exactly as
  without it.
* While a role is disabled the check is skipped, because it was trained with all three roles.
* Under 2% metering noise this model family's false leak calls rose (`EXPERIMENT_EXPLAINER.md`
  §3.2). Because F9 can only *add* review, that costs extra reviews, never a crew.

## 6. Outputs (per DMA)

| Field | Meaning |
|---|---|
| `likelihood`, `confidence`, `confidence_band`, `data_quality`, `evidence_certainty`, `p_leak` | §2 and §4 |
| `rules_fired`, `conflicts`, `caveats`, `humans_decide` | §3 |
| `patterns` | UI chips |
| `active_patterns` | every cause active today, in the data-note label names |
| `hypotheses` | "alternatives considered", each with a score |
| `next_step`, `alternatives`, `review_required`, `mode`, `auto_dispatch` (always false) | §5 |
| `model_check`, `model_notes` | advisory LightGBM probabilities per cause, TreeSHAP evidence, notes (§5a) |
| `policy_version` (`fusion-1.2`), `calibration_version` | versions |

The ranker uses confidence as `rank_score = priority × (0.6 + 0.4 × confidence)`, so a low-trust
item drops in the queue but never disappears.

## 6a. How the rules and formulas were decided

The policy grew in three steps. Only the last one was fitted to data.

**fusion-1.0: designed by hand from the brief and the scenarios** (`docs/ROADMAP.md` "Fusion
policy", commit `42b4336`).

* **One rule per thing the brief asks for.** Each F-rule answers a sentence in the problem
  statement:

  | Rule | Brief requirement |
  |---|---|
  | F1 | "reports spike while SCADA stays flat → verification-first" |
  | F2 | "billing batch … artifact signature, not a leak" |
  | F3 | scenario D, multi-cause narrative |
  | F4 / F5 | "lower confidence or safe fallback when data is missing, late, or conflicting" |
  | F6 | "fuses signals that agree" |

* **The likelihood shape** (noisy-OR) was chosen so each role can raise suspicion on its own and
  agreement raises it more.
* **The weights 0.85 / 0.50 / 0.40** are design choices, not fitted values. Meters are the most
  direct evidence of loss, so they weigh most. Reports weigh 0.40 so that reports alone can never
  pass 0.40 ("a viral post is not the truth").
* **The confidence caps** (conflict ≤ 0.55, stale ≤ 0.60, generated baseline ≤ 0.85) and the band
  edges (0.70 / 0.45) were set so the brief's must-haves hold. A stale or conflicting item can
  never be "high".
* **Checked with a prototype.** `prototype/proto_rank.py` ran the formulas on the Data_Pack and
  checked them against written acceptance tests per scenario (ROADMAP §3). For example: in B,
  DHN-003 rises but stays far below the real leaks, with confidence at most medium; in C, GUL-014
  is medium and MDP-007 low.
* **This changed the design.** A first additive formula failed scenario B: a DMA with only a
  hospital and no signal outranked the report flood. That is why ranking became likelihood ×
  consequence (ROADMAP §0).

**fusion-1.1: one contract rule** (commit `a5b9722`). The data-pack audit found WO-9155, a
suspected-leak work order with no supporting signal. Contract C09
(`datagen/resources/ingest_contract.json`) says such orders are verification-first with low
confidence, so F7 was added, with a 0.40 cap.

**fusion-1.2: tuned against ground truth** (this document, §4, §5a, §7). The pipeline was replayed
day by day on 60 synthetic datasets, and fusion's own outputs were scored against the labels.
That showed three problems:
* the confidence did not separate right from wrong calls
* acoustic crews were rarely suggested
* billing batches hid real leaks

The fixes (calibration, the 0.30 threshold, F8, F9) were each chosen on the 30 tune datasets and
reported on the 30 test datasets.

**Deliberately not learned:** the role weights. A logistic regression on the three role scores
ranks slightly better (PR-AUC 0.911 vs 0.882), but it wants hydraulic weighted above temporal.
That comes from how our generator ties pressure events and work orders to leaks, not from real
networks (`EXPERIMENT_HYDRAULIC.md` §6).

## 7. How it was tuned and tested

* **Data.** The real pipeline was replayed day by day on 30 tune and 30 test synthetic datasets
  (`datagen` seeds), each 180 days × 8 DMAs. Only what was known at each moment was passed in.
* **Tuning.** Every threshold was chosen on the tune seeds only: the 0.30 acoustic threshold, the
  F8 test, and the calibration curve. Scores are reported on the unseen test seeds.

| Test set (42,480 DMA-days) | 1.1 | 1.2 |
|---|---|---|
| leak days given an acoustic crew | 23.6% | 65.4% |
| acoustic precision | 99.9% | 98.7% |
| field checks on no-leak days | 1.3% | 1.3% |
| confidence ROC-AUC (field calls) | 0.475 | 0.728 |
| billing + leak days field-checked | 27.1% | 41.3% |

**Limits:** the data and labels are synthetic, so use these numbers to compare policies, not as
field performance. The role weights were left unchanged on purpose
(`EXPERIMENT_EXPLAINER.md` §8). Refit the calibration with
`python experiments/fusion_policy/run_eval.py --tag <version> --fit` when the roles change.
