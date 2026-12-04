from app.intel.detectors import run_detectors, quantile
from app.intel import loader
from app.intel.temporal import score_dma


def flat_rows(n, leak_from=None, leak_kl=0.0):
    # 500 kL/day, 10 kL/h night flow, small noise; optional slow leak added to inflow and night flow
    rows = []
    for i in range(n):
        noise = (i * 7 % 5 - 2) * 0.6
        extra = leak_kl * min(1.0, (i - leak_from + 1) / 5) if leak_from is not None and i >= leak_from else 0.0
        rows.append({"metered_consumption_kl": 500.0 + noise, "night_flow_kl_h": 10.0 + noise / 20 + extra / 24,
                     "inflow_kl": 520.0 + noise + extra, "flags": ["ok"]})
    return rows


def test_quantile_matches_pandas():
    assert quantile([1, 2, 3, 4], 0.5) == 2.5
    assert quantile([1, 2, 3, 4], 0.25) == 1.75


def test_quiet_series_no_alarm():
    d = run_detectors(flat_rows(80))
    assert d["alarm"] is False


def test_small_slow_leak_found():
    # 2% of inflow, ramping over 5 days
    d = run_detectors(flat_rows(80, leak_from=70, leak_kl=10.4))
    assert d["alarm"] is True
    assert d["cusum_alarm"] or d["z_alarm"]


def test_flagged_rows_not_in_baseline():
    rows = flat_rows(80)
    for r in rows[40:60]:
        r["flags"] = ["stale"]
        r["inflow_kl"] = 900.0
    d = run_detectors(rows)
    assert d["alarm"] is False


def test_repaired_leak_not_alarmed():
    # scenario E: GUL back to normal on 12-02 after WO-8831 was repaired
    rows = loader.load_base_metrics() + loader.load_scenario_metrics("e")
    r = score_dma(rows, "DMA-GUL-014", "2025-12-02T06:00:00Z")
    assert r["detectors"]["alarm"] is False
    assert r["pattern"] == "none"


def test_gul_leak_has_detector_evidence():
    r = score_dma(loader.load_base_metrics(), "DMA-GUL-014", "2025-12-01T18:00:00Z")
    assert r["detectors"]["alarm"] is True
    text = " ".join(r["evidence"])
    assert "detector" in text
