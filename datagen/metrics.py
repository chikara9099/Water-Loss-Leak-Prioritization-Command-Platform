"""DMA daily metrics backcast + event injection.

Model (per DMA, per day t; see docs/DATA_NOTE.md):
    D_t  = C_base * wd[dow] * (1 + beta*(Tmax_t - T_ref)) * rain_t * surge_t * exp(e_t)
           e_t = phi*e_{t-1} + sigma*eps_t,  eps ~ Student-t(df) scaled to unit variance
    BL_t = BL_0 * exp(u_t)                     (background loss, slow AR(1))
    I_t  = D_t + BL_t + L_t + meter noise      (inflow)
    M_t  = D_t (+ billing batch extra)         (metered consumption)
    NF_t = MNC_0*exp(v_t) + (BL_t + 1.15*L_t)/24   (night flow; leaks run ~15% higher at
                                                   night because night pressure is higher)
Levels are anchored to each DMA's first original row; history ends the day before it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import GENERATOR_VERSION
from .calib import WD_COMMERCIAL, Calib
from .io import fmt, read_original
from .rng import stream

DAY = pd.Timedelta(days=1)
TSF = "%Y-%m-%dT%H:%M:%SZ"
NIGHT_LEAK_FACTOR = 1.15
HOLDOUT_FRAC = 0.2

# Approximate Dhaka monthly mean daily-max temperature (deg C) and wet-day
# probability. Assumed climatology for OFFLINE mode only - not observations.
CLIM_TMAX = [25.0, 28.0, 32.0, 33.5, 33.5, 32.0, 31.5, 31.7, 32.0, 31.5, 29.5, 26.5]
CLIM_WET = [0.03, 0.05, 0.10, 0.25, 0.40, 0.60, 0.65, 0.60, 0.50, 0.25, 0.05, 0.03]


def ts(t: pd.Timestamp) -> str:
    return t.strftime(TSF)


@dataclass
class DmaSeries:
    dma_id: str
    zone: str
    name: str
    dates: pd.DatetimeIndex
    anchor: dict
    reported: pd.DataFrame = None  # C, I, NF reported (after degradation)
    leak_kl: np.ndarray = None
    leak_event: list = None
    flags: list = None
    tags: list = None
    heat: np.ndarray = None
    stale: np.ndarray = None
    holdout_start: pd.Timestamp = None


@dataclass
class MetricsResult:
    rows: pd.DataFrame
    events: list
    series: dict
    leaks: list
    spells: list
    stats: dict = field(default_factory=dict)
    weather: pd.DataFrame = None


# --------------------------------------------------------------------------- anchors
def compute_anchors(master: pd.DataFrame, orig: pd.DataFrame) -> dict:
    anchors = {}
    for dma in master["dma_id"]:
        rows = orig[orig["dma_id"] == dma].sort_values("ts")
        if len(rows):
            r = rows.iloc[0]
            C0, I0, NF0 = float(r["metered_consumption_kl"]), float(r["inflow_kl"]), float(r["night_flow_kl_h"])
            anchors[dma] = {"ts": pd.Timestamp(r["ts"]), "C0": C0, "I0": I0, "NF0": NF0,
                            "BL0": max(I0 - C0, 0.01 * I0), "derived": False}
    # Formula for DMAs without any metric row (none in the current pack, kept for robustness):
    #   C0 = pop * median(C0/pop);  BL0 = pipe_km * median(BL0/pipe_km);
    #   MNC0 = (C0/24) * median(MNC0/(C0/24));  NF0 = MNC0 + BL0/24
    known = master[master["dma_id"].isin(anchors)]
    pc = np.median([anchors[d]["C0"] / float(p) for d, p in zip(known["dma_id"], known["population_est"])])
    blk = np.median([anchors[d]["BL0"] / float(k) for d, k in zip(known["dma_id"], known["pipe_km_est"])])
    mnc_share = np.median([(anchors[d]["NF0"] - anchors[d]["BL0"] / 24) / (anchors[d]["C0"] / 24)
                           for d in known["dma_id"]])
    first_ts = min(a["ts"] for a in anchors.values()) if anchors else pd.Timestamp("2025-12-01T00:00:00Z")
    for r in master.itertuples():
        if r.dma_id in anchors:
            continue
        C0 = float(r.population_est) * pc
        BL0 = float(r.pipe_km_est) * blk
        NF0 = C0 / 24 * mnc_share + BL0 / 24
        anchors[r.dma_id] = {"ts": first_ts, "C0": C0, "I0": C0 + BL0, "NF0": NF0, "BL0": BL0, "derived": True}
    for a in anchors.values():
        a["MNC0"] = a["NF0"] - a["BL0"] / 24
        if a["MNC0"] <= 0:
            a["MNC0"] = 0.3 * a["NF0"]
    return anchors


# --------------------------------------------------------------------------- weather
def build_weather(dates: pd.DatetimeIndex, calib: Calib, seed: int) -> pd.DataFrame:
    rng = stream(seed, "weather")
    doy = dates.day_of_year.values
    mid = np.array([15 + 30.4 * m for m in range(12)])
    clim = np.interp(doy, np.concatenate([mid - 365, mid, mid + 365]), CLIM_TMAX * 3)
    a = np.zeros(len(dates))
    for i in range(1, len(dates)):
        a[i] = 0.65 * a[i - 1] + rng.normal(0, 1.1)
    # Offline only: inject 2-3 hot spells so heat-surge behaviour exists in every window.
    for _ in range(int(rng.integers(2, 4))):
        L = int(rng.integers(3, 6))
        s = int(rng.integers(5, max(6, len(dates) - L - 5)))
        a[s:s + L] += 2.8 + rng.normal(0, 0.4)
    tmax = clim + a
    wet = np.array([CLIM_WET[m - 1] for m in dates.month])
    precip = np.where(rng.random(len(dates)) < wet, rng.exponential(14.0, len(dates)), 0.0)
    df = pd.DataFrame({"tmax": tmax, "precip": precip, "src": "synthetic"}, index=dates)
    if calib.weather:
        w = calib.weather
        obs = pd.DataFrame({"tmax": w["tmax"], "precip": w["precip"]},
                           index=pd.to_datetime(w["dates"]).tz_localize("UTC"))
        obs = obs.dropna()
        common = df.index.intersection(obs.index)
        df.loc[common, "tmax"] = obs.loc[common, "tmax"].astype(float)
        df.loc[common, "precip"] = obs.loc[common, "precip"].astype(float)
        df.loc[common, "src"] = "open_meteo"
    return df


def find_heat_spells(weather: pd.DataFrame) -> list[tuple[int, int, float]]:
    """Contiguous runs (>=2 days) where Tmax exceeds its linear seasonal trend by
    max(1.5 C, 85th pct). Returns [(start_idx, end_idx_exclusive, mean_anomaly)]."""
    t = weather["tmax"].values.astype(float)
    x = np.arange(len(t))
    coef = np.polyfit(x, t, 2 if len(t) > 120 else 1)
    anom = t - np.polyval(coef, x)
    thr = max(1.5, float(np.quantile(anom, 0.85)))
    hot = anom > thr
    spells, i = [], 0
    while i < len(t):
        if hot[i]:
            j = i
            while j < len(t) and hot[j]:
                j += 1
            if j - i >= 2:
                # cap at 5 days centred on the hottest day
                if j - i > 5:
                    k = i + int(np.argmax(anom[i:j]))
                    s = max(i, min(k - 2, j - 5))
                    spells.append((s, s + 5, float(anom[s:s + 5].mean())))
                else:
                    spells.append((i, j, float(anom[i:j].mean())))
            i = j
        else:
            i += 1
    if not spells:
        k = int(np.argmax(np.convolve(anom, np.ones(3) / 3, mode="valid")))
        spells = [(k, k + 3, float(anom[k:k + 3].mean()))]
    spells = sorted(sorted(spells, key=lambda s: -s[2])[:4])
    return spells, anom


# --------------------------------------------------------------------------- leak schedule
def schedule_leaks(master, windows, spells_ts, calib: Calib, seed: int, anchors) -> list[dict]:
    rng = stream(seed, "leaks")
    dmas = list(master["dma_id"])
    n_leaks = {}
    for d in dmas:
        n_leaks[d] = 0 if d == "DMA-UTT-011" else int(rng.choice([0, 1, 2], p=[0.2, 0.5, 0.3]))
    while sum(n_leaks.values()) < 6:
        d = dmas[int(rng.integers(len(dmas)))]
        if d != "DMA-UTT-011" and n_leaks[d] < 2:
            n_leaks[d] += 1
    # guarantee: a leak overlapping a heat spell, and a leak starting in the holdout period
    heat_dma = "DMA-MDP-019" if "DMA-MDP-019" in dmas else dmas[-1]
    hold_dma = "DMA-JTR-002" if "DMA-JTR-002" in dmas else dmas[0]
    n_leaks[heat_dma] = max(n_leaks[heat_dma], 1)
    n_leaks[hold_dma] = max(n_leaks[hold_dma], 1)

    leaks = []
    for d in dmas:
        start, end = windows[d]
        n_days = (end - start).days + 1
        hold_start = start + pd.Timedelta(days=int(n_days * (1 - HOLDOUT_FRAC)))
        placed = []
        for k in range(n_leaks[d]):
            p = calib.sample_leak(rng)
            for _ in range(200):
                if d == heat_dma and k == 0:
                    sp = [s for s in spells_ts if start + 6 * DAY <= s[0] <= end - 12 * DAY]
                    s0 = sp[0][0] if sp else start + 20 * DAY
                    onset_day = s0 - int(rng.integers(0, 3)) * DAY
                elif d == hold_dma and k == 0:
                    onset_day = hold_start + int(rng.integers(0, 3)) * DAY
                else:
                    onset_day = start + int(rng.integers(5, max(6, n_days - 12))) * DAY
                latest_end = end - 3 * DAY
                max_rep = (latest_end - onset_day).days
                if max_rep < 4:
                    continue
                rep = min(p["repair_days"], max_rep)
                onset = onset_day + pd.Timedelta(hours=int(rng.integers(0, 24)), minutes=int(rng.integers(0, 12)) * 5)
                repair = (onset + pd.Timedelta(days=rep)).floor("min")
                if any(not (repair + 5 * DAY < q["onset"] or onset > q["repair"] + 5 * DAY) for q in placed):
                    continue
                placed.append({"dma_id": d, "onset": onset, "repair": repair, "shape": p["shape"],
                               "ramp_days": min(p["ramp_days"], rep * 0.8) if p["shape"] == "incipient" else 0.0,
                               "peak_frac": p["peak_frac"],
                               "peak_kl": p["peak_frac"] * anchors[d]["I0"]})
                break
        leaks.extend(placed)
    leaks.sort(key=lambda r: (r["onset"], r["dma_id"]))
    for i, lk in enumerate(leaks, 1):
        lk["event_id"] = f"EV-LEAK-{i:03d}"
    return leaks


def leak_daily(lk: dict, dates: pd.DatetimeIndex) -> np.ndarray:
    out = np.zeros(len(dates))
    for i, day in enumerate(dates):
        d0, d1 = day, day + DAY
        a, b = max(d0, lk["onset"]), min(d1, lk["repair"])
        if b <= a:
            continue
        frac_day = (b - a) / DAY
        mid = a + (b - a) / 2
        age = (mid - lk["onset"]) / DAY
        level = min(1.0, age / lk["ramp_days"]) if lk["shape"] == "incipient" and lk["ramp_days"] > 0 else 1.0
        out[i] = lk["peak_kl"] * level * frac_day
    return out


def _t_noise(rng, df, n):
    if df >= 29:
        return rng.normal(0, 1, n)
    return rng.standard_t(df, n) / np.sqrt(df / (df - 2))


# --------------------------------------------------------------------------- main
def build_metrics(seed: int, days: int, calib: Calib) -> MetricsResult:
    master = read_original("dma_master")
    orig = read_original("dma_metrics")
    anchors = compute_anchors(master, orig)
    windows = {d: (anchors[d]["ts"] - days * DAY, anchors[d]["ts"] - DAY) for d in master["dma_id"]}
    g_start = min(w[0] for w in windows.values())
    g_end = max(w[1] for w in windows.values())
    all_dates = pd.date_range(g_start, g_end, freq="D")
    weather = build_weather(all_dates, calib, seed)
    spells_idx, anom = find_heat_spells(weather)
    spells = [(all_dates[s], all_dates[e - 1] + DAY, a) for s, e, a in spells_idx]
    t_ref = float(weather["tmax"].iloc[-7:].mean())
    leaks = schedule_leaks(master, windows, spells, calib, seed, anchors)

    events, rows, series = [], [], {}
    stats = {"invariant_clips": 0}
    bill_n = feed_n = heat_n = 0
    pick_rng = stream(seed, "noise_pick")
    stats["noise_profile_per_dma"] = {}
    for k, m in enumerate(master.itertuples()):
        d = m.dma_id
        rng = stream(seed, f"metrics:{d}")
        noise, wd_res, prof_ref = calib.noise_for(k, pick_rng)
        phi, sigma, tdf = noise["ar_phi"], noise["sigma"], noise["t_df"]
        stats["noise_profile_per_dma"][d] = {"profile": prof_ref, "ar_phi": round(phi, 3),
                                             "sigma": round(sigma, 4), "t_df": round(tdf, 2)}
        a = anchors[d]
        start, end = windows[d]
        dates = pd.date_range(start, end, freq="D")
        n = len(dates)
        w = weather.loc[dates]
        wd = np.array(WD_COMMERCIAL if "Commercial" in m.name else wd_res, dtype=float)
        wd = wd / wd.mean()
        dow = dates.day_of_week.values
        anchor_dow = a["ts"].day_of_week
        c_base = a["C0"] / wd[anchor_dow]
        # AR(1) multiplicative noise with burn-in
        eps = _t_noise(rng, tdf, n + 30)
        e = np.zeros(n + 30)
        for i in range(1, n + 30):
            e[i] = phi * e[i - 1] + sigma * eps[i]
        e = e[30:]
        e -= np.linspace(0, e[-1], n)  # pin the last day's noise to 0 -> continuity with the anchor row
        temp_fac = 1 + calib.beta_temp * (w["tmax"].values - t_ref)
        rain_fac = np.where(w["precip"].values > 10, calib.rain_factor, 1.0)
        heat = np.zeros(n, dtype=bool)
        surge = np.ones(n)
        dma_spells = []
        for s0, s1, an in spells:
            mask = (dates >= s0) & (dates < s1)
            if mask.any():
                scale = 0.6 if "Commercial" in m.name else 1.0
                amp = float(np.clip(0.025 * an, 0.03, 0.10)) * scale * float(rng.uniform(0.85, 1.15))
                surge[mask] = 1 + amp
                heat |= mask
                dma_spells.append((dates[mask][0], dates[mask][-1] + DAY, amp, an))
        D = c_base * wd[dow] * temp_fac * rain_fac * surge * np.exp(e)
        u = np.zeros(n)
        for i in range(1, n):
            u[i] = 0.8 * u[i - 1] + rng.normal(0, 0.012)
        BL = a["BL0"] * np.exp(u - u[-1])
        L = np.zeros(n)
        leak_event = [""] * n
        for lk in [x for x in leaks if x["dma_id"] == d]:
            ld = leak_daily(lk, dates)
            L += ld
            for i in np.nonzero(ld)[0]:
                leak_event[i] = lk["event_id"]
        I = D + BL + L + rng.normal(0, 0.004, n) * (D + BL + L)
        MNC = a["MNC0"] * np.exp(rng.normal(0, 0.02, n))
        NF = MNC + (BL + NIGHT_LEAK_FACTOR * L) / 24
        M = D.copy()

        flags = ["ok"] * n
        tags = [[] for _ in range(n)]
        for i in range(n):
            if L[i] > 0:
                tags[i].append("physical_leak_onset")
            if heat[i]:
                tags[i].append("heat_demand_surge")

        # ---- billing batches: ~1 per 30-day cycle, DMA-specific cycle day
        busy = np.zeros(n, dtype=bool)
        k0 = int(rng.integers(0, 30))
        for cyc in range(k0, n, 30):
            i = int(np.clip(cyc + rng.integers(-1, 2), 2, n - 2))
            app = I[i] - M[i]
            extra = max(M[i] * rng.uniform(0.20, 0.42), app + 0.05 * M[i])
            pre_dip = bool(rng.random() < 0.4)
            M[i] += extra
            flags[i] = "billing_batch"
            tags[i].append("billing_batch_artifact")
            busy[i] = True
            if pre_dip:
                M[i - 1] *= rng.uniform(0.90, 0.95)
                tags[i - 1].append("billing_batch_artifact")
                busy[i - 1] = True
            bill_n += 1
            events.append({"dma_id": d, "type": "billing_batch_artifact", "start": dates[i], "end": dates[i] + DAY,
                           "magnitude": round(extra, 1),
                           "params": {"extra_metered_kl": round(extra, 1), "pre_dip_day": pre_dip}})

        rep = pd.DataFrame({"C": M, "I": I, "NF": NF}, index=dates)
        # ---- feed degradation episodes
        stale = np.zeros(n, dtype=bool)
        n_ep = int(rng.poisson(n / 25))
        kinds = ["stale", "stale|estimated", "estimated", "interpolated"]
        for _ in range(n_ep):
            kind = kinds[int(rng.choice(4, p=[0.4, 0.2, 0.2, 0.2]))]
            run = {"stale": int(rng.integers(1, 4)), "stale|estimated": int(rng.integers(1, 3)),
                   "estimated": 1, "interpolated": int(rng.integers(1, 3))}[kind]
            for _try in range(30):
                s = int(rng.integers(8, n - run - 1))
                if not busy[s - 1:s + run + 1].any():
                    break
            else:
                continue
            idx = list(range(s, s + run))
            if kind in ("stale", "stale|estimated"):
                for i in idx:
                    rep.iloc[i] = rep.iloc[i - 1].values
                    stale[i] = True
            elif kind == "estimated":
                for i in idx:
                    rep.iloc[i] = rep.iloc[max(0, i - 7):i].mean().values
            else:
                lo, hi = rep.iloc[s - 1].values, rep.iloc[s + run].values
                for j, i in enumerate(idx, 1):
                    rep.iloc[i] = lo + (hi - lo) * j / (run + 1)
            tag = {"stale": "feed_stale", "stale|estimated": "feed_stale", "estimated": "feed_estimated",
                   "interpolated": "feed_interpolated"}[kind]
            for i in idx:
                flags[i] = kind
                tags[i].append(tag)
            busy[s - 1:s + run + 1] = True
            feed_n += 1
            events.append({"dma_id": d, "type": tag, "start": dates[s], "end": dates[s + run - 1] + DAY,
                           "magnitude": run, "params": {"data_quality_flags": kind, "days": run}})

        for s0, s1, amp, an in dma_spells:
            heat_n += 1
            events.append({"dma_id": d, "type": "heat_demand_surge", "start": s0, "end": s1,
                           "magnitude": round(amp * 100, 2),
                           "params": {"demand_uplift_pct": round(amp * 100, 2), "tmax_anomaly_c": round(an, 2),
                                      "weather_source": calib.weather_source}})

        # ---- rounding + hard invariants
        Cr, Ir, NFr = (rep["C"].round(1).to_numpy(copy=True), rep["I"].round(1).to_numpy(copy=True),
                       rep["NF"].round(2).to_numpy(copy=True))
        for i in range(n):
            if not NFr[i] < Ir[i] / 24:
                NFr[i] = np.floor(Ir[i] / 24 * 0.98 * 100) / 100
                stats["invariant_clips"] += 1
            Cr[i], Ir[i], NFr[i] = max(Cr[i], 0.0), max(Ir[i], 0.0), max(NFr[i], 0.0)
        src = calib.metrics_row_source
        for i, day in enumerate(dates):
            rows.append({"dma_id": d, "ts": ts(day), "metered_consumption_kl": fmt(Cr[i], 1),
                         "night_flow_kl_h": fmt(NFr[i], 2), "inflow_kl": fmt(Ir[i], 1),
                         "data_quality_flags": flags[i], "ground_truth_tag": "|".join(tags[i]),
                         "source": src, "generator_version": GENERATOR_VERSION, "seed": str(seed)})
        series[d] = DmaSeries(dma_id=d, zone=m.zone_code, name=m.name, dates=dates, anchor=a,
                              reported=pd.DataFrame({"C": Cr, "I": Ir, "NF": NFr}, index=dates),
                              leak_kl=L, leak_event=leak_event, flags=flags, tags=tags, heat=heat, stale=stale,
                              holdout_start=start + pd.Timedelta(days=int(n * (1 - HOLDOUT_FRAC))))

    for lk in leaks:
        events.append({"event_id": lk["event_id"], "dma_id": lk["dma_id"], "type": "physical_leak_onset",
                       "start": lk["onset"], "end": lk["repair"], "magnitude": round(lk["peak_kl"], 1),
                       "params": {"shape": lk["shape"], "ramp_days": round(lk["ramp_days"], 2),
                                  "peak_frac_of_inflow": round(lk["peak_frac"], 4),
                                  "repaired": True, "calibration": calib.leaks_source}})
    # deterministic ids for non-leak events
    order = {"physical_leak_onset": 0, "heat_demand_surge": 1, "billing_batch_artifact": 2,
             "feed_stale": 3, "feed_estimated": 4, "feed_interpolated": 5}
    prefix = {"heat_demand_surge": "HEAT", "billing_batch_artifact": "BILL", "feed_stale": "FEED",
              "feed_estimated": "FEED", "feed_interpolated": "FEED"}
    events.sort(key=lambda e: (order[e["type"]], e["start"], e["dma_id"]))
    counters: dict[str, int] = {}
    for e in events:
        if "event_id" not in e:
            p = prefix[e["type"]]
            counters[p] = counters.get(p, 0) + 1
            e["event_id"] = f"EV-{p}-{counters[p]:03d}"
    stats.update(billing_events=bill_n, feed_events=feed_n, heat_events=heat_n, leaks=len(leaks),
                 heat_spells=[(ts(s), ts(e), round(a, 2)) for s, e, a in spells], t_ref=round(t_ref, 2))
    df = pd.DataFrame(rows)
    return MetricsResult(rows=df, events=events, series=series, leaks=leaks, spells=spells, stats=stats,
                         weather=weather)


def events_frame(events: list) -> pd.DataFrame:
    recs = [{"event_id": e["event_id"], "dma_id": e["dma_id"], "type": e["type"],
             "start_ts": ts(e["start"]), "end_ts": ts(e["end"]), "magnitude": str(e["magnitude"]),
             "params": json.dumps(e["params"], sort_keys=True, ensure_ascii=False)} for e in events]
    return pd.DataFrame(recs, columns=["event_id", "dma_id", "type", "start_ts", "end_ts", "magnitude", "params"])
