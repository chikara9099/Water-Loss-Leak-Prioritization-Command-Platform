"""Tests for the Yorkshire and Istanbul derivations.

1. Method tests: run the derivation on synthetic data with KNOWN parameters, written in the
   exact real file formats, and check that the parameters are recovered.
2. Artifact tests: sanity-check the real derived files in data/external/derived (skipped when
   the cache is absent).
3. Integration: public builds that consume the profiles still pass schema + invariants.
"""
import json
import shutil

import numpy as np
import pandas as pd
import pytest

from datagen.build import run_build
from datagen.derive import (derive_istanbul, derive_yorkshire_files, flow_profile,
                            parse_daily_dates)
from datagen.paths import DEFAULT_OUT, Layout
from datagen.validate import run_validate

DERIVED = DEFAULT_OUT / "external" / "derived"
RAW = DEFAULT_OUT / "external" / "raw"


# ---------------------------------------------------------------- synthetic generators
def _ar1(n, phi, sigma, rng):
    e = np.zeros(n + 50)
    for i in range(1, n + 50):
        e[i] = phi * e[i - 1] + rng.normal(0, sigma)
    return e[50:]


SRC_WD = np.array([1.00, 0.99, 0.99, 1.00, 1.01, 1.06, 1.08])  # Mon..Sun, weekend Sat+Sun high


def _daily_series(n=1500, phi=0.5, sigma=0.03, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2015-01-05", periods=n, freq="D")  # a Monday
    wd = SRC_WD / SRC_WD.mean()
    level = 1000 * wd[idx.day_of_week] * np.exp(_ar1(n, phi, sigma, rng))
    return pd.Series(level, index=idx)


# ---------------------------------------------------------------- 1. method tests
def test_flow_profile_recovers_ar1_and_remaps_weekend():
    p = flow_profile(_daily_series(phi=0.5, sigma=0.03), weekend_src=(5, 6), intraday=False)
    assert abs(p["ar_phi"] - 0.5) < 0.1
    assert abs(p["sigma"] - 0.03) / 0.03 < 0.15
    bd = np.array(p["weekday_factors_bd_mon_to_sun"])
    # source Sat/Sun (highest) must land on Bangladesh Fri/Sat (indices 4, 5)
    assert set(np.argsort(bd)[-2:]) == {4, 5}
    assert abs(bd[5] / bd[0] - SRC_WD[6] / SRC_WD[1]) < 0.02  # BD Sat = source Sun, BD Mon = source Tue


def test_flow_profile_heavy_tails_detected():
    rng = np.random.default_rng(1)
    n = 1500
    idx = pd.date_range("2015-01-05", periods=n, freq="D")
    e = np.zeros(n)
    eps = rng.standard_t(4, n) * 0.02
    for i in range(1, n):
        e[i] = 0.4 * e[i - 1] + eps[i]
    p = flow_profile(pd.Series(1000 * np.exp(e), index=idx), intraday=False)
    assert p["t_df"] < 10  # t(4) innovations -> low df estimate (Gaussian would give 30)


def test_flow_profile_night_ratio_from_15min():
    idx = pd.date_range("2016-04-01", periods=96 * 120, freq="15min")
    hour = idx.hour + idx.minute / 60
    shape = np.where((hour >= 1) & (hour < 5), 0.4, 1.2)  # flat night trough
    s = pd.Series(shape * 10.0, index=idx)
    expected = 0.4 / s.resample("1D").mean().iloc[0] * 10.0
    p = flow_profile(s, intraday=True)
    assert abs(p["night_avg_ratio_median"] - expected) < 0.01


def test_parse_daily_dates_resolves_month_first():
    md = pd.Series([f"{d.month}/{d.day}/{d.year}" for d in pd.date_range("2011-01-01", periods=60)])
    idx, fmt = parse_daily_dates(md)
    assert fmt == "%m/%d/%Y" and idx[2] == pd.Timestamp("2011-01-03")
    dm = pd.Series([f"{d.day}/{d.month}/{d.year}" for d in pd.date_range("2011-01-01", periods=60)])
    idx, fmt = parse_daily_dates(dm)
    assert fmt == "%d/%m/%Y" and idx[2] == pd.Timestamp("2011-01-03")
    shuffled = md.sample(frac=1, random_state=0)
    assert parse_daily_dates(shuffled) == (None, None)


def test_derive_istanbul_on_real_format(tmp_path):
    s = _daily_series(n=900, phi=0.55, sigma=0.025, seed=3) * 2700
    df = pd.DataFrame({"Date": [f"{d.month}/{d.day}/{d.year}" for d in s.index],
                       **{c: 0.0 for c in ["Omerli", "Darlik", "Elmali", "Terkos", "B.Cekmece", "Sazlidere",
                                           "Alibey", "Kazandere", "Pabucdere", "Istırancalar"]},
                       "Total_Consumption": s.round(0).astype(int).values})
    f = tmp_path / "Istanbul_BarrageIntakeandConsumption.csv"
    df.to_csv(f, index=False)
    lay = Layout(tmp_path / "out")
    lay.ensure()
    msg = derive_istanbul(lay, str(f))
    assert msg.startswith("istanbul_profile.json")
    prof = json.loads((lay.derived / "istanbul_profile.json").read_text(encoding="utf-8"))
    assert prof["date_format"] == "%m/%d/%Y" and prof["n_days"] == 900
    assert abs(prof["ar_phi"] - 0.55) < 0.12 and abs(prof["sigma"] - 0.025) / 0.025 < 0.2


def _write_yorkshire_fixture(raw, leak_frac=0.10, repair_day=150):
    """Two DMAs, 220 days, real column layout. DMA 7 has a leak repaired on `repair_day`."""
    rng = np.random.default_rng(5)
    idx = pd.date_range("2016-04-01", periods=96 * 220, freq="15min")
    hour = idx.hour + idx.minute / 60
    diurnal = np.where((hour >= 1) & (hour < 5), 0.45, 1.15)
    rows = []
    for dma in (7, 9):
        daily = np.exp(_ar1(220, 0.5, 0.03, rng))
        flow = 5.0 * diurnal * np.repeat(daily, 96) * (1 + rng.normal(0, 0.01, len(idx)))
        mean_flow = 5.0 * diurnal.mean()
        if dma == 7:
            leak = np.where(np.arange(len(idx)) < repair_day * 96, leak_frac * mean_flow, 0.0)
            flow = flow + leak
        for t, v in zip(idx, flow):
            rows.append((dma, t.strftime("%d/%m/%Y"), t.strftime("%H:%M:%S"), round(float(v), 6), "V"))
    df = pd.DataFrame(rows, columns=["DMA", "Date", "Time", "Flow", "Flow Validity Code"])
    df.loc[df.sample(frac=0.02, random_state=1).index, "Flow Validity Code"] = "M"
    raw.mkdir(parents=True, exist_ok=True)
    df.to_csv(raw / "E9 2016_2017.csv", index=False)
    pd.DataFrame({"DMA": [7, 9], "Area": ["E9", "E9"], "Number Of Household Properties": [2000, 100],
                  "Number Of Non-Household Properties": [50, 5]}).to_csv(
        raw / "DMA Property Count 2016_2017.csv", index=False, encoding="utf-8-sig")
    rep_date = (pd.Timestamp("2016-04-01") + pd.Timedelta(days=repair_day)).strftime("%d/%m/%Y")
    pd.DataFrame({"DMA": [7], "Date": [rep_date]}).to_csv(
        raw / "Mains Repairs 2016-17.csv", index=False, encoding="utf-8-sig")
    return raw / "E9 2016_2017.csv"


def test_derive_yorkshire_on_real_format_recovers_leak_size(tmp_path):
    lay = Layout(tmp_path / "out")
    lay.ensure()
    f = _write_yorkshire_fixture(lay.raw / "yorkshire", leak_frac=0.10)
    msg = derive_yorkshire_files(lay, [f], "test")
    rec = json.loads((lay.derived / "yorkshire_profiles.json").read_text(encoding="utf-8"))
    # DMA 9 has 105 properties -> excluded by the >=1500 rule; DMA 7 kept
    assert rec["selection"]["dropped_small"] == 1 and len(rec["profiles"]) == 1, msg
    assert rec["profiles"][0]["dma_ref"] == "E9-7"
    # leak was 10% of mean flow; the night-flow drop across the repair recovers it
    fracs = rec["repairs"]["leak_frac_of_mean_flow"]
    assert len(fracs) == 1 and abs(fracs[0] - 0.10) < 0.03
    assert 0.35 < rec["profiles"][0]["night_avg_ratio_median"] < 0.6


# ---------------------------------------------------------------- 2. real derived artifacts
york_json = DERIVED / "yorkshire_profiles.json"
ist_json = DERIVED / "istanbul_profile.json"
need_york = pytest.mark.skipif(not york_json.exists(), reason="run: python -m datagen fetch --yorkshire-areas E1 W1")
need_ist = pytest.mark.skipif(not ist_json.exists(), reason="run: python -m datagen fetch --istanbul-csv PATH")


@need_york
def test_real_yorkshire_profiles_are_sane():
    y = json.loads(york_json.read_text(encoding="utf-8"))
    P = y["profiles"]
    assert len(P) >= 30
    assert all(p["properties"] >= y["selection"]["min_properties"] for p in P)
    assert len({p["dma_ref"] for p in P}) == len(P)
    for p in P:
        assert -0.2 <= p["ar_phi"] <= 0.95
        assert 0 < p["sigma"] < 0.5
        assert 2 < p["t_df"] <= 30
        wd = np.array(p["weekday_factors_bd_mon_to_sun"])
        assert len(wd) == 7 and abs(wd.mean() - 1) < 0.02 and ((wd > 0.7) & (wd < 1.3)).all()
        assert 0 < p["night_avg_ratio_median"] < 1
    # real-world plausibility: median DMA noise a few %, night ratio well below 1
    assert 0.01 < np.median([p["sigma"] for p in P]) < 0.08
    assert 0.2 < y["night_avg_ratio_median"] < 0.6
    r = y["repairs"]
    assert r["n_repairs_with_flow"] >= 50
    lf = np.array(r["leak_frac_of_mean_flow"])
    assert (lf > 0).all() and 0.01 < np.median(lf) < 0.2


@need_ist
def test_real_istanbul_profile_is_sane():
    i = json.loads(ist_json.read_text(encoding="utf-8"))
    assert i["date_format"] == "%m/%d/%Y"
    assert (i["first_date"], i["last_date"]) == ("2011-01-01", "2024-02-18")
    assert i["n_days"] == 4797
    assert 0.2 < i["ar_phi"] < 0.9 and 0.005 < i["sigma"] < 0.08
    assert 1.05 < i["seasonal_amplitude_max_over_min_month"] < 1.3  # summer peak, real city
    wd = i["weekday_factors_bd_mon_to_sun"]
    assert int(np.argmax(wd)) == 5  # Turkish Sunday peak -> Bangladesh Saturday


@need_ist
def test_real_istanbul_matches_independent_recompute():
    """Recompute the headline numbers from the raw CSV with plain pandas, independently of flow_profile."""
    raw = RAW / json.loads(ist_json.read_text(encoding="utf-8"))["file"]
    if not raw.exists():
        pytest.skip("raw Istanbul CSV not in cache")
    d = pd.read_csv(raw)
    s = pd.Series(d["Total_Consumption"].values, index=pd.to_datetime(d["Date"], format="%m/%d/%Y"))
    m = s.groupby(s.index.month).mean()
    i = json.loads(ist_json.read_text(encoding="utf-8"))
    assert abs(m.max() / m.min() - i["seasonal_amplitude_max_over_min_month"]) < 1e-9
    assert len(s) == i["n_days"]


# ---------------------------------------------------------------- 3. integration
@need_york
def test_public_build_uses_yorkshire_profiles(no_network, tmp_path):
    lay = Layout(tmp_path / "y")
    shutil.copytree(DERIVED, lay.derived)
    run_build(lay, seed=42, days=90, mode="public")
    info = json.loads((lay.generated / "build_info.json").read_text(encoding="utf-8"))
    assert info["calibration_sources"]["consumption_noise"] == "yorkshire"
    assert info["calibration_sources"]["leaks"].startswith("yorkshire_repairs")
    refs = {v["profile"] for v in info["metrics_stats"]["noise_profile_per_dma"].values()}
    real = {p["dma_ref"] for p in json.loads(york_json.read_text(encoding="utf-8"))["profiles"]}
    assert refs <= real
    m = pd.read_csv(lay.generated / "dma_metrics_extended.csv", keep_default_na=False)
    assert set(m["source"]) == {"original", "derived_yorkshire"}
    r = run_validate(lay, quiet=True)
    assert r["schema_failures_total"] == 0 and r["invariant_violations_total"] == 0


@need_ist
def test_public_build_falls_back_to_istanbul_without_yorkshire(no_network, tmp_path):
    lay = Layout(tmp_path / "i")
    shutil.copytree(DERIVED, lay.derived, ignore=shutil.ignore_patterns("yorkshire_profiles.json"))
    run_build(lay, seed=42, days=90, mode="public")
    info = json.loads((lay.generated / "build_info.json").read_text(encoding="utf-8"))
    assert info["calibration_sources"]["consumption_noise"] == "istanbul"
    ist = json.loads(ist_json.read_text(encoding="utf-8"))
    assert info["calibration_sources"]["noise_params"]["ar_phi"] == pytest.approx(ist["ar_phi"])
    r = run_validate(lay, quiet=True)
    assert r["schema_failures_total"] == 0 and r["invariant_violations_total"] == 0


# ---------------------------------------------------------------- weather response (Istanbul)
def test_temperature_response_recovers_known_betas():
    from datagen.derive import temperature_response
    rng = np.random.default_rng(11)
    idx = pd.date_range("2011-01-01", periods=13 * 365, freq="D")
    doy = idx.day_of_year.values
    seasonal_t = 20 + 9 * np.sin(2 * np.pi * (doy - 110) / 365)
    tmax = seasonal_t + _ar1(len(idx), 0.6, 2.0, rng)
    precip = np.where(rng.random(len(idx)) < 0.12, rng.exponential(15, len(idx)), 0.0)
    true_beta, true_rain = 0.006, -0.03
    logc = (np.log(2.7e6) + true_beta * (tmax - 20) + np.where(precip > 10, true_rain, 0.0)
            + _ar1(len(idx), 0.5, 0.01, rng))
    res = temperature_response(pd.Series(np.exp(logc), index=idx),
                               pd.DataFrame({"tmax": tmax, "precip": precip}, index=idx))
    assert abs(res["beta_seasonal_per_c"] - true_beta) < 0.0012
    assert abs(res["beta_anomaly_per_c"] - true_beta) < 0.0015
    assert abs(res["rain_gt10mm_effect"] - true_rain) < 0.01


@need_ist
def test_real_istanbul_weather_response_is_sane():
    tr = json.loads(ist_json.read_text(encoding="utf-8")).get("temperature_response")
    if tr is None:
        pytest.skip("Istanbul weather not fetched (fetch --istanbul-csv PATH)")
    assert 0.0 < tr["beta_seasonal_per_c"] < 0.03     # demand rises with heat
    assert 0.0 < tr["beta_anomaly_per_c"] < 0.03
    assert tr["anomaly_corr"] > 0.2                    # real, not noise
    assert -0.08 < tr["rain_gt10mm_effect"] < 0        # rain lowers demand
    assert tr["n_days"] > 4000


@need_york
@need_ist
def test_public_build_uses_both_sources(no_network, tmp_path):
    """Yorkshire supplies local noise/weekday/leak size; Istanbul supplies weather sensitivity."""
    ist = json.loads(ist_json.read_text(encoding="utf-8"))
    if not ist.get("temperature_response"):
        pytest.skip("Istanbul weather response not derived")
    lay = Layout(tmp_path / "both")
    shutil.copytree(DERIVED, lay.derived)
    run_build(lay, seed=42, days=90, mode="public")
    c = json.loads((lay.generated / "build_info.json").read_text(encoding="utf-8"))["calibration_sources"]
    assert c["consumption_noise"] == "yorkshire" and c["weekday_factors"] == "yorkshire"
    assert c["leaks"].startswith("yorkshire_repairs")
    assert c["weather_response"]["source"] == "istanbul"
    assert c["weather_response"]["beta_temp_per_c"] == pytest.approx(
        ist["temperature_response"]["beta_seasonal_per_c"])
    r = run_validate(lay, quiet=True)
    assert r["schema_failures_total"] == 0 and r["invariant_violations_total"] == 0
