"""Harness for Data_Pack/samples/holdout_injection.csv.

The file supplies only dma_id, ts, night_flow_kl_h and ground_truth_tag. To form
a complete dma_metrics record we supply the missing fields (assumptions, also in
docs/DATA_NOTE.md):
  * metered_consumption_kl = the DMA's last original metered consumption
    (a 1-day horizon; demand is assumed unchanged);
  * inflow_kl = last original inflow + 24 * (night-flow excess over the last
    original night flow) / 1.15, i.e. the extra night flow is treated as leak
    flow that runs ~15% higher at night than its daily mean (same factor as the
    generator). A night flow at or below the last value adds nothing;
  * data_quality_flags = ok; ground_truth_tag kept for evaluation only.
The completed rows are written to data/generated/holdout_injection_completed.csv
and are NOT merged into dma_metrics_extended.csv (they are a held-out test).
"""
from __future__ import annotations

import pandas as pd

from . import GENERATOR_VERSION
from .io import fmt, read_original, read_raw_csv
from .metrics import NIGHT_LEAK_FACTOR
from .paths import SAMPLES


def complete_holdout(seed: int) -> pd.DataFrame:
    hold = read_raw_csv(SAMPLES / "holdout_injection.csv")
    orig = read_original("dma_metrics")
    rows = []
    for r in hold.to_dict("records"):
        last = orig[(orig["dma_id"] == r["dma_id"]) & (orig["ts"] < r["ts"])].sort_values("ts").iloc[-1]
        nf = float(r["night_flow_kl_h"])
        excess = max(0.0, nf - float(last["night_flow_kl_h"])) * 24 / NIGHT_LEAK_FACTOR
        inflow = float(last["inflow_kl"]) + excess
        rows.append({"dma_id": r["dma_id"], "ts": r["ts"], "metered_consumption_kl": last["metered_consumption_kl"],
                     "night_flow_kl_h": r["night_flow_kl_h"], "inflow_kl": fmt(inflow, 1),
                     "data_quality_flags": "ok", "ground_truth_tag": r["ground_truth_tag"],
                     "source": "holdout_completed", "generator_version": GENERATOR_VERSION, "seed": str(seed)})
    return pd.DataFrame(rows)
