# Fusion policy (fusion-1.2)

Code: `backend/app/intel/fusion.py` (`fuse_dma`). Tests: `backend/tests/test_fusion.py`.
Evaluation: `docs/EXPERIMENT_EXPLAINER.md` §8, `experiments/fusion_policy/`.

Fusion is the policy layer the brief requires: it takes the three roles' outputs for one DMA and
decides **how likely** something physical is wrong, **how much to trust** that, **which signals
disagree**, and the **safe next step**. It never dispatches anything: `auto_dispatch` is always
`false`, and a person assigns every case.

It is a **rule-based policy with one learned part**: a calibration curve fitted on synthetic
history (§4). There is no black-box model in fusion. Every number on its output can be traced to
a rule below.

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

## 6. Outputs (per DMA)

| Field | Meaning |
|---|---|
| `likelihood`, `confidence`, `confidence_band`, `data_quality`, `evidence_certainty`, `p_leak` | §2 and §4 |
| `rules_fired`, `conflicts`, `caveats`, `humans_decide` | §3 |
| `patterns` | UI chips |
| `active_patterns` | every cause active today, in the data-note label names |
| `hypotheses` | "alternatives considered", each with a score |
| `next_step`, `alternatives`, `review_required`, `mode`, `auto_dispatch` (always false) | §5 |
| `policy_version` (`fusion-1.2`), `calibration_version` | versions |

The ranker uses confidence as `rank_score = priority × (0.6 + 0.4 × confidence)`, so a low-trust
item drops in the queue but never disappears.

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
