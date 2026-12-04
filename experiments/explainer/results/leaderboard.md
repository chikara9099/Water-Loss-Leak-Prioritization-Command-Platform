# Explainer experiment leaderboard

tune seeds 1001-1030 (42480 DMA-days), test seeds 2001-2030 (42480 DMA-days), 30 Optuna trials per model and cause

## Test set

| model                                                            |   macro_F1 |   leak_F1 |   billing_F1 |   heat_F1 |   viral_F1 |   set_exact_cause_days |   leak+heat_exact |   leak_said_on_billing |   leak_said_on_viral |   leak_said_on_heat |   step_acc_cause_days |   field_crew_no_leak |
|:-----------------------------------------------------------------|-----------:|----------:|-------------:|----------:|-----------:|-----------------------:|------------------:|-----------------------:|---------------------:|--------------------:|----------------------:|---------------------:|
| rule (fusion-1.2 active_patterns)                                |      0.516 |     0.789 |        0.827 |     0.296 |      0.151 |                  0.506 |             0.141 |                  0.017 |                0.007 |               0.005 |                 0.756 |                0.006 |
| rule, actual fusion next_step                                    |      0.516 |     0.789 |        0.827 |     0.296 |      0.151 |                  0.506 |             0.141 |                  0.017 |                0.007 |               0.005 |                 0.744 |                0.013 |
| dtree                                                            |      0.887 |     0.908 |        0.96  |     0.756 |      0.925 |                  0.819 |             0.537 |                  0.014 |                0.007 |               0.003 |                 0.911 |                0.004 |
| logreg                                                           |      0.84  |     0.911 |        0.978 |     0.765 |      0.708 |                  0.824 |             0.618 |                  0.017 |                0     |               0.013 |                 0.917 |                0.008 |
| lgbm                                                             |      0.909 |     0.944 |        0.985 |     0.798 |      0.908 |                  0.868 |             0.666 |                  0.01  |                0     |               0.005 |                 0.944 |                0.003 |
| per-cause pick [leak:lgbm, billing:lgbm, heat:lgbm, viral:dtree] |      0.913 |     0.944 |        0.985 |     0.798 |      0.925 |                  0.87  |             0.666 |                  0.01  |                0     |               0.005 |                 0.946 |                0.003 |

## Test set with 2% metering noise

| model                                                            |   macro_F1 |   leak_F1 |   billing_F1 |   heat_F1 |   viral_F1 |   set_exact_cause_days |   leak+heat_exact |   leak_said_on_billing |   leak_said_on_viral |   leak_said_on_heat |   step_acc_cause_days |   field_crew_no_leak |
|:-----------------------------------------------------------------|-----------:|----------:|-------------:|----------:|-----------:|-----------------------:|------------------:|-----------------------:|---------------------:|--------------------:|----------------------:|---------------------:|
| rule (fusion-1.2 active_patterns)                                |      0.482 |     0.669 |        0.822 |     0.288 |      0.148 |                  0.431 |             0.097 |                  0.013 |                0.011 |               0.007 |                 0.676 |                0.008 |
| dtree                                                            |      0.845 |     0.855 |        0.888 |     0.72  |      0.915 |                  0.76  |             0.477 |                  0.007 |                0.011 |               0.011 |                 0.855 |                0.008 |
| logreg                                                           |      0.697 |     0.868 |        0.498 |     0.732 |      0.689 |                  0.74  |             0.551 |                  0.077 |                0     |               0.021 |                 0.842 |                0.014 |
| lgbm                                                             |      0.796 |     0.789 |        0.798 |     0.764 |      0.834 |                  0.784 |             0.606 |                  0.026 |                0.015 |               0.079 |                 0.883 |                0.053 |
| per-cause pick [leak:lgbm, billing:lgbm, heat:lgbm, viral:dtree] |      0.816 |     0.789 |        0.798 |     0.764 |      0.915 |                  0.788 |             0.606 |                  0.026 |                0.015 |               0.079 |                 0.887 |                0.053 |

## Per-cause P / R (test)

| model                                                            |   leak_P |   leak_R |   billing_P |   billing_R |   heat_P |   heat_R |   viral_P |   viral_R |
|:-----------------------------------------------------------------|---------:|---------:|------------:|------------:|---------:|---------:|----------:|----------:|
| rule (fusion-1.2 active_patterns)                                |    0.949 |    0.676 |       1     |       0.705 |    0.326 |    0.271 |     0.275 |     0.104 |
| rule, actual fusion next_step                                    |    0.949 |    0.676 |       1     |       0.705 |    0.326 |    0.271 |     0.275 |     0.104 |
| dtree                                                            |    0.97  |    0.854 |       0.991 |       0.931 |    0.732 |    0.781 |     0.89  |     0.963 |
| logreg                                                           |    0.945 |    0.88  |       0.989 |       0.967 |    0.76  |    0.771 |     0.783 |     0.646 |
| lgbm                                                             |    0.978 |    0.913 |       0.992 |       0.978 |    0.787 |    0.809 |     0.955 |     0.866 |
| per-cause pick [leak:lgbm, billing:lgbm, heat:lgbm, viral:dtree] |    0.978 |    0.913 |       0.992 |       0.978 |    0.787 |    0.809 |     0.89  |     0.963 |

## Weather ablation (heat, time split)

| features               | cause   |    F1 |     P |     R |   test_positives |
|:-----------------------|:--------|------:|------:|------:|-----------------:|
| rule                   | heat    | 0.251 | 0.275 | 0.231 |             1230 |
| role outputs           | heat    | 0.746 | 0.868 | 0.654 |             1230 |
| role outputs + weather | heat    | 0.451 | 0.439 | 0.463 |             1230 |

## Faithfulness: flip rate after removing the top-k evidence fields

|                                 |     1 |     2 |     3 |
|:--------------------------------|------:|------:|------:|
| ('lgbm', 'TreeSHAP')            | 0.581 | 0.82  | 0.867 |
| ('lgbm', 'global importance')   | 0.484 | 0.492 | 0.741 |
| ('lgbm', 'random')              | 0.039 | 0.079 | 0.114 |
| ('logreg', 'LR coef x value')   | 0.633 | 0.878 | 0.944 |
| ('logreg', 'global importance') | 0.48  | 0.511 | 0.465 |
| ('logreg', 'random')            | 0.038 | 0.068 | 0.093 |

## Faithfulness: mean probability drop

|                                 |     1 |     2 |     3 |
|:--------------------------------|------:|------:|------:|
| ('lgbm', 'TreeSHAP')            | 0.641 | 0.767 | 0.811 |
| ('lgbm', 'global importance')   | 0.538 | 0.556 | 0.68  |
| ('lgbm', 'random')              | 0.031 | 0.063 | 0.087 |
| ('logreg', 'LR coef x value')   | 0.487 | 0.754 | 0.831 |
| ('logreg', 'global importance') | 0.348 | 0.426 | 0.336 |
| ('logreg', 'random')            | 0.026 | 0.044 | 0.062 |

## Grounding audit of explain-1.0

```
{
  "alerts": 1280,
  "numbers": 8078,
  "stored_numeric": 7506,
  "stored_or_role_text": 8024,
  "cited_field": 2939,
  "ungrounded_examples": {
    "Caveat: Baseline is mostly generated history (N of N days)": 454,
    "PRIORITY CASE: DMA-MDP-N | Rank #N": 8,
    "মিরপুর N এলাকায় গত N ঘণ্টায় ময়লা পানির Nটি আলাদা অভিযোগ এসেছে (মোট ": 16,
    "Evidence: N distinct report (N raw) in Nh, mostly dirty water": 16,
    "জনসন রোড এলাকায় গত N ঘণ্টায় ময়লা পানির Nটি আলাদা অভিযোগ এসেছে (মোট ": 16,
    "Evidence: night flow +N% vs Nd baseline; N distinct report (N raw) in ": 8,
    "মিরপুর N এলাকায় গত N ঘণ্টায় পানির চাপ কম থাকার Nটি আলাদা অভিযোগ এসেছ": 8,
    "ধানমন্ডি N এলাকায় গত N ঘণ্টায় পানি না আসার Nটি আলাদা অভিযোগ এসেছে (ম": 6,
    "Evidence: N distinct reports (N raw) in Nh, mostly no water; N% of rep": 2,
    "Caveat: Pressure feed offline since N-N-NTN:N:NZ: hydraulic role left ": 2,
    "Caveat: Metric readings flagged stale since N-N-NTN:N:NZ: showing last": 16,
    "Caveat: Pressure feed stale since N-N-NTN:N:NZ (NhNm): pressure factor": 18,
    "Evidence: N distinct reports (N raw) in Nh, mostly low pressure; N% of": 1,
    "বেড়িবাঁধ এলাকায় গত N ঘণ্টায় পানির চাপ কম থাকার Nটি আলাদা অভিযোগ এসে": 1
  },
  "clean_alerts_flagged": {
    "G1@0": 27,
    "G2@0": 27,
    "G2@1": 8
  }
}
```

## Hallucination injection: share flagged

|                                |   G1@0 |   G1@1 |   G2@0 |   G2@1 |   none |   n |
|:-------------------------------|-------:|-------:|-------:|-------:|-------:|----:|
| ('test', 'clean')              |  0.022 |  0.006 |  0.022 |  0.006 |      0 | 640 |
| ('test', 'drop_review_flag')   |  0.008 |  0     |  1     |  1     |      0 | 133 |
| ('test', 'fabricated_reading') |  0.933 |  0.852 |  0.933 |  0.852 |      0 | 640 |
| ('test', 'num_shift_bn')       |  0.561 |  0.335 |  0.561 |  0.335 |      0 | 155 |
| ('test', 'num_shift_en')       |  0.67  |  0.455 |  0.67  |  0.455 |      0 | 640 |
| ('test', 'overclaim_band')     |  0.826 |  0.542 |  1     |  1     |      0 | 144 |
| ('test', 'unsafe_wording')     |  0.022 |  0.006 |  1     |  1     |      0 | 640 |
| ('test', 'wrong_step')         |  0.022 |  0.006 |  1     |  1     |      0 | 640 |
| ('tune', 'clean')              |  0.02  |  0.006 |  0.02  |  0.006 |      0 | 640 |
| ('tune', 'drop_review_flag')   |  0.011 |  0     |  1     |  1     |      0 |  95 |
| ('tune', 'fabricated_reading') |  0.925 |  0.823 |  0.925 |  0.823 |      0 | 640 |
| ('tune', 'num_shift_bn')       |  0.571 |  0.286 |  0.571 |  0.286 |      0 | 154 |
| ('tune', 'num_shift_en')       |  0.655 |  0.462 |  0.655 |  0.462 |      0 | 640 |
| ('tune', 'overclaim_band')     |  0.79  |  0.543 |  1     |  1     |      0 | 105 |
| ('tune', 'unsafe_wording')     |  0.02  |  0.006 |  1     |  1     |      0 | 640 |
| ('tune', 'wrong_step')         |  0.02  |  0.006 |  1     |  1     |      0 | 640 |
