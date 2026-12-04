"""Validation of CSV rows against the (unchanged) Data_Pack JSON schemas.

CSV -> JSON instance conversion rules (documented in docs/schema_extensions.md):
* empty cell -> null for nullable properties, omitted for non-nullable optional
  properties;
* ``data_quality_flags`` pipe string -> array;
* literal ``"null"`` in ``assignee_role`` -> null (starter-data quirk);
* numeric properties -> float/int;
* documented extension columns are removed before validation; any other extra
  column is reported as a failure.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from functools import lru_cache

from jsonschema import Draft202012Validator, FormatChecker

from .paths import SCHEMAS

SCHEMA_FILES = {
    "dma_metrics": "dma_metrics.schema.json",
    "citizen_reports": "citizen_reports.schema.json",
    "work_orders": "work_orders.schema.json",
    "pressure_events": "pressure_events.schema.json",
    "critical_sites": "critical_sites.schema.json",
    "dma_master": "dma_master.schema.json",
    "crews": "crews.schema.json",
    "landmark_gazetteer": "landmark_gazetteer.schema.json",
}

COMMON_EXTENSIONS = ("source", "generator_version", "seed")
EXTENSION_COLUMNS = {
    "dma_metrics": COMMON_EXTENSIONS,
    "citizen_reports": COMMON_EXTENSIONS,
    "work_orders": COMMON_EXTENSIONS,
    "pressure_events": COMMON_EXTENSIONS,
    "critical_sites": COMMON_EXTENSIONS + ("dma_assignment", "osm_id"),
    "crews": COMMON_EXTENSIONS,
}

SOURCE_VALUES = {"original", "generated", "llm_generated", "derived_yorkshire",
                 "osm", "holdout_completed"}

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

_format_checker = FormatChecker()


@_format_checker.checks("date-time", raises=ValueError)
def _check_dt(value) -> bool:  # strict RFC3339 UTC 'Z' form used by the data pack
    if not isinstance(value, str):
        return True
    if not TS_RE.match(value):
        raise ValueError(f"not a UTC Z timestamp: {value!r}")
    datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    return True


@lru_cache(maxsize=None)
def load_schema(entity: str) -> dict:
    with open(SCHEMAS / SCHEMA_FILES[entity], encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=None)
def validator(entity: str) -> Draft202012Validator:
    return Draft202012Validator(load_schema(entity), format_checker=_format_checker)


def _types(prop: dict) -> set:
    t = prop.get("type")
    if t is None:
        return set()
    return set(t) if isinstance(t, list) else {t}


def _nullable(prop: dict) -> bool:
    return "null" in _types(prop) or (prop.get("enum") is not None and None in prop["enum"])


def to_instance(entity: str, row: dict) -> dict:
    schema = load_schema(entity)
    props = schema["properties"]
    inst: dict = {}
    for key, raw in row.items():
        if key in EXTENSION_COLUMNS.get(entity, ()):
            continue
        prop = props.get(key)
        if prop is None:
            inst[key] = raw  # unknown column; caught by column check
            continue
        if key == "assignee_role" and raw == "null":
            inst[key] = None
            continue
        if raw == "":
            if _nullable(prop):
                inst[key] = None
            continue
        types = _types(prop)
        if "array" in types:
            inst[key] = [t for t in raw.split("|")]
        elif "integer" in types:
            try:
                inst[key] = int(raw)
            except ValueError:
                inst[key] = raw
        elif "number" in types:
            try:
                inst[key] = float(raw)
            except ValueError:
                inst[key] = raw
        else:
            inst[key] = raw
    return inst


def column_problems(entity: str, columns) -> list[str]:
    allowed = set(load_schema(entity)["properties"]) | set(EXTENSION_COLUMNS.get(entity, ()))
    return [c for c in columns if c not in allowed]


def validate_df(entity: str, df) -> dict:
    """Return {'pass': n, 'fail': n, 'errors': [...first 10...]}."""
    v = validator(entity)
    bad_cols = column_problems(entity, df.columns)
    n_pass = n_fail = 0
    errors: list[str] = []
    if bad_cols:
        errors.append(f"undocumented extra columns: {bad_cols}")
    cols = list(df.columns)
    for i, vals in enumerate(df.itertuples(index=False, name=None)):
        row = dict(zip(cols, vals))
        inst = to_instance(entity, row)
        errs = list(v.iter_errors(inst))
        if "source" in row and row["source"] not in SOURCE_VALUES:
            errs.append(f"bad source {row['source']!r}")
        if errs or bad_cols:
            n_fail += 1
            if len(errors) < 10:
                errors.append(f"row {i}: " + "; ".join(getattr(e, "message", str(e)) for e in errs))
        else:
            n_pass += 1
    return {"pass": n_pass, "fail": n_fail, "errors": errors}
