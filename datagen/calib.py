"""Calibration parameters: offline defaults, optionally replaced by profiles
derived from cached public data (public mode). Every parameter records which
source it came from; this goes into data/generated/build_info.json.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

import numpy as np

from .paths import Layout

log = logging.getLogger("datagen.calib")

# Bangladesh week, Mon..Sun (weekend = Fri, Sat). Assumed defaults.
WD_RESIDENTIAL = [0.993, 0.993, 0.993, 0.993, 1.028, 1.013, 0.993]
WD_COMMERCIAL = [1.045, 1.045, 1.045, 1.045, 0.80, 0.90, 1.045]

# 'other' = not a supply problem (billing, connection, meter, waterlogging, drainage, off-topic);
# raised from 0.15 to 0.22 so the classifier sees enough negatives.
DEFAULT_INTENT_PRIOR = {"low_pressure": 0.27, "no_water": 0.25, "dirty_water": 0.16,
                        "visible_leak": 0.10, "other": 0.22}

DEFAULT_BANGLISH = {
    "pani": {"pani": 0.62, "paani": 0.25, "pany": 0.08, "panee": 0.05},
    "chap": {"chap": 0.58, "chaap": 0.32, "chapp": 0.10},
    "nai": {"nai": 0.55, "nei": 0.30, "nay": 0.10, "nae": 0.05},
    "kom": {"kom": 0.65, "kam": 0.25, "kum": 0.10},
    "moyla": {"moyla": 0.60, "moila": 0.30, "mayla": 0.10},
    "ashe": {"ashe": 0.45, "ase": 0.30, "asche": 0.15, "ashche": 0.10},
}

# Work-order time-to-close (hours), lognormal. Assumed defaults.
DEFAULT_CLOSE = {
    "suspected_leak": {"median_h": 72.0, "sigma_log_h": 0.8},
    "pressure_survey": {"median_h": 96.0, "sigma_log_h": 0.7},
    "meter_audit": {"median_h": 168.0, "sigma_log_h": 0.6},
    "illegal_connection_review": {"median_h": 240.0, "sigma_log_h": 0.5},
}


@dataclass
class Calib:
    mode: str
    noise: dict = field(default_factory=lambda: {"ar_phi": 0.45, "sigma": 0.022, "t_df": 6.0})
    noise_source: str = "default"
    weekday_residential: list = field(default_factory=lambda: list(WD_RESIDENTIAL))
    weekday_source: str = "default"
    leaks: dict = field(default_factory=dict)
    leaks_source: str = "default"
    pressure: dict = field(default_factory=lambda: {"alpha": 0.8, "benign_share": 0.15})
    pressure_source: str = "default"
    pressure_reference: dict = field(default_factory=dict)
    weather: dict | None = None
    weather_source: str = "synthetic_climatology"
    intent_prior: dict = field(default_factory=lambda: dict(DEFAULT_INTENT_PRIOR))
    intent_source: str = "default"
    close: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_CLOSE)))
    close_source: str = "default"
    banglish: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_BANGLISH)))
    banglish_source: str = "default"
    osm_sites: list | None = None
    osm_places: list | None = None
    fallbacks: list = field(default_factory=list)
    noise_pool: list | None = None
    beta_temp: float = 0.012  # fractional demand change per deg C (assumption; Istanbul in public mode)
    rain_factor: float = 0.975  # demand multiplier on >10 mm days (assumption; Istanbul in public mode)
    weather_response_source: str = "default"

    @property
    def metrics_row_source(self) -> str:
        return "derived_yorkshire" if self.noise_source == "yorkshire" else "generated"

    # ---------------------------------------------------------------- per-DMA noise
    def noise_for(self, k: int, rng: np.random.Generator) -> tuple[dict, list, str]:
        """Noise params + residential weekday factors for our k-th DMA.
        With a Yorkshire pool, each DMA gets ONE real Yorkshire DMA's own profile
        (keeps the real between-DMA spread instead of a single median)."""
        if self.noise_pool:
            p = self.noise_pool[int(rng.integers(len(self.noise_pool)))]
            wd = np.array(p.get("weekday_factors_bd_mon_to_sun") or self.weekday_residential, dtype=float)
            return ({"ar_phi": p["ar_phi"], "sigma": float(np.clip(p["sigma"], 0.005, 0.08)),
                     "t_df": p.get("t_df", 30.0)}, list(wd / wd.mean()), p.get("dma_ref", "?"))
        return self.noise, self.weekday_residential, self.noise_source

    # ---------------------------------------------------------------- leak sampling
    def sample_leak(self, rng: np.random.Generator) -> dict:
        """Each component is sampled from its empirical list when available
        (shape/ramp/repair: BattLeDIM; size: Yorkshire repairs, else BattLeDIM), else defaults."""
        lk = self.leaks
        shape = "incipient" if rng.random() < lk.get("incipient_share", 0.55) else "abrupt"
        ramp = (float(rng.choice(lk["ramp_days"])) * float(rng.lognormal(0, 0.2)) if lk.get("ramp_days")
                else float(rng.lognormal(np.log(6), 0.35)))
        repair = (float(rng.choice(lk["repair_days"])) * float(rng.lognormal(0, 0.2)) if lk.get("repair_days")
                  else float(rng.lognormal(np.log(14), 0.5)))
        frac = (float(rng.choice(lk["peak_frac_of_inflow"])) * float(rng.lognormal(0, 0.25))
                if lk.get("peak_frac_of_inflow") else float(rng.lognormal(np.log(0.08), 0.6)))
        return {"shape": shape,
                "ramp_days": float(np.clip(ramp, 3, 10)) if shape == "incipient" else 0.0,
                "repair_days": float(np.clip(repair, 4, 40)),
                "peak_frac": float(np.clip(frac, 0.02, 0.35))}


def _load(layout: Layout, name: str):
    p = layout.derived / name
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def load_calib(layout: Layout, mode: str) -> Calib:
    c = Calib(mode=mode)
    if mode != "public":
        return c

    def miss(src):
        c.fallbacks.append(src)
        log.warning("public mode: %s not available in cache -> offline defaults", src)

    york, ist, bd = (_load(layout, "yorkshire_profiles.json"), _load(layout, "istanbul_profile.json"),
                     _load(layout, "battledim_profile.json"))
    for name, prof in (("yorkshire", york), ("istanbul", ist),
                       ("battledim", bd.get("flow_profile") if bd else None)):
        if prof and "ar_phi" in prof and "sigma" in prof:
            c.noise = {"ar_phi": prof["ar_phi"], "sigma": float(np.clip(prof["sigma"], 0.005, 0.08)),
                       "t_df": prof.get("t_df", 30.0)}
            c.noise_source = name
            if name == "yorkshire" and prof.get("profiles"):
                c.noise_pool = [q for q in prof["profiles"] if "ar_phi" in q and "sigma" in q]
            if prof.get("weekday_factors_bd_mon_to_sun"):
                wd = np.array(prof["weekday_factors_bd_mon_to_sun"], dtype=float)
                c.weekday_residential = list(wd / wd.mean())
                c.weekday_source = name
            break
    else:
        miss("flow profile (yorkshire/istanbul/battledim)")

    if bd and bd.get("leaks", {}).get("repair_days"):
        c.leaks = bd["leaks"]
        c.leaks_source = "battledim"
        # BattLeDIM pressure statistics are recorded for reference only (build_info.json):
        # L-Town runs at ~30-55 m head, Dhaka starter data implies ~13-16 m, so relative
        # drops do not transfer (alpha ~0.1 there would make every event a ~1% blip).
        p = bd.get("pressure") or {}
        c.pressure_reference = {"battledim_alpha": p.get("alpha_drop_per_leak_frac"),
                                "battledim_benign_share_raw": p.get("benign_share_raw")}
    else:
        miss("battledim leak/pressure profile")
    yl = [f for f in ((york or {}).get("repairs", {}).get("leak_frac_of_mean_flow") or []) if 0.01 <= f <= 0.35]
    if len(yl) >= 10:
        c.leaks = {**c.leaks, "peak_frac_of_inflow": yl}
        c.leaks_source = "yorkshire_repairs(size)+" + c.leaks_source + "(shape,ramp,repair)"

    # Istanbul (13 years) calibrates the BACKGROUND weather sensitivity, independently of which
    # source supplies the noise. Heat-surge EVENTS keep the Data_Pack signature magnitude.
    tr = (ist or {}).get("temperature_response")
    if tr and tr.get("beta_seasonal_per_c") is not None:
        c.beta_temp = float(np.clip(tr["beta_seasonal_per_c"], 0.0, 0.03))
        if tr.get("rain_gt10mm_effect") is not None:
            c.rain_factor = float(1 + np.clip(tr["rain_gt10mm_effect"], -0.08, 0.0))
        c.weather_response_source = "istanbul"
    else:
        miss("istanbul temperature response")

    w = _load(layout, "weather_dhaka.json")
    if w:
        c.weather = w
        c.weather_source = "open_meteo"
    else:
        miss("open_meteo weather")

    nyc = _load(layout, "nyc311_profile.json")
    if nyc and nyc.get("intent_shares"):
        # Blend 50/50 with the Dhaka prior: NYC shares are a real reference but a
        # different network/climate; 'other' is kept from the Dhaka prior.
        s = nyc["intent_shares"]
        blended = {k: 0.5 * DEFAULT_INTENT_PRIOR[k] + 0.5 * s.get(k, 0.0) * (1 - DEFAULT_INTENT_PRIOR["other"])
                   for k in DEFAULT_INTENT_PRIOR if k != "other"}
        blended["other"] = DEFAULT_INTENT_PRIOR["other"]
        tot = sum(blended.values())
        c.intent_prior = {k: v / tot for k, v in blended.items()}
        c.intent_source = "nyc311_blend"
        tc = nyc.get("time_to_close", {})
        mapping = {"visible_leak": "suspected_leak", "low_pressure": "pressure_survey"}
        for intent, wo_type in mapping.items():
            if intent in tc:
                # 311 closure = service-request closure (not repair); sigma capped at 1.0
                c.close[wo_type] = {"median_h": tc[intent]["median_h"],
                                    "sigma_log_h": float(min(tc[intent]["sigma_log_h"], 1.0))}
                c.close_source = "nyc311"
    else:
        miss("nyc311 profile")

    bl = _load(layout, "banglish_variants.json")
    if bl and bl.get("variant_weights"):
        for k, v in bl["variant_weights"].items():
            if v:
                c.banglish[k] = v
        c.banglish_source = "banglatlit"
    else:
        miss("banglatlit variants")

    osm = _load(layout, "osm_sites.json")
    if osm:
        c.osm_sites = osm["sites"]
    else:
        miss("osm sites")
    pl = _load(layout, "osm_places.json")
    if pl:
        c.osm_places = pl["places"]
    else:
        miss("osm places")
    return c
