# Experiment: model selection for R1 (Temporal / NRW anomaly)

**Question:** which detector, or combination of detectors, should the backend use for the
temporal role: Baseline + Z-score, CUSUM, Isolation Forest, STL, or an ensemble?

**Short answer:** use **Z-score + CUSUM with an OR vote** (alarm if either fires). The
Optuna-weighted fusion of all four detectors is ahead by only 0.005 F on clean data and 0.002
F under metering noise, which is a tie. The vote is simpler, needs no Isolation Forest, and
every alarm can be explained with a baseline, a z-value and a running sum. **STL is clearly the
weakest model** (F 0.51) and Optuna gives it almost no weight in the fusion. Details are in
§6–7.

* Script: `experiments/temporal_anomaly/run_experiment.py`
* Results: `experiments/temporal_anomaly/results/` (`leaderboard.md`, `leaderboard.csv`,
  `best_params.json`, `optuna_trials_*.csv`, `run_meta.json`, `run_log.txt`)

```bash
pip install -r requirements-datagen.txt -r requirements-experiments.txt
python experiments/temporal_anomaly/run_experiment.py           # full run, ~2–5 min on CPU (STL refits run in parallel)
python experiments/temporal_anomaly/run_experiment.py --quick   # smoke test, ~15 s
# options: --tune-seeds 30 --test-seeds 30 --days 180 --trials 60
```

## 1. Data: why the experiment generates more data

The committed build (`data/generated`, seed 42, 90 days) has 8 DMAs × 90 days, but only
**9 generated leaks**. The generator places 0–2 leaks per DMA **no matter how many days** it
generates (checked: 90, 180 and 365 days all give 9 leaks). Its time split leaves 7 leaks
for training and **2 for testing**, both at 2% of inflow. A 2-event test set cannot rank five
models, and tuning on 7 leaks would overfit.

So the experiment builds **fresh datasets with the same generator**, one per seed:

| Set | Seeds | Days | DMA-days | Leaks | Used for |
|---|---|---|---|---|---|
| tune | 1001–1030 | 180 | 43,710 | 323 | Optuna objective, Isolation Forest fit |
| test | 2001–2030 | 180 | 43,710 | 308 | Final scores (never seen during tuning) |
| test_noisy | test + 2% metering noise | 180 | 43,710 | 308 | Robustness stress test (§4) |
| seed42 | committed `data/` | 90 (+ originals) | 737 | 11 | Sanity check on the data the backend uses |

* Every seed is `python -m datagen --out <cache> build --seed S --days 180 --mode public`,
  with the committed `data/external/derived` calibration copied in. Each build has the same
  calibration as `data/` (Yorkshire noise, BattLeDIM leak shapes, Yorkshire leak sizes,
  Open-Meteo weather) but its own random draws: different leaks, billing days, heat spells and
  feed faults. Each build takes about 1 s.
* The builds go to `experiments/temporal_anomaly/.cache/` (gitignored). **`data/` is never
  written.**
* Features come from `datagen.io.load_for_inference` (drops `ground_truth_tag`).
  `labels/events.csv` is read **only to score** the alarms.
* **180 days rather than 90** gives each series a long baseline and twice as many normal days
  on which a false alarm can happen.

## 2. Setup

### 2.1 Features (causal, per DMA)

For each day the baseline is the **median and IQR** (scale = IQR/1.349) of the previous `W`
days. It skips the last `gap` days and every row flagged `billing_batch`, `stale`,
`estimated` or `interpolated`. Scoring starts after 7 days of history. From this baseline:

* `z_nf`: night-flow z-score; `nf_pct`: relative night-flow change
* `z_loss`: z-score of apparent loss (`inflow_kl − metered_consumption_kl`); `loss_share`:
  excess loss as a share of baseline inflow. If inflow is missing, these fall back to night flow.
* `z_cons`, `cons_pct`: consumption (a demand signal, not a leak signal)
* `z_nf3`, `z_loss3`: 3-day rolling means

Scale floors (1% of the median for night flow and consumption, 0.5% of inflow for loss) stop
tiny noise from producing huge z-values.

### 2.2 Models and Optuna search spaces

| Model | Score | Tuned parameters |
|---|---|---|
| **Baseline + Z-score** | `combine(z_nf, z_loss)`; alarm if ≥ k, the effect size ≥ `min_eff`, and this holds for `persist` days in a row | W, combine ∈ {nf, loss, max, mean, min}, k, min_eff, persist |
| **CUSUM** | one-sided `S_t = max(0, S_{t−1} + clip(z_t) − k)`; alarm if `S_t ≥ h` | W, gap, combine, k (drift), h, z clip |
| **Isolation Forest** | `−score_samples` on the feature vector; alarm above the q-quantile of the training scores, with `persist` | W, gap, n_estimators, max_samples, max_features, feature set {leak, leak + demand}, directional (keep only increases), q, persist |
| **STL** (statsmodels, period 7) | Causal rolling STL refit every day on the previous W days (flagged rows forward-filled). Forecast for today = last trend + seasonal value of the same weekday. z = (today − forecast) / robust scale of the fit residuals, combined as for Z-score | W ∈ {28, 56}, combine, k, persist |
| **Vote ensemble** | k-of-n vote over the tuned, frozen base detectors | all 28 subset × k variants of the 4 detectors are scored on tune and the best is kept |
| **Weighted fusion** | weighted mean of each detector's `score / own threshold` (clipped to 0–4); alarm if ≥ τ for `persist` days | w_zscore, w_cusum, w_iforest, w_stl, τ, persist |

Optuna settings: TPE sampler (seed 7), 60 trials per study, objective maximised on the tune
set. Isolation Forest is fitted on the tune features without labels; Optuna only sees labels
through the objective. The ensembles are tuned after the base models are frozen (two stages).

### 2.3 Metrics (event level)

An operator cares about leaks found and alarms raised, not about single days, so scoring is
done on events and alarm episodes:

* **Alarm episode:** a run of consecutive alarm days in one DMA. It is a **true** episode if it
  touches a leak window, from 1 day before onset to 3 days after repair (to allow for baseline
  lag). Otherwise it is a false alarm.
* **Precision** = true episodes / all episodes.
* **Recall:** share of leaks with at least one alarm day inside the leak window.
* **Timely recall:** each detected leak earns `max(0, 1 − delay/14 days)`, so late detection
  counts for less.
* **Objective F** = harmonic mean of precision and timely recall. **This is what Optuna maximises.**
* Also reported: median delay, false alarms per DMA-month, the alarm rate on billing-artifact
  days and on heat-surge days (excluding leak days), day-level PR-AUC, and recall by leak size
  (peak as a share of inflow: < 3%, 3–8%, ≥ 8%).

## 3. Results: clean test set (308 leaks, 30 unseen seeds)

| Model | F | Precision | Recall | Timely recall | Median delay (d) | False alarms / DMA-month | Alarms on billing days | Alarms on heat days | Recall < 3% | 3–8% | ≥ 8% |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Weighted fusion (Z 0.44, CUSUM 0.89, IF 0.67, STL 0.03) | **0.856** | 0.955 | **0.955** | 0.776 | 2 | 0.010 | 9.4% | 9.2% | 0.90 | **0.97** | 0.98 |
| Vote 1-of-2 [Z-score + CUSUM] | 0.852 | 0.896 | **0.955** | **0.812** | **1** | 0.024 | 10.1% | 9.3% | **0.94** | 0.96 | 0.96 |
| CUSUM | 0.852 | **0.959** | 0.922 | 0.766 | **1** | **0.008** | 9.7% | 9.2% | 0.85 | 0.93 | 0.96 |
| Isolation Forest | 0.829 | 0.886 | 0.951 | 0.780 | 2 | 0.030 | 0.6% | 0.3% | 0.89 | 0.96 | **0.99** |
| Baseline + Z-score | 0.818 | 0.916 | 0.922 | 0.739 | 2 | 0.021 | **0.4%** | **0.2%** | 0.89 | 0.92 | 0.95 |
| STL | 0.507 | 0.506 | 0.607 | 0.508 | **1** | 0.142 | 0.5% | 0.5% | 0.20 | 0.60 | 0.92 |

Tune-set F was 0.85–0.88 for every model except STL (0.53), close to the test F, so the
tuning did not overfit badly. The top three models are within 0.005 F of each other. On 30 test seeds that gap is
about the size of seed-to-seed variation, so they should be treated as a tie on clean data.

## 4. Results: stress test with metering noise

**Why this test exists:** in the generator, apparent loss is very clean. On normal days its
SD is 1–4 kL, while a leak of 2% of inflow adds about 5–15 kL. Real daily consumption reads
are noisier (read timing, estimated reads). The stress test multiplies the test set's metered
consumption by `exp(N(0, 0.02))` (2% noise). It is evaluation only: the models are **not**
re-tuned.

| Model | F | Precision | Recall | Timely recall | False alarms / DMA-month | Recall < 3% |
|---|---|---|---|---|---|---|
| Weighted fusion | **0.753** | 0.943 | 0.844 | 0.626 | 0.012 | 0.59 |
| Vote 1-of-2 [Z-score + CUSUM] | 0.751 | 0.854 | 0.867 | 0.670 | 0.035 | 0.63 |
| CUSUM | 0.736 | **0.964** | 0.796 | 0.595 | **0.007** | 0.47 |
| Baseline + Z-score | 0.701 | 0.851 | 0.776 | 0.596 | 0.033 | 0.44 |
| Isolation Forest | 0.674 | 0.645 | **0.922** | **0.706** | 0.143 | **0.78** |
| STL | 0.423 | 0.461 | 0.490 | 0.391 | 0.137 | 0.10 |

All models lose most of their small-leak (< 3%) recall. Leaks ≥ 8% are still found (≥ 0.96
recall). **Isolation Forest falls apart under noise:** its false alarms rise 5× to 0.14 per
DMA-month, because its threshold is a fixed quantile of clean training scores.

## 5. Seed-42 sanity check (the committed data)

Across all of seed 42 (11 leaks, including the original Data_Pack GUL-014 and MDP-007 leaks),
the vote, CUSUM and weighted fusion each find 10/11 leaks with **zero** false alarms
(F 0.91–0.92). Z-score and Isolation Forest find 9/11, and STL finds 7/11 with false alarms (F 0.62). On the official holdout split (2 small
leaks), the CUSUM-based models find both and Z-score and Isolation Forest find one. With 2
events this is a sanity check only, not evidence for choosing a model.

## 6. Findings

1. **CUSUM is the strongest single model.** It accumulates evidence over days, so it catches
   incipient (ramping) leaks with a median delay of 1 day. The best setting uses
   `combine = min` (night flow **and** loss must both rise), a 56-day window, k ≈ 0.61 and h ≈ 2.3.
2. **Z-score is the best for artifacts but the weakest detector.** It alarms on only 0.4% of
   billing days and 0.2% of heat days, but misses more slow ramps. Optuna picked
   `combine = mean`, W = 21, k ≈ 1.65 and 2-day persistence. That is a much lower threshold
   than the backend's current `Z_LIMIT = 3`; the 2-day persistence does the false-alarm
   control instead.
3. **Combining helps a little; the combination rule matters more than adding models.** The
   OR vote of Z-score + CUSUM has the best timeliness and ties the four-model weighted fusion,
   on clean data (0.852 vs 0.856) and under noise (0.751 vs 0.753). The fusion needs all
   four detectors running, including Isolation Forest at weight 0.67.
4. **Isolation Forest is not robust here.** It is competitive on clean data and good at
   ignoring artifacts, but under noise its false-alarm rate rises 5×, and its score has no
   operator-readable meaning ("anomaly depth" rather than "+18% versus baseline").
5. **STL does not help on this data.** A first version that put today inside the STL fit
   scored F 0.37: STL's trend follows the last point of the window and absorbs a leak step,
   so only 5% of small leaks were caught. The fixed, forecast-based version (history-only fit)
   reaches F 0.51, still the lowest of all models, with 0.14 false alarms per DMA-month.
   Likely reasons, not confirmed: (a) in the generator only consumption has a weekly
   pattern; night flow and loss have none, so the seasonal term adds noise rather than
   removing it; (b) the residual scale comes from in-sample residuals, which understate
   forecast error. STL could still be useful on real data with strong weekly patterns or on
   sub-daily flow, but not as a leak detector here.
6. **CUSUM-based models alarm on 8–10% of billing and heat days, against < 1% for Z-score and
   Isolation Forest.** Their precision stays high, which suggests these alarms are mostly the
   CUSUM sum still decaying after a nearby leak rather than artifacts mistaken for leaks. **We
   have not confirmed this.** The backend should still label billing-flagged days with the
   artifact pattern (as `temporal.py` already does) instead of trusting the raw alarm.

## 7. Recommendation for the backend (`backend/app/intel/temporal.py`)

* **Detector:** OR vote of
  * Z-score: `W = 21`, score = mean of `z_nf` and `z_loss`, `k ≈ 1.65`, 2-day persistence
  * CUSUM: `W = 56`, `gap = 0`, z = min of `z_nf` and `z_loss`, `k ≈ 0.61`, `h ≈ 2.3`,
    z clip ≈ 6.9

  Exact values are in `results/best_params.json`.
* **Keep the explanations:** report the baseline, `z_nf` and `z_loss` from the Z-score part,
  and the "consecutive days above baseline / CUSUM sum" from the CUSUM part. This matches the
  evidence format in the brief ("+18% vs 28d baseline").
* **Keep the artifact and demand logic** from `temporal.py` (billing signature, demand surge,
  leak + demand) as the pattern label on top of the alarm.
* **Confidence:** lower confidence on small effects (< 3% of inflow). Under realistic noise
  these are found only 44–63% of the time.
* Isolation Forest can be a shadow signal for analysts, but should not drive the rank. Do
  not use STL as a detector.

## 8. Limitations

* **All data is synthetic**, from one generator. The tune and test seeds share calibration and
  generator logic, so the test measures generalisation to new random draws, **not** to real
  networks. Real-world performance will be lower; §4 shows how sensitive the results are to
  noise.
* **Leak sizes follow Yorkshire repairs** (median 4.7% of inflow). Real networks with more
  small background leaks would lower recall.
* **Daily data only.** Sub-daily night-flow minima would allow earlier detection.
* **The tolerance window (−1/+3 days) and the 14-day delay horizon are judgement calls.** They
  change absolute scores, not the ranking of the models.
* **No significance test.** The top three models on clean data are within 0.01 F, which
  should be read as a tie.
* **Isolation Forest was fitted once,** on the tuning seeds. A per-DMA or periodically
  refitted forest might hold up better under noise; this was not tested.
* **Optuna runs 60 trials per study.** More trials might move the parameters slightly. In the
  8-trial `--quick` run (4+4 seeds) the top three were the same, but Z-score and Isolation
  Forest swapped places.
* **STL was tried only in two windows (28 and 56 days) and non-robust mode** (robust STL is
  7× slower). STL residuals at the series end are less stable than in the middle.
