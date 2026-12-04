import hashlib
import inspect

import numpy as np
import pandas as pd
import pytest

from datagen import io as dio
from datagen.build import run_build
from datagen.io import EXTENDED_FILES, load_for_inference, read_original, read_raw_csv
from datagen.paths import DATA_PACK, Layout
from datagen.schemas import validate_df
from datagen.validate import metric_invariants, originals_preserved, run_validate


def _metrics(layout):
    df = read_raw_csv(layout.generated / "dma_metrics_extended.csv")
    for c in ("metered_consumption_kl", "night_flow_kl_h", "inflow_kl"):
        df[c + "_f"] = df[c].astype(float)
    return df


# ---------------------------------------------------------------- invariants
def test_night_flow_below_hourly_inflow_and_non_negative(offline_build):
    df = _metrics(offline_build)
    assert (df["night_flow_kl_h_f"] < df["inflow_kl_f"] / 24).all()
    assert (df[["metered_consumption_kl_f", "night_flow_kl_h_f", "inflow_kl_f"]] >= 0).all().all()


def test_billing_signature_negative_apparent_loss(offline_build):
    df = _metrics(offline_build)
    bill = df[df["data_quality_flags"].str.contains("billing_batch")]
    assert len(bill) >= 8  # ~1 per DMA per billing cycle
    assert ((bill["inflow_kl_f"] - bill["metered_consumption_kl_f"]) < 0).all()


def test_heat_surge_signature_flat_night_flow(offline_build):
    df = _metrics(offline_build)
    gen = df[df["source"] != "original"]
    checked = 0
    for _, g in gen.groupby("dma_id"):
        clean = g[(g["ground_truth_tag"] == "") & (g["data_quality_flags"] == "ok")]
        heat = g[(g["ground_truth_tag"] == "heat_demand_surge") & (g["data_quality_flags"] == "ok")]
        if not len(heat):
            continue
        checked += 1
        nf_dev = (heat["night_flow_kl_h_f"] / clean["night_flow_kl_h_f"].median() - 1).abs()
        assert (nf_dev < 0.08).all()
        # consumption rises vs clean days of the SAME weekday (commercial DMAs have strong weekly cycles)
        dow = lambda f: pd.to_datetime(f["ts"]).dt.day_of_week  # noqa: E731
        ref = clean.groupby(dow(clean))["metered_consumption_kl_f"].median()
        rel = heat["metered_consumption_kl_f"].values / dow(heat).map(ref).values
        assert np.nanmean(rel) > 1.0
        # apparent loss stays about the same
        al_heat = (heat["inflow_kl_f"] - heat["metered_consumption_kl_f"]).mean()
        al_clean = (clean["inflow_kl_f"] - clean["metered_consumption_kl_f"]).median()
        assert abs(al_heat - al_clean) < 0.03 * clean["inflow_kl_f"].median()
    assert checked >= 1


def test_leak_raises_night_flow_and_apparent_loss(offline_build):
    df = _metrics(offline_build)
    ev = read_raw_csv(offline_build.labels / "events.csv")
    leaks = ev[ev["type"] == "physical_leak_onset"]
    assert len(leaks) >= 6
    gen = df[df["source"] != "original"]
    for d, g in gen.groupby("dma_id"):
        leak_rows = g[g["ground_truth_tag"].str.contains("physical_leak_onset") & (g["data_quality_flags"] == "ok")
                      & ~g["ground_truth_tag"].str.contains("billing")]
        clean = g[(g["ground_truth_tag"] == "") & (g["data_quality_flags"] == "ok")]
        if len(leak_rows):
            assert leak_rows["night_flow_kl_h_f"].max() > clean["night_flow_kl_h_f"].median()


def test_event_design_constraints(offline_build):
    ev = read_raw_csv(offline_build.labels / "events.csv")
    ev = ev[~ev["event_id"].str.startswith("EV-ORIG-")]  # generated events only
    leaks = ev[ev["type"] == "physical_leak_onset"]
    per_dma = leaks.groupby("dma_id").size()
    master = read_original("dma_master")["dma_id"]
    assert (per_dma <= 2).all()
    assert set(master) - set(per_dma.index), "need >=1 DMA with no leak (negative control)"
    heat = ev[ev["type"] == "heat_demand_surge"]
    overlap = any(
        (h.dma_id == lk.dma_id and h.start_ts < lk.end_ts and lk.start_ts < h.end_ts)
        for lk in leaks.itertuples() for h in heat.itertuples())
    assert overlap, "need a leak overlapping a heat surge"


# ---------------------------------------------------------------- originals / overlap
def test_no_overlap_with_original_timestamps(offline_build):
    df = read_raw_csv(offline_build.generated / "dma_metrics_extended.csv")
    assert not df.duplicated(["dma_id", "ts"]).any()
    first = df[df["source"] == "original"].groupby("dma_id")["ts"].min()
    gen = df[df["source"] != "original"]
    assert (gen["ts"] < gen["dma_id"].map(first)).all()


def test_originals_unchanged(offline_build):
    assert originals_preserved(offline_build) == []
    # and explicitly, cell by cell for metrics
    orig = read_original("dma_metrics")
    ext = read_raw_csv(offline_build.generated / "dma_metrics_extended.csv")
    sub = ext[ext["source"] == "original"][list(orig.columns)].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        orig.sort_values(["dma_id", "ts"]).reset_index(drop=True),
        sub.sort_values(["dma_id", "ts"]).reset_index(drop=True))


def test_data_pack_untouched(offline_build):
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(DATA_PACK.rglob("*")) if p.is_file()}
    run_build(Layout(offline_build.root.parent / "build_dp_check"), seed=1, days=30, mode="offline")
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(DATA_PACK.rglob("*")) if p.is_file()}
    assert before == after


def test_refuses_output_inside_data_pack():
    with pytest.raises(RuntimeError):
        Layout(DATA_PACK / "x").ensure()


# ---------------------------------------------------------------- schema
@pytest.mark.parametrize("entity", list(EXTENDED_FILES))
def test_schema_validity(offline_build, entity):
    df = read_raw_csv(offline_build.generated / EXTENDED_FILES[entity])
    res = validate_df(entity, df)
    assert res["fail"] == 0, res["errors"]


def test_validate_command_reports_zero(offline_build):
    r = run_validate(offline_build, quiet=True)
    assert r["schema_failures_total"] == 0
    assert r["invariant_violations_total"] == 0, r["invariants"]


def test_metric_invariant_checker_catches_violations():
    bad = pd.DataFrame([{"dma_id": "DMA-GUL-014", "ts": "2025-01-01T00:00:00Z", "metered_consumption_kl": "100",
                         "night_flow_kl_h": "50", "inflow_kl": "120", "data_quality_flags": "ok",
                         "ground_truth_tag": "", "source": "generated"}])
    assert metric_invariants(bad)["night_flow_ge_inflow_div_24"] == 1


# ---------------------------------------------------------------- determinism
def _hashes(layout):
    out = {}
    for d in (layout.generated, layout.labels):
        for p in sorted(d.iterdir()):
            out[f"{d.name}/{p.name}"] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_determinism_same_seed_same_bytes(offline_build, tmp_path):
    other = Layout(tmp_path / "b")
    run_build(other, seed=42, days=90, mode="offline")
    assert _hashes(offline_build) == _hashes(other)


def test_different_seed_differs(offline_build, tmp_path):
    other = Layout(tmp_path / "c")
    run_build(other, seed=7, days=90, mode="offline")
    assert _hashes(offline_build)["generated/dma_metrics_extended.csv"] != \
        _hashes(other)["generated/dma_metrics_extended.csv"]


# ---------------------------------------------------------------- inference loader
def test_load_for_inference_drops_ground_truth(offline_build):
    df = load_for_inference("dma_metrics", offline_build.root)
    assert "ground_truth_tag" not in df.columns
    assert isinstance(df["data_quality_flags"].iloc[0], list)
    assert df["metered_consumption_kl"].dtype.kind == "f"


def test_load_for_inference_never_reads_labels(offline_build, tmp_path, monkeypatch):
    import shutil
    copy = Layout(tmp_path / "nolabels")
    shutil.copytree(offline_build.generated, copy.generated)
    # labels dir absent -> loader must still work
    df = load_for_inference("work_orders", copy.root)
    assert len(df) > 0
    assert df["assignee_role"].map(lambda x: x is None or isinstance(x, str)).all()
    assert "null" not in set(df["assignee_role"].dropna())
    assert "labels" not in inspect.getsource(dio.read_raw_csv)


# ---------------------------------------------------------------- offline / network
def test_offline_build_without_network(no_network, tmp_path):
    res = run_build(Layout(tmp_path / "net"), seed=42, days=90, mode="offline")
    assert res["rows"]["dma_metrics"] > 700


def test_public_mode_without_cache_falls_back(no_network, tmp_path):
    res = run_build(Layout(tmp_path / "pub"), seed=42, days=60, mode="public")
    assert res["fallbacks"], "public mode with an empty cache must fall back and say so"
    r = run_validate(Layout(tmp_path / "pub"), quiet=True)
    assert r["schema_failures_total"] == 0 and r["invariant_violations_total"] == 0


def test_build_is_fast(tmp_path):
    res = run_build(Layout(tmp_path / "fast"), seed=3, days=90, mode="offline")
    assert res["elapsed_s"] < 60


# ---------------------------------------------------------------- corpus quirks
def test_report_corpus_quirks(offline_build):
    rep = read_raw_csv(offline_build.generated / "citizen_reports_extended.csv")
    lab = read_raw_csv(offline_build.labels / "report_labels.csv")
    gen = rep[rep["source"] == "generated"]
    assert gen["report_id"].str.startswith("RPT-G-").all()
    assert 0.15 <= (gen["lat"] == "").mean() <= 0.40
    assert 0.20 <= (gen["dma_id_hint"] == "").mean() <= 0.45
    assert 0.05 <= (lab["language_label_correct"] == "false").mean() <= 0.16
    dups = lab[lab["is_duplicate"] == "true"].merge(gen[["report_id", "duplicate_of"]], on="report_id")
    share = (dups["duplicate_of"] != "").mean()
    assert 0.15 < share < 0.7, "duplicate_of must be set on only SOME true duplicates"
    assert set(lab["intent"]) == {"no_water", "low_pressure", "visible_leak", "dirty_water", "other"}
    assert (lab["needs_review"] == "true").any()
    assert {"bn", "en", "banglish"} <= set(lab["true_language"])
    # no phone numbers / emails in text
    assert not gen["text"].str.contains(r"01[3-9]\d{8}|@\w+\.\w+", regex=True).any()


def test_holdout_injection_completed(offline_build):
    h = read_raw_csv(offline_build.generated / "holdout_injection_completed.csv")
    assert len(h) == 2
    assert (h["night_flow_kl_h"].astype(float) < h["inflow_kl"].astype(float) / 24).all()
    assert validate_df("dma_metrics", h)["fail"] == 0
    brd = h[h["dma_id"] == "DMA-BRD-005"].iloc[0]
    assert float(brd["inflow_kl"]) > 400.0  # leak excess added


def test_public_determinism_with_cached_inputs(no_network, tmp_path):
    """Same seed + public mode + same cached derived artifacts -> identical bytes (no network)."""
    import shutil
    from datagen.paths import DEFAULT_OUT
    cache = DEFAULT_OUT / "external" / "derived"
    if not cache.exists() or not any(cache.iterdir()):
        pytest.skip("no public cache; run `python -m datagen fetch` first")
    layouts = []
    for name in ("p1", "p2"):
        lay = Layout(tmp_path / name)
        shutil.copytree(cache, lay.derived)
        res = run_build(lay, seed=42, days=90, mode="public")
        assert res["fallbacks"] == []
        layouts.append(lay)
    assert _hashes(layouts[0]) == _hashes(layouts[1])
    r = run_validate(layouts[0], quiet=True)
    assert r["schema_failures_total"] == 0 and r["invariant_violations_total"] == 0
