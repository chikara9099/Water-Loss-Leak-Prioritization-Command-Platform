# Impact ranker (R4): rough scores

Quick run on 2026-12-04 using `quick_eval.py`. The platform is run once a day at 06:00, from 2025-09-10 to 2025-12-03,
with scenarios a–e and h loaded. That gives 83 days with at least one real leak.
Truth: `physical_leak_onset` rows in `data/labels/events.csv`, counted from 1 day after onset until repair.
**There are only 8 DMAs and 12 leaks, so expect about ±0.1.**

| Order the queue by | Hit@1 | Hit@3 | Recall@3 | MRR | Nuisance DMA in top 3 |
|---|---|---|---|---|---|
| **Current ranker (`rank_score`)** | 0.51 | 0.94 | 0.72 | 0.72 | 0.36 |
| Priority without confidence | 0.51 | 0.94 | 0.72 | 0.72 | 0.36 |
| Likelihood only | 0.51 | 0.94 | 0.72 | 0.72 | 0.37 |
| Consequence only | 0.43 | 0.87 | 0.51 | 0.62 | 0.47 |
| Loss volume only | **0.89** | **1.00** | **0.78** | **0.94** | 0.31 |
| Random | 0.29 | 0.66 | 0.37 | 0.52 | 0.46 |

Nuisance DMA = a DMA with billing, heat, feed or viral-report noise but no leak.

- **The ranker is clearly better than random.** On 94% of leak days a real leak is in the top 3.
  A leak is at #1 only about half the time.
- **Consequence and confidence change almost nothing.** The order is set by the fused likelihood.
- **Main error: DMA-GUL-014 stays at #1 after its leak was repaired.** Its hydraulic score stays near 0.36
  (pressure history and open work orders) and it has a hospital, so it outranks newer, smaller leaks.
  Examples: 10-20, when MOT-012 is leaking, and 11-20, when BRD-005, JTR-002 and MOT-012 are leaking.
- **Loss volume alone ranks better** (#1 correct 89% of the time). The temporal excess-loss signal is the
  sharpest evidence of a real leak.

## Suggested fixes (not tested)
- Let hydraulic evidence fade once its work order or leak is closed, or cap the hydraulic score when temporal is 0.
- Count loss volume in the likelihood as well, not only inside consequence.
- Check the result on more DMAs or seeds. 8 DMAs is too few to tune weights.
