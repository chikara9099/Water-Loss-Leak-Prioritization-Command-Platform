"""CSV I/O helpers.

* Originals are read as raw strings (dtype=str, no NA parsing) so that their
  values are carried into the extended files unchanged.
* ``load_for_inference`` is the ONLY loader the platform should use for
  production logic: it drops ``ground_truth_tag`` and never touches
  ``data/labels/``.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable

import pandas as pd

from .paths import DEFAULT_OUT, SAMPLES, Layout

ORIGINAL_FILES = {
    "dma_master": "dma_master.csv",
    "dma_metrics": "dma_metrics.csv",
    "citizen_reports": "citizen_reports.csv",
    "work_orders": "work_orders.csv",
    "pressure_events": "pressure_events.csv",
    "critical_sites": "critical_sites.csv",
    "crews": "crews.csv",
    "landmark_gazetteer": "landmark_gazetteer.csv",
}

EXTENDED_FILES = {
    "dma_metrics": "dma_metrics_extended.csv",
    "citizen_reports": "citizen_reports_extended.csv",
    "work_orders": "work_orders_extended.csv",
    "pressure_events": "pressure_events_extended.csv",
    "critical_sites": "critical_sites_extended.csv",
    "crews": "crews_extended.csv",
}

# Columns that must never reach production ranking logic.
EVAL_ONLY_COLUMNS = ("ground_truth_tag",)

NUMERIC_COLUMNS = {
    "dma_metrics": ("metered_consumption_kl", "night_flow_kl_h", "inflow_kl"),
    "citizen_reports": ("lat", "lon"),
    "work_orders": ("sla_hours_remaining",),
    "pressure_events": ("pressure_kpa",),
    "critical_sites": ("lat", "lon"),
}


def read_raw_csv(path: Path) -> pd.DataFrame:
    """Read a CSV keeping every cell as the exact source string."""
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def read_original(entity: str) -> pd.DataFrame:
    return read_raw_csv(SAMPLES / ORIGINAL_FILES[entity])


def write_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, lineterminator="\n", encoding="utf-8")


def write_json(obj, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fmt(x: float, nd: int = 1) -> str:
    """Stable float formatting (avoids -0.0)."""
    v = round(float(x), nd)
    if v == 0:
        v = 0.0
    return f"{v:.{nd}f}"


def load_for_inference(entity: str, data_dir: Path | str | None = None) -> pd.DataFrame:
    """Load an extended file for platform/inference use.

    - Drops evaluation-only columns (``ground_truth_tag``).
    - Never reads anything under ``data/labels/``.
    - Splits ``data_quality_flags`` into a list and maps the literal
      ``"null"`` assignee to ``None``; numeric columns become floats.
    """
    layout = Layout(Path(data_dir) if data_dir is not None else DEFAULT_OUT)
    path = layout.generated / EXTENDED_FILES[entity]
    if layout.labels.resolve() in path.resolve().parents:  # defensive
        raise RuntimeError("load_for_inference must not read data/labels")
    df = read_raw_csv(path)
    df = df.drop(columns=[c for c in EVAL_ONLY_COLUMNS if c in df.columns])
    for c in NUMERIC_COLUMNS.get(entity, ()):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c].replace("", None), errors="coerce")
    if "data_quality_flags" in df.columns:
        df["data_quality_flags"] = df["data_quality_flags"].map(
            lambda s: [t for t in s.split("|") if t] if s else [])
    if "assignee_role" in df.columns:
        df["assignee_role"] = pd.Series([None if s in ("", "null") else s for s in df["assignee_role"]],
                                        index=df.index, dtype=object)
    return df


def iter_rows(df: pd.DataFrame) -> Iterable[dict]:
    cols = list(df.columns)
    for vals in df.itertuples(index=False, name=None):
        yield dict(zip(cols, vals))
