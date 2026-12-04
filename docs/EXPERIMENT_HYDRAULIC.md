# Experiment: model selection for R2 (Hydraulic / stress)

**Question:** how should the hydraulic role turn pressure events and work orders into a leak
signal: the current hand-weighted rule, a learned model (logistic regression, gradient
boosting, LightGBM), or an ensemble?

**Short answer:** use the **hybrid "rule OR LightGBM" vote**. It ties for the best F on clean
data (0.927) and is clearly the best when half the pressure events go missing (0.899, against
0.867 for LightGBM alone). The rule part stays the explainable core, but it needs new weights:
pressure should count far more than work orders (0.89 / 0.11 instead of 0.6 / 0.4). **Read §6
first:** the generator ties pressure events and work orders to leaks by construction, so the
absolute scores here are optimistic.

* Script: `experiments/hydraulic_stress/run_experiment.py` (reuses the data builder, labels,
  `Dataset` and `evaluate` from `experiments/temporal_anomaly/run_experiment.py`)
* Results: `experiments/hydraulic_stress/results/` (`leaderboard.md`, `leaderboard.csv`,
  `best_params.json` including logistic-regression coefficients, `optuna_trials_*.csv`,
  `run_meta.json`, `run_log.txt`)

```bash
pip install -r requirements-datagen.txt -r requirements-experiments.txt
python experiments/hydraulic_stress/run_experiment.py           # full run, ~2.5 min on CPU
python experiments/hydraulic_stress/run_experiment.py --quick   # smoke test, ~20 s
```

## 1. Data

The data is the same as in the temporal experiment (`docs/EXPERIMENT_TEMPORAL.md` §1), and so
is the reason for building extra seeds. Each seed is a fresh public-mode `datagen` build of
180 days, cached in `experiments/temporal_anomaly/.cache/`.

| Set | Seeds | DMA-days | Leaks | Used for |
|---|---|---|---|---|
| tune | 1001–1030 | 43,710 | 323 | Optuna; learned models trained here (3-fold, folds = whole seeds) |
| test | 2001–2030 | 43,710 | 308 | Final scores |
| test_pressure_drop50 | test with 50% of pressure events randomly removed | 43,710 | 308 | Stress test: late or missing pressure ingest |
| seed42 | committed `data/` | 737 | 11 | Sanity check |

Inputs come from `pressure_events_extended.csv`, `work_orders_extended.csv` and the
`stale` flag of the metric rows, all loaded via `load_for_inference`. Labels are the same
leak windows as in the temporal experiment (`labels/events.csv`). They are used as training
targets for the learned models and for scoring, never as features.

## 2. Features (per DMA-day, as of the end of the day, causal)

Each feature only uses events and orders that are already known at that time:

| Group | Features |
|---|---|
| Pressure | `p_open` (highest severity of an open event; low 0.3, medium 0.6, high 1.0), `p_dec12` / `p_dec48` (severity fading with a 12 h / 48 h half-life after the event ends), event counts over 1 / 3 / 7 days, medium-or-high count over 7 days, lowest pressure over 3 days relative to the median of the DMA's earlier events, share of evening events over 7 days (12–17 UTC = 18–23 local), days since the last event |
| Work orders | age in days of the oldest open order of each type (suspected leak, pressure survey, meter audit, illegal-connection review), suspected leak open, high-priority order open, leak repaired in the last 3 days, `no_leak_found` closure in the last 7 days |
| Feed | `feed_stale` (metric row flagged stale) |

A work order counts as open only between `opened_at` and `closed_at`, and its resolution code
is used only after it closes. `sla_hours_remaining` is **not** used: it is a single snapshot
with no timestamp, so it cannot be replayed day by day.

## 3. Models and Optuna search spaces

| Model | What it is | Tuned parameters |
|---|---|---|
| **Rule** (current `hydraulic.py`) | `wp × pressure + (1 − wp) × work-order stress`. Pressure = severity, fading after the event ends. Work-order stress = type weight × clip(age / full_age). Alarm if ≥ τ for `persist` days | wp, half-life ∈ {6, 12, 24, 48, 72} h, full_age, type weights for survey, audit and illegal-connection review (suspected leak fixed at 1.0), τ, persist |
| **Logistic regression** | standardised features, L2 | C, class_weight, τ, persist |
| **Gradient boosting** (sklearn `HistGradientBoostingClassifier`) | histogram GBDT | learning rate, depth, iterations, min leaf size, L2, class_weight, τ, persist |
| **LightGBM** | `LGBMClassifier` | learning rate, num_leaves, iterations, min_child_samples, subsample, colsample, L2, class_weight, τ, persist |
| **Vote ensemble** | k-of-n vote over the frozen base models | all 28 subset × k variants are scored on tune and the best is kept |
| **Weighted fusion** | weighted mean of each model's `score / own threshold`; alarm if ≥ τ | four weights, τ, persist |

* **No in-sample scores for the learned models.** In every Optuna trial, the learned models
  are scored **out of fold**: 3 folds, each holding out whole seeds. The ensembles are also
  tuned on these out-of-fold scores. After tuning, each model is refit on all 30 tune seeds
  and applied to the test sets.
* **Optuna settings:** TPE (seed 7), 60 trials per study.
* **Metrics:** the same event-level metrics and objective (F of precision and timely recall)
  as the temporal experiment (`EXPERIMENT_TEMPORAL.md` §2.3).

## 4. Results: clean test set (308 leaks, 30 unseen seeds)

| Model | F | Precision | Recall | Timely recall | Median delay (d) | False alarms / DMA-month | PR-AUC | Recall < 3% |
|---|---|---|---|---|---|---|---|---|
| Vote 1-of-2 [rule + LightGBM] | **0.927** | 0.961 | **0.997** | **0.896** | **1** | 0.009 | 0.859 | **0.99** |
| LightGBM | 0.926 | **0.988** | 0.994 | 0.872 | **1** | **0.003** | 0.937 | 0.98 |
| Gradient boosting (sklearn) | 0.912 | 0.943 | **0.997** | 0.883 | **1** | 0.016 | **0.937** | **0.99** |
| Weighted fusion (rule 0.45, LR 0.09, GB 0.34, LGBM 0.93) | 0.895 | 0.940 | **0.997** | 0.853 | **1** | 0.013 | 0.896 | **0.99** |
| Logistic regression | 0.864 | 0.925 | 0.981 | 0.812 | 2 | 0.022 | 0.928 | 0.94 |
| Rule (re-tuned) | 0.855 | 0.971 | 0.971 | 0.764 | 3 | 0.005 | 0.465 | 0.93 |

Tune-set (out-of-fold) F was within 0.01 of the test F for every model except the weighted
fusion (0.912 on tune, 0.895 on test), so overfitting is small.

## 5. Stress test: 50% of pressure events missing

| Model | F | Precision | Recall | Timely recall | Median delay (d) | Recall ≥ 8% |
|---|---|---|---|---|---|---|
| Vote 1-of-2 [rule + LightGBM] | **0.899** | 0.967 | **0.987** | **0.840** | **1** | **1.00** |
| LightGBM | 0.867 | **0.985** | 0.938 | 0.774 | 2 | 0.87 |
| Gradient boosting | 0.856 | 0.941 | 0.942 | 0.785 | 2 | 0.87 |
| Weighted fusion | 0.853 | 0.971 | 0.951 | 0.760 | 2 | 0.91 |
| Rule | 0.805 | 0.981 | 0.919 | 0.682 | 4 | 0.97 |
| Logistic regression | 0.770 | 0.947 | 0.893 | 0.649 | 4 | 0.87 |

With half the pressure events gone, the tree models start **missing large leaks** (0.87
recall). They learned to expect several pressure events for a big leak. The rule ignores
event counts, so it still catches them, and that is why rule OR LightGBM holds up best.

**Seed 42 (committed data, 11 leaks):** the vote finds all 11 with zero false alarms (F 0.97).
LightGBM and gradient boosting also find all 11 (F 0.94–0.95). The rule finds all 11 but with
a median delay of 3 days (F 0.88). The 2-leak holdout split is found by every model.

## 6. Read this before trusting the numbers

**Hydraulic F (0.93) is higher than temporal F (0.85) because of how the data is generated,
not because pressure and work orders are better leak signals in reality.** In `datagen`
(`docs/DATA_NOTE.md` §2.3–2.4):

* **Pressure events.** Leak-linked events arrive with daily hazard `1 − exp(−12 × leak share)`,
  doubled in the first 3 days, and only 15% of events are benign. In a real network, pressure
  transients from demand, valve operations and pump switching are far more common.
* **Work orders.** 85% of leaks get a suspected-leak order, opened during the leak and
  **closed 0.5–4 h after the repair**. So "suspected leak open" almost marks the leak window
  exactly, which real work-order systems would not.
* **Patterns learned from the generator.** The learned models also pick up generator rules.
  For example, benign events are evening demand peaks: logistic regression gives
  `evening_share_7d` a coefficient of −0.67. That pattern is plausible in reality, but its
  strength here is set by the generator.
* **No real labels.** The learned models were trained on synthetic leak labels. In production
  there are none, so a deployed LightGBM would carry this generator's assumptions.

So use these results to **compare** models with each other, and expect real-world numbers to
be lower.

## 7. Findings

1. **Learned models beat the hand rule mainly on timing.** LightGBM's median delay is 1 day,
   against 3 days for the rule, and its F is 0.926 against 0.855. Both rarely raise false
   alarms (0.003 and 0.005 per DMA-month).
2. **LightGBM is slightly better than sklearn gradient boosting** (0.926 vs 0.912, and 5× fewer
   false alarms). Logistic regression is clearly behind (0.864): the signal is non-linear,
   because event counts and work-order age interact.
3. **The current rule weights are off.** Optuna moved:
   * the pressure weight from 0.6 to **0.89**,
   * the half-life from 24 h to **12 h**,
   * work-order "full age" from 14 days to **3.3 days**,
   * the survey weight from 0.6 to 0.49, and the audit and review weights from 0.3 to about 0.04,
   * the threshold to a low **τ = 0.05** (any recent pressure event), with false alarms
     controlled by **3 days of persistence**.

   In other words, the rule works best as "pressure events on 3 consecutive days, or an open
   suspected-leak order", and meter audits and connection reviews should barely count.
4. **What the learned model uses** (largest logistic-regression coefficients): suspected-leak
   order open (+1.61) and its age (+1.09), pressure events in the last 3 days (+0.97),
   evening share (−0.67), and high-priority order open (−0.70; probably a generator artifact,
   not checked). `feed_stale` has almost no weight (−0.01). That's correct: staleness should
   lower confidence in fusion, not act as leak evidence.
5. **Hybrid is the most robust option.** Rule OR LightGBM keeps the timing of LightGBM and the
   rule's resistance to missing pressure data. This matches the brief's "hybrid rules +
   learned weights".

## 8. Recommendation for the backend (`backend/app/intel/hydraulic.py`)

* **Minimum, about 10 min of work:** keep the rule but change the constants to the tuned values
  in `results/best_params.json` (`PRESSURE_WEIGHT ≈ 0.9`, `ENDED_HALF_LIFE_HOURS = 12`,
  `WO_FULL_AGE_DAYS ≈ 3`, survey 0.5, audit and review ≈ 0.05). This alone makes the rule a
  0.855 F detector with 0.97 precision.
* **Better:** add LightGBM, trained offline on the tune seeds with the features above, and
  saved with its model version. Raise the hydraulic signal when **rule OR LightGBM** fires.
  * Explanations come from the rule part ("PE-… medium event 6 h ago, WO-8831 open 13 d").
  * LightGBM adds a probability and its top features.
* **Keep the feed logic as it is** (stale → frozen as-of time, offline → unavailable). The
  learned model must never run on an offline feed: fall back to the work-order part only and
  flag it for review.
* Lower hydraulic confidence when pressure events are sparse or delayed. §5 shows that missing
  events cost 0.03 F (the vote) to 0.09 F (logistic regression).

## 9. Limitations

* **Synthetic data with strong coupling** (§6). The absolute scores are optimistic.
* **Daily resolution.** The role in the platform works at minute level ("event open 3.5 h"),
  but the experiment scores one value per day.
* **Not evaluated:** SLA countdown (no timestamp in the source data), the "repair closes open
  pressure events" rule in `hydraulic.py`, and the scenario C feed JSON.
* **Learned models were trained on one generator's labels.** If the generator changes, or
  when real data arrives, retrain and re-check.
* **60 Optuna trials per model, no significance test.** LightGBM and the vote (0.926 vs 0.927)
  are a tie.
