# Citizen reports (R3): rough model scores

Quick run on 2026-12-04, using `bench.py --quick`. Data: 302 labelled reports (`data/labels/report_labels.csv`).
5-fold CV grouped by cluster_id, one seed, logistic regression, C tuned by inner CV.
These are rough numbers: one seed, a small synthetic corpus, roughly ±0.03.
Raw output: `results_quick.json`.

## Intent classification (no_water / low_pressure / visible_leak / dirty_water / other)

| Model | Macro-F1 | Acc |
|---|---|---|
| Current rules (`symptom_of`) | 0.46 | 0.57 |
| TF-IDF char_wb(3,5), places masked | 0.85 | 0.89 |
| MiniLM-L12 (paraphrase-multilingual), masked | 0.80 | 0.82 |
| mpnet-base (paraphrase-multilingual), masked | 0.82 | 0.86 |
| e5-small (multilingual), masked | 0.87 | 0.91 |
| **TF-IDF char_wb(3,5) + mpnet-base** | **0.87** | **0.91** |
| TF-IDF char_wb(3,5) + MiniLM-L12 | 0.87 | 0.91 |
| TF-IDF char_wb(3,5) + e5-small | 0.87 | 0.91 |
| Zero-shot (no training), best = mpnet | 0.69 | 0.74 |

- Removing place names before classifying helps every model by +0.02 to +0.11. MiniLM gains the most.
- Domain shift, training on template text and testing on LLM text: TF-IDF 0.60, e5-small 0.55, TF-IDF+mpnet 0.62, MiniLM 0.35.
- Speed per report, single / batched: e5-small 14 / 5 ms, MiniLM 27 / 7 ms, mpnet 61 / 24 ms.

## Copy detection (same complaint, within 6 h)

All methods score about the same: AP 0.35–0.38, best F1 about 0.43–0.45. Most positive pairs are
different people describing the same leak in different words, and text similarity cannot tell those apart.
Near-copies such as viral reposts are caught by every method, including the current char-3-gram
TF-IDF at 0.8. In scenario B, every method links the 6 copies that use the same wording and misses
the cross-lingual ones, with no gain from embeddings at the thresholds chosen here.

## Recommendation

- **Intent:** use TF-IDF char_wb(3,5) with places masked, combined with **e5-small**, in one logistic
  regression. e5-small matches mpnet's accuracy but is 4x faster and smaller. TF-IDF alone (0.85)
  makes a good no-model fallback for the "model down" resilience demo.
- **Dedup:** keep the char TF-IDF copy grouping (it is fine for reposts). Do not swap it for embeddings.
- MiniLM-L12 was the weakest of the three embeddings here.
- Not tested, because they had not finished downloading: bge-m3, LaBSE, e5-base, Qwen3-Embedding-0.6B.

## Location (DMA) and language (rules, no models needed)

- **DMA:** the current `locate()` gets 96% right, with 5 wrong assignments. Every one of those is a case where
  `dma_id_hint` disagrees with the place named in the text. Matching on the text alone gets 98% right with
  0 wrong. Fix: when the text names one place with an exact match, trust it over the hint.
  The review flag catches only 41% of reports that should go to review (precision 78%).
- **Language:** the current rules get 96% right. A character TF-IDF classifier scores 100%, but the synthetic
  text makes that easy. The `language` column in the data is right 91% of the time.
