# Experiment: the Explanation role (and the fusion policy behind it)

**Questions.** The brief lists an optional fifth role, *Explanation: template or RAG/LLM bound to
stored metrics (do not invent readings)*, and asks every alert to show its evidence, where signals
disagree, the alternatives considered, and what humans still decide. We tested three things:

1. **Cause attribution.** Is the alert's "Pattern / Alternatives considered" line (the fusion
   field `active_patterns`) right? We compared the current rule with learned explainers.
2. **Faithfulness.** When an explainer lists its top evidence fields, do those fields really drive
   its decision?
3. **Grounding.** Does every number in an alert come from a stored field, and would a guard catch
   an explainer (template or LLM) that invents, shifts or over-claims?

Scoring the explainer against ground truth also scores the fusion policy, so a fourth part tests
fusion's next-step and confidence outputs (§8). That part led to **fusion-1.2**.

**Short answer.**

* **The current rule names the right cause on only half of the days that have one** (macro F1
  0.52). It is precise on leaks (0.95) and billing (1.00), but it misses a third of leak days. It
  finds only 27% of heat-demand days and 10% of viral report bursts. **LightGBM over the stored role
  outputs reaches macro F1 0.91** with the same or better precision on every cause.
* **Heat needs city-wide context.** A heat wave raises demand in every DMA at once, so a DMA-only
  view cannot tell heat from local demand. A two-line rule ("≥ 50% of the other DMAs and the city
  median both show consumption up ≥ 5%") lifts heat F1 from 0.30 to 0.72 on unseen seeds. A weather
  feed did *not* help (§3.4).
* **Per-item attributions are faithful.** Removing the single top TreeSHAP field flips 58% of
  LightGBM's decisions; removing a random field flips 4%. So per-item TreeSHAP (or coefficient ×
  value for a linear model) can be shown as "why", but a global importance list cannot (§4).
* **explain-1.0 does not invent readings, but it computes some numbers itself.** 99.3% of the 8,078
  numbers in 1,280 alerts trace to a stored value. The rest are numbers the template derives on the
  fly ("in 9h", report counts in the last 12 h) and are stored nowhere. Only 36% of the numbers can
  be traced through `cited_fields`. A guard checks numbers, wording, confidence band, review flag and
  next step. It catches 100% of unsafe wording, wrong steps, over-claimed bands and dropped review
  flags, and 93% of invented readings. It catches only 56–67% of shifted numbers, because a shifted
  value often matches some other stored number (§5).
* **Fusion fixes now in the backend (fusion-1.2):**
  * The old `confidence` did not separate right from wrong field calls (ROC-AUC 0.475). The
    calibrated version scores **0.728**, and high-band field calls are right 94.6% of the time.
  * Acoustic crews now go to **65% of leak days** (was 24%) at 98.7% precision.
  * Billing-masked leaks: 41% now get a field check (was 27%). §8.
* **Bug found by the replay** (now fixed, hydraulic-1.5). With no feed file, a DMA whose first
  known pressure event said `stale` crashed fusion (`None // 60`), which `POST /score` would have
  returned as a 500. §9.

**Read §6 before using the numbers:** the labels come from our own generator, and some of what the
learned explainers pick up is the generator's design.

* Script: `experiments/explainer/run_experiment.py`. Grounding guard:
  `experiments/explainer/grounding.py` (pure Python, importable by the backend). Fusion scoring and
  calibration fit: `experiments/fusion_policy/run_eval.py`.
* Results: `experiments/explainer/results/` (`leaderboard.md` / `.csv`, `leaderboard_noisy.csv`,
  `best_params.json`, `dtree_rules.txt`, `shap_top_features.json`, `faithfulness.csv`,
  `weather_ablation.csv`, `grounding_audit.json`, `grounding_injection.csv`, `optuna_trials_*.csv`,
  `knn_partial/`, `run_meta.json`, `run_log.txt`) and `experiments/fusion_policy/results/`
  (`eval_fusion-1.1.json`, `eval_fusion-1.2.json`, `confidence_calibration.json`)

```bash
pip install -r requirements-datagen.txt -r requirements-experiments.txt -r backend/requirements.txt
python experiments/explainer/run_experiment.py            # full run, ~25 min on CPU (replay ~5 min of it)
python experiments/explainer/run_experiment.py --quick    # smoke test, ~2 min
python experiments/explainer/run_experiment.py --with-knn # adds kNN case retrieval (+~35 min)
python experiments/fusion_policy/run_eval.py --tag fusion-1.2          # score the replay in the cache
python experiments/fusion_policy/run_eval.py --tag fusion-1.2 --fit    # also refit the calibration
```

## 1. Data: the real pipeline, replayed day by day

The seeds are the same as in the temporal and hydraulic experiments (`EXPERIMENT_TEMPORAL.md` §1):
30 tune seeds (1001–1030) and 30 test seeds (2001–2030). Each seed is a full 180-day `datagen`
build of the 8 DMAs with its own random leaks, billing batches, heat spells, report bursts and
feed faults. They are **not** different cities: they are independent synthetic histories of the
same network.

**Difference from the other experiments:** the explainer's inputs are the *outputs of the other
roles*, so we run **the real backend** (`app.intel.pipeline.run`: temporal, hydraulic, reports,
fusion) at 23:59 UTC of every day of every seed. Only what was known at that moment is passed in:

* rows with a later timestamp are dropped
* a pressure event that ends later is still open
* a work order that closes later is still open, with no resolution

The first 7 days of each seed are warm-up.

| Set | Seeds | DMA-days | Leak | Billing | Heat | Viral | Leak + heat |
|---|---|---|---|---|---|---|---|
| tune | 1001–1030 | 42,480 | 5,906 | 2,031 | 3,630 | 267 | 544 |
| test | 2001–2030 | 42,480 | 5,742 | 1,999 | 3,630 | 268 | 497 |
| test_noisy | test with metered consumption × exp(N(0, 0.02)), re-replayed | 42,480 | same | same | same | same | same |

Replays are cached in `experiments/explainer/.cache/seed*_d180.pkl` (gitignored). The fusion
scores in §8 read the same files.

**Labels** come from `labels/events.csv` and are used only as targets and for scoring:

| Cause | Active on a DMA-day when… |
|---|---|
| `physical_leak` | a `physical_leak_onset` window covers ≥ 6 h of the day |
| `billing_batch_artifact` | a billing event covers ≥ 6 h, plus the day before when `pre_dip_day` |
| `heat_demand_surge` | a heat event covers ≥ 6 h |
| `unverified_complaints` | a `viral_report_burst` started in the 48 h before 23:59 (reports are scored for days) |

The billing labels are not the `billing_batch` flag: 29.5% of labelled billing days (test) carry no flag.

## 2. Explainers compared

All learned explainers see **46 numbers taken only from the stored role outputs**:

| Source | Features |
|---|---|
| R1 temporal | score, night-flow / consumption % and z, jump %, excess loss share, inflow %, negative loss, day change (demand / loss share), detector alarms, z mean, CUSUM, effect, small effect, flags (billing, stale, estimated / interpolated), pattern one-hot |
| R2 hydraulic | score, pressure score, work-order score, open orders, oldest open suspected-leak order |
| R3 reports | score, raw count, distinct count, incidents, effective weight, social share |
| Fusion | likelihood, confidence, rule F1 fired |
| City context | share of the *other* DMAs with consumption ≥ +5% today, city median consumption %, city median night-flow % |

There are no dates, no DMA ids and no labels. Weather is tested separately (§3.4).

| Explainer | What it is | Tuned (Optuna TPE, seed 7, 30 trials per cause) |
|---|---|---|
| **Rule** | `fusion.active_patterns`: the current backend (temporal pattern + F2 billing + F1 report-driven, fusion-1.2) | not tuned |
| **Decision tree** | one shallow tree per cause; its rules can be printed as the explanation (`dtree_rules.txt`) | depth 2–5, min leaf, class weight |
| **Logistic regression** | standardised features; attribution = coefficient × standardised value | C, class weight |
| **LightGBM** | one model per cause; attribution = TreeSHAP (`pred_contrib`) | 8 parameters (`best_params.json`) |
| **kNN case retrieval** | "this looks like these past days"; the case memory would be closed work orders and documented false positives | k, weights. **Dropped**, see below |
| **Per-cause pick** | for each cause, the explainer with the best tune score (rule included) | chosen on tune |

* Every learned score is **out-of-fold** on tune (3 folds, whole seeds held out). The alarm
  threshold maximises the out-of-fold F1. Each model is then refit on all 30 tune seeds and
  applied once to test.
* **kNN was dropped** after it was tuned. On the tune out-of-fold F1 it trailed LightGBM on every
  cause: leak 0.917 vs 0.946, billing 0.965 vs 0.987, heat 0.769 vs 0.834, viral 0.783 vs 0.873. It
  also cost ~35 min of the run (`results/knn_partial/`). Note that these kNN scores come from a run
  on the backend before fusion-1.2. `--with-knn` brings it back.

**Metrics** are per DMA-day and multi-label, since more than one cause can be active:

* per-cause precision, recall and F1, and the macro F1 over the 4 causes
* **set exact**: the predicted cause set equals the true set, on days with a cause
* **leak + heat exact**: the scenario D case
* **misattribution**: a leak claimed on a billing-only, viral-only or heat-only day
* **step accuracy**: each cause set is mapped to a safe step by one fixed policy, the same for every
  explainer. Leak → acoustic survey, else billing → data review, else viral → call back, else
  monitor.
* **field crew on no-leak days**

## 3. Cause attribution results

### 3.1 Test set (30 unseen seeds)

| Explainer | Macro F1 | Leak | Billing | Heat | Viral | Set exact | Leak + heat exact | Step acc. | Field crew, no leak |
|---|---|---|---|---|---|---|---|---|---|
| Per-cause pick (LightGBM; tree for viral) | **0.913** | **0.944** | **0.985** | **0.798** | **0.925** | **0.870** | **0.666** | **0.946** | **0.003** |
| LightGBM | 0.909 | **0.944** | **0.985** | **0.798** | 0.908 | 0.868 | **0.666** | 0.944 | **0.003** |
| Decision tree | 0.887 | 0.908 | 0.960 | 0.756 | **0.925** | 0.819 | 0.537 | 0.911 | 0.004 |
| Logistic regression | 0.840 | 0.911 | 0.978 | 0.765 | 0.708 | 0.824 | 0.618 | 0.917 | 0.008 |
| **Rule (current backend)** | 0.516 | 0.789 | 0.827 | 0.296 | 0.151 | 0.506 | 0.141 | 0.756 | 0.006 |

| Explainer | Leak P / R | Billing P / R | Heat P / R | Viral P / R |
|---|---|---|---|---|
| LightGBM | 0.978 / 0.913 | 0.992 / 0.978 | 0.787 / 0.809 | 0.955 / 0.866 |
| Decision tree | 0.970 / 0.854 | 0.991 / 0.931 | 0.732 / 0.781 | 0.890 / 0.963 |
| Rule | 0.949 / 0.676 | **1.000** / 0.705 | 0.326 / 0.271 | 0.275 / 0.104 |

None of the explainers blames a leak on a billing, viral or heat day more than 1.7% of the time;
the rule is no safer than LightGBM on this.

### 3.2 Stress test: 2% metering noise (models not re-tuned)

| Explainer | Macro F1 | Leak | Billing | Heat | Viral | Field crew, no leak | Leak claimed on heat days |
|---|---|---|---|---|---|---|---|
| Decision tree | **0.845** | **0.855** | **0.888** | 0.720 | **0.915** | 0.008 | 0.011 |
| LightGBM | 0.796 | 0.789 | 0.798 | **0.764** | 0.834 | **0.053** | **0.079** |
| Logistic regression | 0.697 | 0.868 | 0.498 | 0.732 | 0.689 | 0.014 | 0.021 |
| Rule | 0.482 | 0.669 | 0.822 | 0.288 | 0.148 | 0.008 | 0.007 |

**Under noise LightGBM becomes unsafe.** Its false field calls on no-leak days go up 18× (0.3% to
5.3%), and it claims a leak on 8% of heat days. Its thresholds sit on the clean data's sharp edges.
The decision tree loses less (0.887 → 0.845) and keeps false calls at 0.8%. Logistic regression's
billing F1 halves, because noisy consumption looks like the billing signature.

### 3.3 What the explainers use (mean TreeSHAP over LightGBM's positive calls, test)

| Cause | Top evidence fields |
|---|---|
| Leak | oldest open suspected-leak work order age, likelihood, hydraulic score, excess loss share, pressure score |
| Billing | `billing_batch` flag, temporal pattern none, day-change loss share (loss drops when meters jump), pattern billing |
| Heat | **city median consumption %**, **share of other DMAs with consumption up**, inflow %, confidence, consumption % |
| Viral | raw report count, social share, likelihood, report score, distinct count |

Heat is decided almost entirely by the **city context**. That is why the rule (DMA-only) finds 27%
of heat days. A plain rule on the same two fields (≥ 50% of the other DMAs and the city median both
≥ +5%), tuned on the tune seeds, gets **heat F1 0.721** on test (P 0.676, R 0.771): almost
LightGBM's 0.798, with no model at all.

### 3.4 Weather ablation: does a weather feed help with heat?

The heat spells fall on the **same calendar days in every seed** (real Open-Meteo weather drives
the generator). Weather features would therefore memorise dates across a seed split. So this
ablation uses a **time split**: train on tune days before 2025-09-20 (spells in June and early
September), test on test days from 2025-09-20 (spells in late October and December).

| Inputs (LightGBM, heat only) | F1 | P | R |
|---|---|---|---|
| Rule | 0.251 | 0.275 | 0.231 |
| Role outputs (incl. city context) | **0.746** | **0.868** | **0.654** |
| Role outputs + Dhaka tmax anomaly (1-day, 3-day) | 0.451 | 0.439 | 0.463 |

Adding weather **hurts** (0.746 → 0.451). With only two training spells, the model learns those
spells' temperatures, and later spells are milder relative to their 30-day baseline. City-wide
demand is the better heat signal: it measures the effect directly, needs no external feed, and
generalises across spells.

## 4. Faithfulness: is the listed evidence really the reason?

This is a deletion test on up to 1,500 positive calls per cause on the test set. We replace the top-k
fields named by each attribution method with a neutral value (the training median of negative
days) and count how often the decision flips below its threshold.

| Model, attribution | Remove top 1 | Top 2 | Top 3 |
|---|---|---|---|
| LightGBM, **TreeSHAP (per item)** | **0.581** | **0.820** | 0.867 |
| LightGBM, global gain importance | 0.484 | 0.492 | 0.741 |
| LightGBM, random fields | 0.039 | 0.079 | 0.114 |
| Logistic regression, **coefficient × value (per item)** | **0.633** | **0.878** | **0.944** |
| Logistic regression, global \|coefficient\| | 0.480 | 0.511 | 0.465 |
| Logistic regression, random fields | 0.038 | 0.068 | 0.093 |

Per-item attributions are 15× more decisive than random fields, and clearly beat a global ranking.
So "Evidence: the three fields that drove this call" can be computed per alert and shown honestly.
A fixed "important features" list cannot.

## 5. Grounding: does the alert text invent anything?

### 5.1 Audit of explain-1.0

The audit covers 1,280 alerts: the committed `data/` plus every Data_Pack scenario (baseline, A, B,
C, D, E, holdout, B + C), each at 20 times between 11-29 and 12-03 (every 6 h). It extracts every
number in the English and Bangla text. Bangla digits are converted, and DMA ids, work-order ids and
timestamps are removed first. Each number is then traced to the stored item and role outputs.

| Numbers in alerts | 8,078 |
|---|---|
| equal to a stored **numeric** field (at the shown precision) | 7,506 (92.9%) |
| … or to a number a role wrote into its own evidence / caveat text | 8,024 (99.3%) |
| resolvable through the alert's own `cited_fields` | 2,939 (36.4%) |

The 54 numbers that trace to nothing stored are values **the template computes itself**:

* the hours since the first recent report ("in 9h")
* the 12-hour distinct / raw report counts, whose `cited_fields` entry is a description
  (`reports.messages[first_ts within 12h]`), not a path
* "N of 28 days" in the generated-history caveat, which fusion derives as `round(share × days)`

None is invented, but none can be checked afterwards either.

### 5.2 Hallucination injection

Each alert was corrupted in seven ways, and four guards were checked on the result
(`grounding.check_alert`):

* **G1:** every number equals a stored value
* **G2:** G1, plus the banned-word list (theft / illegal / fraud / চুরি / অবৈধ …), plus the text's
  confidence band, review flag and next step must match the item
* **@0 / @1:** exact match / ±1 unit of the last digit shown

Tolerance was chosen on scenarios base / A / B / D and is reported on C / E / holdout / B + C.

| Test split, share flagged | G1@0 | G2@0 | G2@1 | n |
|---|---|---|---|---|
| **clean alerts (false flags)** | 2.2% | 2.2% | **0.6%** | 640 |
| invented reading ("pressure fell to N kPa") | 93% | 93% | 85% | 640 |
| one number shifted 15–60%, English | 67% | 67% | 46% | 640 |
| one number shifted, Bangla | 56% | 56% | 34% | 155 |
| over-claimed band ("high" on a medium/low item) | 83% | **100%** | **100%** | 144 |
| "review required" removed | 1% | **100%** | **100%** | 133 |
| unsafe wording (EN or BN) | 2% | **100%** | **100%** | 640 |
| wrong next step / "Excavate immediately" | 2% | **100%** | **100%** | 640 |

* The **consistency and wording checks (G2) are complete**: every unsafe, over-claimed or
  wrong-step alert is caught.
* **The number check is the weak part.** A shifted number often equals *some other* stored value.
  The whitelist holds every number in the item and role outputs, so it is loose, and the ±1
  tolerance makes this worse.
* The only clean alerts G2@0 flags are those with template-derived numbers (§5.1). That false-flag
  rate is a property of explain-1.0, not noise in the guard.

## 6. Read this before trusting the numbers

* **The labels are the generator's.** The learned explainers beat the rule partly by learning how
  `datagen` makes events. For example, leaks come with a suspected-leak work order 85% of the time
  (`EXPERIMENT_HYDRAULIC.md` §6), which is why work-order age tops the leak attributions. Viral
  bursts come in tight clusters of social posts. Real data will be messier.
* **Heat is city-wide by construction.** The generator applies a heat spell to every DMA. That
  real heat waves are city-wide is plausible, but how strongly they move every DMA together is set
  by the generator.
* **Viral bursts are rare:** 268 test days, from 5 bursts per seed (150 in all). Viral scores move
  between runs. The decision tree's viral F1 was 0.70 in a run on the backend before fusion-1.2.
* **Clean vs noisy.** The generator's consumption is very clean (`EXPERIMENT_TEMPORAL.md` §4).
  §3.2 shows the learned explainers' margin depends on that, and LightGBM's safety breaks under
  noise.
* **No LLM was run.** The brief allows "RAG/LLM bound to stored metrics", and this is CPU-only with
  no local model. §5 shows what a guard catches if one is added, not how an LLM would write.

## 7. What went into the backend

1. **Implemented: advisory LightGBM model check with per-item TreeSHAP** (`explainer-lgbm-1.0`,
   `backend/app/intel/explainer_model.py`, trained by `scripts/train_explainer.py` with the tuned
   parameters above; fusion rule F9, `docs/FUSION_POLICY.md` §5a).
   * **Advisory only.** LightGBM is the most accurate explainer on clean data (§3.1) but the least
     safe under noise (§3.2). So it never picks the causes, step or rank. It only shows
     probabilities and evidence, and forces review on a clear disagreement with the rules.
   * **Work-order features removed.** With them in, the top leak feature was "age of the open
     suspected-leak work order". That flagged WO-9155, which contract C09 says is *not* leak
     evidence, as a leak at p 0.86. Without them: leak F1 0.944 → 0.936, and WO-9155 shows "no cause
     flagged".
   * **F9 evidence.** On the test seeds F9 would fire on 4.6% of DMA-days. When it fires, the model
     is right 93–99.6% of the time and the rules almost never are.
   * **The rest is unchanged.** The model sees only stored role outputs, and the backend computes
     exactly the experiment's features (checked: 1,880 values, 0 mismatches). Every number in the
     "Model check" line passes the grounding guard (48 demo alerts, 0 flags).
2. **Still recommended, not yet done:**
   * Add the city-wide demand check to the *rule* (§3.3), so the alert's cause list itself gets heat
     right (F1 0.30 → 0.72), not only the advisory line.
   * Make the template emit a **fact sheet** of every number it prints, with its source. That closes
     the shifted-number gap in §5.2 and completes `cited_fields`.
   * Run `grounding.check_alert(…, level="G2")` before an alert is served. This is required before
     any LLM wording is added.
   * The decision tree remains the robust alternative if the advisory model must ever become
     decisive (§3.2).

## 8. Fusion policy: what the replay showed, and fusion-1.2

The same replay holds every fusion output (likelihood, confidence, next step, rules fired) for every
test DMA-day, so the policy can be scored against what really happened
(`experiments/fusion_policy/run_eval.py`). Fusion-1.1 and 1.2 were each replayed on the merged
backend (hydraulic-1.5, reports-1.2).

| Test set (42,480 DMA-days, 5,742 leak days) | fusion-1.1 | **fusion-1.2** |
|---|---|---|
| Likelihood ranks leak days first: PR-AUC / ROC-AUC | 0.882 / 0.953 | 0.882 / 0.953 (unchanged) |
| Leak days given an acoustic crew | 23.6% | **65.4%** |
| Acoustic crew precision | 99.9% | 98.7% |
| Acoustic crew F1 | 0.382 | **0.787** |
| Leak days given any field check | 71.5% | 72.2% |
| Field-check precision / F1 | 89.5% / 0.795 | 89.5% / 0.799 |
| Field checks on no-leak days | 1.3% | 1.3% |
| **Confidence separates right from wrong field calls (ROC-AUC)** | 0.475 | **0.728** |
| Field calls in the high band: share right | 89.4% | **94.6%** |
| Field calls in the medium band: share right | 88.2% | 66.1% |
| Billing + leak days given a field check | 27.1% | **41.3%** |
| Rule F1 fired: on viral bursts / on real early leaks | 27.5% / 66.7% | same (only the wording changed) |

**Why AUC for likelihood and confidence, and precision / recall for steps.**
* Likelihood and confidence are scores, so the question is whether they *order* cases correctly,
  at any cut-off. AUC answers that. PR-AUC is used for likelihood because only 13.5% of days are
  leak days.
* The next step is a yes/no decision, so it gets precision and recall. They are reported
  separately because the two errors cost different things (a wasted crew vs a leak left running).
* F1 is listed for reference. On its own it would hide the trade in the acoustic row: 1.2 pays
  1.2 points of precision for 42 points of recall.

**What changed in fusion-1.2** (`backend/app/intel/fusion.py`, all thresholds chosen on the tune
seeds only):

1. **Confidence = min(data_quality, evidence_certainty).** The old confidence measured only the
   data: history, staleness, conflicts, missing roles. A fresh but ambiguous signal could show as
   "high", and the low band was the *most* precise. Now `p_leak` = isotonic P(leak | likelihood),
   fitted on the tune seeds (`confidence_calibration.json`). `evidence_certainty = max(p, 1 − p)`.
   All the old caps still apply through `data_quality` (stale ≤ 0.60, conflict ≤ 0.55, F7 ≤ 0.40,
   generated baseline ≤ 0.85).
2. **Acoustic crew from likelihood 0.30** (was 0.50) when R1 says leak. This is the knee on the tune
   seeds: below 0.30 precision falls with no recall gain.
3. **F8: billing batch, but night flow is up.** A billing batch moves metered consumption, never
   night flow. On such days (R1's own test: z ≥ 3 and ≥ +5%), 87% were real leaks on the tune seeds.
   F8 sends a pressure survey (alternatives: data review, monitor), adds `physical_leak` to
   `active_patterns`, and shows "signals disagree".
4. **F1 wording:** the meters "do not show it yet". Two-thirds of F1 days were early real leaks,
   not false alarms. The action is unchanged (call back first).

**Not changed, and why:**
* **Role weights.** A logistic stacker over the three role scores reaches PR-AUC 0.911 (vs 0.882),
  but it wants the hydraulic weight above the temporal one. That comes from the generator tying
  work orders and pressure events to leaks, so we keep `WEIGHTS`.
* **Memory for long leaks.** 24% of leak days are still on "monitor", half of them day 8+ of a long
  leak that R1 has stopped flagging. A simple "stay on alert for 7 days" rule cut field-call
  precision from 0.90 to 0.53. The right fix is memory tied to an open case or work order that ends
  on a `leak_repaired` closure. It cannot be tested fairly on this generator.

Demo impact: same ranks and next steps in every Data_Pack scenario. Scenario E's GUL-014 goes from
high to medium confidence after its repair, because its remaining likelihood is now honestly
ambiguous.

## 9. Bug found by the replay (fixed in hydraulic-1.5)

With no feed file, `hydraulic.feed_for_dma` took the feed status from the DMA's **first** pressure
event. If that event said `stale`, `last_live_at` was `None`, so `stale_minutes` was `None`, and
`fusion.fuse_dma` crashed on `None // 60`. On the full demo files the first event is always `live`,
so the tests never hit it. Replaying day by day hit it at once, and a backend sending such a state
to `POST /score` would get a 500.

The fix:
* the **latest** event decides the status
* a non-live status on an event counts for 24 h only
* fusion shows "Pressure feed reported stale (last live time unknown)" instead of crashing

Regression tests are in `backend/tests/test_hydraulic.py`.

## 10. Limitations

* **Everything here is synthetic** (§6). Use these results to compare methods and pick thresholds,
  not as expected field performance.
* **Daily resolution.** The explainer is scored at 23:59 each day; the platform runs at minute
  level.
* **No LLM, and no RAG over real case notes**, was run. The kNN "case retrieval" stand-in was
  dropped (§2).
* **One Optuna study per model and cause (30 trials), no significance tests.** LightGBM vs the
  per-cause pick (0.909 vs 0.913) is a tie.
* **The grounding guard checks numbers, wording and consistency, not meaning.** A true number put
  in the wrong sentence ("night flow +18%" where loss is +18%) passes. Only the fact-sheet design
  in §7.4 would catch it.
* **The fusion calibration was fitted on one generator's labels.** Refit it
  (`run_eval.py --fit`) when the roles or the data change; `calibration_version` records which fit
  is live.
