"""Turn cached raw public data into small, deterministic calibration artifacts
in data/external/derived/. Each derivation is independent and skips cleanly
when its raw input is absent.
"""
from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

from .io import write_json
from .paths import Layout

log = logging.getLogger("datagen.derive")


# --------------------------------------------------------------------------- generic flow profile
def flow_profile(s: pd.Series, weekend_src=(5, 6), intraday: bool = True) -> dict:
    """Shape statistics from a flow (or consumption) series indexed by datetime.

    Returns weekday factors remapped to the Bangladesh week (weekend Fri+Sat),
    AR(1) coefficient / innovation sigma / Student-t df of log daily residuals
    after removing a 29-day rolling-median trend and weekday effects, and the
    night/average flow ratio when intraday data is available.
    """
    s = s.dropna().astype(float)
    s = s[s > 0]
    daily = s.resample("1D").mean().dropna()
    out: dict = {"n_days": int(len(daily))}
    if intraday:
        hourly = s.resample("1h").mean()
        night = hourly[hourly.index.hour.isin([2, 3])].resample("1D").min()
        ratio = (night / daily).dropna()
        ratio = ratio[(ratio > 0) & (ratio < 1.5)]
        if len(ratio):
            out["night_avg_ratio_median"] = float(ratio.median())
            out["night_avg_ratio_iqr"] = [float(ratio.quantile(.25)), float(ratio.quantile(.75))]
    if len(daily) < 30:
        return out
    logd = np.log(daily)
    trend = logd.rolling(29, center=True, min_periods=7).median()
    resid = (logd - trend).dropna()
    wd = resid.groupby(resid.index.day_of_week).mean()
    wd_fac = np.exp(wd - wd.mean())
    # remap: source weekend (e.g. Sat/Sun) -> Bangladesh weekend (Fri/Sat).
    shift = (weekend_src[0] - 4) % 7
    bd = [float(wd_fac.get((d + shift) % 7, 1.0)) for d in range(7)]
    out["weekday_factors_bd_mon_to_sun"] = bd
    r2 = (resid - np.log(np.array([wd_fac.get(d, 1.0) for d in resid.index.day_of_week]))).values
    if len(r2) > 10 and np.std(r2) > 1e-9:  # zero-variance series -> no AR statistics
        phi = float(np.corrcoef(r2[1:], r2[:-1])[0, 1])
        phi = float(np.clip(phi, -0.2, 0.95))
        innov = r2[1:] - phi * r2[:-1]
        sigma = float(np.std(innov, ddof=1))
        k = float(pd.Series(innov).kurt())
        df = float(np.clip(6.0 / k + 4.0, 4.0, 30.0)) if k > 0.05 else 30.0
        out.update(ar_phi=phi, sigma=sigma, t_df=df, excess_kurtosis=k)
    return out


def _median_profiles(profiles: list[dict]) -> dict:
    keys = ["ar_phi", "sigma", "t_df", "night_avg_ratio_median"]
    out = {"n_series": len(profiles)}
    for k in keys:
        vals = [p[k] for p in profiles if k in p and np.isfinite(p[k])]
        if vals:
            out[k] = float(np.median(vals))
    wds = [p["weekday_factors_bd_mon_to_sun"] for p in profiles if "weekday_factors_bd_mon_to_sun" in p]
    if wds:
        out["weekday_factors_bd_mon_to_sun"] = [float(x) for x in np.median(np.array(wds), axis=0)]
    return out


# --------------------------------------------------------------------------- open-meteo
def derive_open_meteo(layout: Layout):
    files = sorted((layout.raw / "open_meteo").glob("dhaka_daily_*.json"))
    if not files:
        return None
    js = json.loads(files[-1].read_text(encoding="utf-8"))
    d = js["daily"]
    rec = {"source": "open_meteo", "file": files[-1].name, "dates": d["time"],
           "tmax": d["temperature_2m_max"], "tmean": d["temperature_2m_mean"],
           "precip": d["precipitation_sum"]}
    write_json(rec, layout.derived / "weather_dhaka.json")
    return f"weather_dhaka.json ({len(rec['dates'])} days)"


# --------------------------------------------------------------------------- OSM
SITE_MAP = {"school": "school", "hospital": "hospital", "clinic": "clinic", "doctors": "clinic"}


def derive_osm(layout: Layout):
    out = []
    f = layout.raw / "osm" / "critical_sites_overpass.json"
    if f.exists():
        js = json.loads(f.read_text(encoding="utf-8"))
        seen = set()
        sites = []
        for el in js.get("elements", []):
            tags = el.get("tags", {})
            st = SITE_MAP.get(tags.get("amenity"))
            lat = el.get("lat", el.get("center", {}).get("lat"))
            lon = el.get("lon", el.get("center", {}).get("lon"))
            if st is None or lat is None:
                continue
            key = (el["type"], el["id"])
            if key in seen:
                continue
            seen.add(key)
            sites.append({"osm_id": f"{el['type']}/{el['id']}", "site_type": st,
                          "name": tags.get("name:en") or tags.get("name") or "",
                          "lat": round(float(lat), 6), "lon": round(float(lon), 6)})
        sites.sort(key=lambda r: r["osm_id"])
        # de-duplicate node+polygon pairs of the same facility (same name/type within ~60 m)
        dedup = []
        for s in sites:
            if s["name"] and any(d["name"] == s["name"] and d["site_type"] == s["site_type"]
                                 and abs(d["lat"] - s["lat"]) < 6e-4 and abs(d["lon"] - s["lon"]) < 6e-4
                                 for d in dedup):
                continue
            dedup.append(s)
        write_json({"source": "osm_overpass", "sites": dedup}, layout.derived / "osm_sites.json")
        out.append(f"osm_sites.json ({len(dedup)} sites)")
    f = layout.raw / "osm" / "places_overpass_v2.json"
    if f.exists():
        js = json.loads(f.read_text(encoding="utf-8"))
        places = []
        for el in js.get("elements", []):
            tags = el.get("tags", {})
            name = tags.get("name:en") or tags.get("name")
            if not name or "lat" not in el:
                continue
            places.append({"osm_id": f"node/{el['id']}", "name_en": name,
                           "name_bn": tags.get("name:bn", ""), "lat": el["lat"], "lon": el["lon"]})
        places = sorted({p["osm_id"]: p for p in places}.values(), key=lambda p: p["osm_id"])
        write_json({"source": "osm_overpass", "places": places}, layout.derived / "osm_places.json")
        out.append(f"osm_places.json ({len(places)} places)")
    return ", ".join(out) or None


# --------------------------------------------------------------------------- BattLeDIM
def _read_battledim_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, sep=";", decimal=",")
    df["Timestamp"] = pd.to_datetime(df["Timestamp"])
    return df.set_index("Timestamp")


_LEAK_RE = re.compile(r"^-\s*(p\d+),\s*([\d\- :]+),\s*([\d\- :]+),\s*([\d.]+),\s*(\w+),\s*([\d\- :]+)$")


def _parse_leak_config(path: Path) -> list[dict]:
    leaks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _LEAK_RE.match(line.strip())
        if m:
            link, st, en, dia, typ, peak = m.groups()
            leaks.append(dict(link=link, start=pd.Timestamp(st.strip()), end=pd.Timestamp(en.strip()),
                              diameter=float(dia), type=typ, peak=pd.Timestamp(peak.strip())))
    return leaks


def derive_battledim(layout: Layout):
    d = layout.raw / "battledim"
    need = ["dataset_configuration.yaml", "2018_SCADA_Flows.csv", "2018_Leakages.csv"]
    if not all((d / n).exists() for n in need):
        return None
    flows = _read_battledim_csv(d / "2018_SCADA_Flows.csv")
    inflow = flows[[c for c in flows.columns if c != "PUMP_1"]].sum(axis=1)  # reservoir inlet pipes
    prof = flow_profile(inflow, weekend_src=(5, 6), intraday=True)
    daily_in = inflow.resample("1D").mean()
    med_in = float(daily_in.median())

    leaks = [lk for lk in _parse_leak_config(d / "dataset_configuration.yaml") if lk["start"].year == 2018]
    leak_flows = _read_battledim_csv(d / "2018_Leakages.csv")
    horizon = pd.Timestamp("2019-12-31 23:55")
    ramp_days, repair_days, peak_frac, types = [], [], [], []
    for lk in leaks:
        types.append(lk["type"])
        if lk["type"] == "incipient":
            ramp_days.append((lk["peak"] - lk["start"]).total_seconds() / 86400)
        if lk["end"] < horizon:
            repair_days.append((lk["end"] - lk["start"]).total_seconds() / 86400)
        if lk["link"] in leak_flows.columns:
            daily_leak = leak_flows[lk["link"]].resample("1D").mean()
            peak_frac.append(float(daily_leak.max()) / med_in)

    rec = {"source": "battledim", "flow_profile": prof,
           "leaks": {"n": len(leaks), "incipient_share": types.count("incipient") / max(len(types), 1),
                     "ramp_days": ramp_days, "repair_days": repair_days, "peak_frac_of_inflow": peak_frac}}

    pfile = d / "2018_SCADA_Pressures.csv"
    if pfile.exists():
        pres = _read_battledim_csv(pfile)
        dmean = pres.resample("1D").mean()
        xs, ys = [], []
        for lk, pf in zip(leaks, peak_frac):
            if lk["end"] >= horizon:
                continue
            before = dmean.loc[lk["start"].normalize() - pd.Timedelta(days=7): lk["start"].normalize() - pd.Timedelta(days=1)].mean()
            ref_end = lk["peak"] if lk["type"] == "incipient" else lk["end"]
            during = dmean.loc[ref_end.normalize() - pd.Timedelta(days=3): ref_end.normalize() - pd.Timedelta(days=1)].mean()
            drop = ((before - during) / before).max()
            if np.isfinite(drop):
                xs.append(pf)
                ys.append(float(drop))
        alpha = float(np.dot(xs, ys) / np.dot(xs, xs)) if xs else None
        # event detection on daily minimum pressure, robust z vs rolling 14-day median
        dmin = pres.resample("1D").min()
        med = dmin.rolling(14, min_periods=7).median()
        mad = (dmin - med).abs().rolling(14, min_periods=7).median() * 1.4826 + 1e-6
        z = ((dmin - med) / mad).min(axis=1)
        anomalies = z[z < -4].index
        starts = [lk["start"].normalize() for lk in leaks]
        linked = sum(any(0 <= (a - s).days <= 5 for s in starts) for a in anomalies)
        n = len(anomalies)
        rec["pressure"] = {"alpha_drop_per_leak_frac": alpha, "n_leak_pairs": len(xs),
                           "drop_fracs": ys, "anomaly_days": n, "leak_linked_anomaly_days": linked,
                           "benign_share_raw": (n - linked) / n if n else None}
    write_json(rec, layout.derived / "battledim_profile.json")
    return f"battledim_profile.json (leaks={len(leaks)}, phi={prof.get('ar_phi')})"


# --------------------------------------------------------------------------- NYC 311
def derive_nyc311(layout: Layout):
    from .fetch import NYC_DESCRIPTORS
    d = layout.raw / "nyc311"
    cf = d / "dep_water_descriptor_counts_2024.json"
    if not cf.exists():
        return None
    counts = {r["descriptor"]: int(r["n"]) for r in json.loads(cf.read_text(encoding="utf-8"))}
    intent_n: dict[str, int] = {}
    for desc, intent in NYC_DESCRIPTORS.items():
        intent_n[intent] = intent_n.get(intent, 0) + counts.get(desc, 0)
    tot = sum(intent_n.values()) or 1
    shares = {k: v / tot for k, v in sorted(intent_n.items())}
    close = {}
    for desc, intent in NYC_DESCRIPTORS.items():
        safe = "".join(ch if ch.isalnum() else "_" for ch in desc)[:40]
        f = d / f"durations_{safe}.json"
        if not f.exists():
            continue
        rows = json.loads(f.read_text(encoding="utf-8"))
        hrs = []
        for r in rows:
            try:
                h = (pd.Timestamp(r["closed_date"]) - pd.Timestamp(r["created_date"])).total_seconds() / 3600
            except Exception:
                continue
            if 0.1 < h < 24 * 90:
                hrs.append(math.log(h))
        if len(hrs) >= 20:
            close.setdefault(intent, []).extend(hrs)
    close_params = {k: {"mu_log_h": float(np.mean(v)), "sigma_log_h": float(np.std(v, ddof=1)),
                        "median_h": float(math.exp(np.median(v))), "n": len(v)}
                    for k, v in sorted(close.items())}
    write_json({"source": "nyc311", "intent_shares": shares, "intent_counts": intent_n,
                "time_to_close": close_params}, layout.derived / "nyc311_profile.json")
    return f"nyc311_profile.json (intents={shares})"


# --------------------------------------------------------------------------- BanglaTLit
# "ase" spells both আসে (comes) and আছে (is/has), so its BanglaTLit frequency is
# contaminated; keep the default weights for that word.
AMBIGUOUS_CANON = {"ashe"}
VARIANT_FLOOR = 0.03


def derive_banglatlit(layout: Layout):
    from .fetch import BANGLISH_VARIANTS
    d = layout.raw / "banglatlit"
    if not d.exists():
        return None
    weights = {}
    for canon, variants in BANGLISH_VARIANTS.items():
        if canon in AMBIGUOUS_CANON:
            continue
        w = {}
        for v in variants:
            f = d / f"search_{v}.json"
            if not f.exists():
                continue
            js = json.loads(f.read_text(encoding="utf-8"))
            texts = [t for t in js.get("texts", []) if t]
            if not texts:
                w[v] = 0.0
                continue
            pat = re.compile(rf"(?<![a-z]){re.escape(v)}(?![a-z])", re.IGNORECASE)
            frac = sum(bool(pat.search(t)) for t in texts) / len(texts)
            w[v] = float(js.get("num_rows_total") or 0) * frac
        s = sum(w.values())
        if s > 0 and sum(1 for v in w.values() if v > 0) >= 2:
            # floor of 3% so every documented variant still appears in the corpus
            w = {k: max(v / s, VARIANT_FLOOR) for k, v in w.items()}
            t = sum(w.values())
            weights[canon] = {k: v / t for k, v in sorted(w.items())}
    if not weights:
        return None
    write_json({"source": "banglatlit", "variant_weights": weights}, layout.derived / "banglish_variants.json")
    return f"banglish_variants.json ({len(weights)} words)"


# --------------------------------------------------------------------------- manual files
DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%m.%d.%Y", "%d.%m.%Y", "%d-%m-%Y", "%m-%d-%Y"]


def parse_daily_dates(col: pd.Series):
    """Pick the ONE explicit format under which every value parses and the dates form
    a strictly increasing daily series (resolves m/d vs d/m ambiguity, e.g. 1/3/2011).
    Returns (DatetimeIndex, format) or (None, None)."""
    vals = col.astype(str).str.strip()
    for fmt in DATE_FORMATS:
        dt = pd.to_datetime(vals, format=fmt, errors="coerce")
        if dt.isna().any():
            continue
        step = dt.diff().dropna().dt.days
        if (step > 0).all() and (step == 1).mean() > 0.95:
            return pd.DatetimeIndex(dt), fmt
    return None, None


YORKSHIRE_MIN_PROPERTIES = 1500   # keep the larger DMAs; ours serve 12k-61k people
YORKSHIRE_MIN_READINGS_PER_DAY = 80  # of 96 quarter-hours
# Distribution DMAs have night/average flow 0.25-0.6. >= 0.8 means an inverted diurnal pattern
# (e.g. E1-208 peaks at 05:00: overnight tank/reservoir filling), not a residential DMA.
YORKSHIRE_MAX_NIGHT_RATIO = 0.8


def _read_yorkshire_area(path: Path) -> pd.DataFrame:
    """Real format (checked 2026-12): "DMA","Date","Time","Flow","Flow Validity Code" (long),
    Date dd/mm/yyyy, 15-min steps, validity V (valid) / M / I. Only V rows are kept."""
    head = pd.read_csv(path, nrows=5)
    print(f"[inspect] {path.name}: columns = {list(head.columns)}")
    print(head.to_string())
    df = pd.read_csv(path, usecols=["DMA", "Date", "Time", "Flow", "Flow Validity Code"],
                     dtype={"DMA": "int64", "Date": str, "Time": str, "Flow": "float64",
                            "Flow Validity Code": str})
    print(f"[inspect] {path.name}: rows={len(df)} DMAs={df['DMA'].nunique()} "
          f"validity={df['Flow Validity Code'].value_counts().to_dict()}")
    df = df[(df["Flow Validity Code"] == "V") & (df["Flow"] > 0)]
    df["ts"] = pd.to_datetime(df["Date"] + " " + df["Time"], format="%d/%m/%Y %H:%M:%S")
    return df[["DMA", "ts", "Flow"]]


def derive_yorkshire_files(layout: Layout, paths: list[Path], src_label: str):
    rd = layout.raw / "yorkshire"
    props = None
    pc = rd / "DMA Property Count 2016_2017.csv"
    if pc.exists():
        p = pd.read_csv(pc, encoding="utf-8-sig")
        props = dict(zip(p["DMA"], p["Number Of Household Properties"] + p["Number Of Non-Household Properties"]))
    repairs = None
    rp = rd / "Mains Repairs 2016-17.csv"
    if rp.exists():
        r = pd.read_csv(rp, encoding="utf-8-sig")
        r["date"] = pd.to_datetime(r["Date"], format="%d/%m/%Y", errors="coerce")
        repairs = r.dropna(subset=["date"])

    profiles, uplifts, leak_fracs, n_rep_used = [], [], [], 0
    n_dmas = n_small = n_sparse = 0
    atypical = []
    for path in paths:
        df = _read_yorkshire_area(path)
        area = path.name.split(" ")[0]
        for dma, g in df.groupby("DMA", sort=True):
            n_dmas += 1
            if props is not None and props.get(dma, 0) < YORKSHIRE_MIN_PROPERTIES:
                n_small += 1
                continue
            s = g.set_index("ts")["Flow"].sort_index()
            s = s[~s.index.duplicated()]
            cnt = s.resample("1D").count()
            good_days = cnt[cnt >= YORKSHIRE_MIN_READINGS_PER_DAY].index
            if len(good_days) < 200:
                n_sparse += 1
                continue
            s = s[s.index.normalize().isin(good_days)]
            prof = flow_profile(s, weekend_src=(5, 6), intraday=True)
            if "ar_phi" not in prof:
                continue
            if prof.get("night_avg_ratio_median", 0) >= YORKSHIRE_MAX_NIGHT_RATIO:
                atypical.append({"dma_ref": f"{area}-{dma}", "night_avg_ratio": prof["night_avg_ratio_median"]})
                continue
            prof["dma_ref"] = f"{area}-{dma}"
            prof["properties"] = int(props.get(dma, 0)) if props else None
            profiles.append(prof)
            if repairs is None:
                continue
            # real leak size: drop in minimum night flow across each mains repair
            hourly = s.resample("1h").mean()
            mnf = hourly[hourly.index.hour.isin([2, 3])].resample("1D").min()
            mean_flow = float(s.resample("1D").mean().median())
            for d in repairs.loc[repairs["DMA"] == dma, "date"]:
                pre = mnf.loc[d - pd.Timedelta(days=10): d - pd.Timedelta(days=1)].median()
                post = mnf.loc[d + pd.Timedelta(days=2): d + pd.Timedelta(days=11)].median()
                if np.isfinite(pre) and np.isfinite(post) and post > 0:
                    n_rep_used += 1
                    uplifts.append(float(pre / post - 1))
                    if pre - post > 0.02 * post:  # repair visibly lowered night flow
                        leak_fracs.append(float((pre - post) / mean_flow))
    if not profiles:
        return f"yorkshire: skipped (no usable DMA among {n_dmas})"
    up = np.array(uplifts) if uplifts else np.array([])
    rec = {"source": "yorkshire", "files": [p.name for p in paths], "input": src_label,
           "selection": {"min_properties": YORKSHIRE_MIN_PROPERTIES,
                         "min_valid_readings_per_day": YORKSHIRE_MIN_READINGS_PER_DAY,
                         "dmas_seen": n_dmas, "dropped_small": n_small, "dropped_sparse": n_sparse,
                         "max_night_avg_ratio": YORKSHIRE_MAX_NIGHT_RATIO, "dropped_atypical": atypical},
           "profiles": profiles, **_median_profiles(profiles),
           "repairs": {"n_repairs_with_flow": n_rep_used,
                       "mnf_uplift_before_repair_quantiles":
                           {q: float(np.quantile(up, q)) for q in (0.1, 0.25, 0.5, 0.75, 0.9)} if len(up) else {},
                       "share_with_visible_mnf_drop": float(len(leak_fracs) / n_rep_used) if n_rep_used else None,
                       "leak_frac_of_mean_flow": sorted(leak_fracs)}}
    write_json(rec, layout.derived / "yorkshire_profiles.json")
    return (f"yorkshire_profiles.json ({len(profiles)} DMAs profiled of {n_dmas}; "
            f"{len(leak_fracs)}/{n_rep_used} repairs with a visible night-flow drop)")


def derive_yorkshire(layout: Layout, path: str | None = None):
    """Cached area files (fetch --yorkshire-areas) or a manually supplied CSV."""
    if path:
        return derive_yorkshire_files(layout, [Path(path)], "manual --yorkshire-csv")
    files = sorted((layout.raw / "yorkshire").glob("[ENSW][1-5] 2016_2017.csv"))
    if not files:
        return None
    return derive_yorkshire_files(layout, files, "fetch --yorkshire-areas")


def temperature_response(cons: pd.Series, weather: pd.DataFrame) -> dict | None:
    """How daily demand responds to weather.
    beta_seasonal: slope of log demand (minus 365-day trend and weekday effect) on Tmax.
    beta_anomaly:  slope of the 31-day demand anomaly on the 31-day Tmax anomaly (short-term weather).
    rain_effect:   mean demand anomaly on >10 mm days minus dry (<1 mm) days."""
    df = pd.DataFrame({"c": np.log(cons)}).join(weather, how="inner").dropna()
    if len(df) < 400:
        return None
    dow = df.index.day_of_week
    x = df["c"] - df["c"].rolling(365, center=True, min_periods=180).mean()
    x = x - x.groupby(dow).transform("mean")
    m = x.notna()
    beta_seasonal = float(np.polyfit(df["tmax"][m], x[m], 1)[0])
    ca = df["c"] - df["c"].rolling(31, center=True, min_periods=15).mean()
    ca = ca - ca.groupby(dow).transform("mean")
    ta = df["tmax"] - df["tmax"].rolling(31, center=True, min_periods=15).mean()
    m = ca.notna() & ta.notna()
    beta_anomaly = float(np.polyfit(ta[m], ca[m], 1)[0])
    wet, dry = m & (df["precip"] > 10), m & (df["precip"] < 1)
    return {"beta_seasonal_per_c": beta_seasonal, "beta_anomaly_per_c": beta_anomaly,
            "anomaly_corr": float(np.corrcoef(ta[m], ca[m])[0, 1]),
            "rain_gt10mm_effect": float(ca[wet].mean() - ca[dry].mean()) if wet.sum() > 20 else None,
            "n_days": int(m.sum()), "n_rain_days": int(wet.sum())}


def derive_istanbul(layout: Layout, path: str | None):
    """Istanbul daily city consumption (Kaggle copy of the IBB open-data series).
    Real format (checked): Date (m/d/yyyy), ten reservoir columns, Total_Consumption (m3/day).
    Turkey's weekend is Sat+Sun, remapped to the Bangladesh Fri+Sat weekend."""
    if not path:
        return None
    path = Path(path)
    df = pd.read_csv(path, encoding="utf-8-sig")
    print(f"[inspect] {path.name}: columns = {list(df.columns)}")
    print(df.head(5).to_string())
    dcol = next((c for c in df.columns if c.strip().lower() in ("date", "tarih")), df.columns[0])
    idx, fmt = parse_daily_dates(df[dcol])
    if idx is None:
        return "istanbul: skipped (no unambiguous daily date format)"
    cons = [c for c in df.columns if "consum" in c.lower()]
    if not cons:
        return "istanbul: skipped (no consumption column)"
    s = pd.Series(pd.to_numeric(df[cons[0]], errors="coerce").values, index=idx).dropna()
    s = s[s > 0]
    print(f"[inspect] {path.name}: date format {fmt}, {s.index.min().date()}..{s.index.max().date()}, "
          f"{len(s)} days, column {cons[0]!r}")
    prof = flow_profile(s, weekend_src=(5, 6), intraday=False)
    if "ar_phi" not in prof:
        return "istanbul: skipped (too short)"
    monthly = s.groupby(s.index.month).mean()
    temp = None
    wf = sorted((layout.raw / "open_meteo").glob("istanbul_daily_*.json"))
    if wf:
        w = json.loads(wf[-1].read_text(encoding="utf-8"))["daily"]
        W = pd.DataFrame({"tmax": w["temperature_2m_max"], "precip": w["precipitation_sum"]},
                         index=pd.to_datetime(w["time"]))
        temp = temperature_response(s, W)
        print(f"[derive] istanbul temperature response: {temp}")
    write_json({"source": "istanbul", "file": path.name, "column": cons[0], "date_format": fmt,
                "first_date": str(s.index.min().date()), "last_date": str(s.index.max().date()),
                "seasonal_amplitude_max_over_min_month": float(monthly.max() / monthly.min()),
                "temperature_response": temp, **prof}, layout.derived / "istanbul_profile.json")
    return f"istanbul_profile.json (phi={prof['ar_phi']:.2f}, sigma={prof['sigma']:.4f}, days={len(s)})"


def derive_all(layout: Layout, yorkshire_csv=None, istanbul_csv=None) -> dict:
    out = {}
    for name, fn in [("open_meteo", derive_open_meteo), ("osm", derive_osm), ("battledim", derive_battledim),
                     ("nyc311", derive_nyc311), ("banglatlit", derive_banglatlit)]:
        try:
            out[name] = fn(layout)
        except Exception as e:
            log.warning("derive %s failed: %r", name, e)
            out[name] = f"failed: {e!r}"[:200]
    for name, fn, arg in [("yorkshire", derive_yorkshire, yorkshire_csv), ("istanbul", derive_istanbul, istanbul_csv)]:
        try:
            out[name] = fn(layout, arg)
        except Exception as e:
            log.warning("derive %s failed: %r", name, e)
            out[name] = f"failed: {e!r}"[:200]
    return out
