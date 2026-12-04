"""Critical sites: originals + (offline) synthetic sites for DMAs with few sites,
or (public) OpenStreetMap schools/hospitals/clinics within 1.5 km of a DMA
centroid, assigned to the nearest centroid (dma_assignment=approximate)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import GENERATOR_VERSION
from .calib import Calib
from .io import fmt, read_original
from .rng import stream


def _hav_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(lon2 - lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def build_sites(seed: int, calib: Calib, anonymize_osm: bool = False) -> pd.DataFrame:
    rng = stream(seed, "sites")
    master = read_original("dma_master")
    orig = read_original("critical_sites")
    rows = []
    for r in orig.to_dict("records"):
        rows.append({**r, "source": "original", "generator_version": "", "seed": "",
                     "dma_assignment": "given", "osm_id": ""})
    if calib.osm_sites:
        lat = master["centroid_lat"].astype(float).values
        lon = master["centroid_lon"].astype(float).values
        for k, s in enumerate(calib.osm_sites, 1):
            dist = _hav_m(lat, lon, s["lat"], s["lon"])
            j = int(np.argmin(dist))
            if dist[j] > 1500:
                continue
            name = s["name"] or f"Unnamed {s['site_type']} (OSM {s['osm_id']})"
            if anonymize_osm:
                name = f"OSM {s['site_type']} {k:04d}"
            rows.append({"site_id": f"SITE-OSM-{s['osm_id'].replace('/', '-')}", "name": name,
                         "site_type": s["site_type"], "dma_id": master["dma_id"].iloc[j],
                         "lat": fmt(s["lat"], 6), "lon": fmt(s["lon"], 6), "source": "osm",
                         "generator_version": GENERATOR_VERSION, "seed": "",
                         "dma_assignment": "approximate", "osm_id": s["osm_id"]})
    else:  # offline: give every DMA 1-3 synthetic critical sites
        k = 0
        for m in master.itertuples():
            for _ in range(int(rng.integers(1, 4))):
                k += 1
                st = ["school", "clinic", "hospital", "other"][int(rng.choice(4, p=[0.5, 0.3, 0.1, 0.1]))]
                label = {"school": "Primary School", "clinic": "Community Clinic", "hospital": "General Hospital",
                         "other": "Community Centre"}[st]
                rows.append({"site_id": f"SITE-G-{k:03d}", "name": f"{m.name} {label} (synthetic {k})",
                             "site_type": st, "dma_id": m.dma_id,
                             "lat": fmt(float(m.centroid_lat) + rng.normal(0, 0.002), 4),
                             "lon": fmt(float(m.centroid_lon) + rng.normal(0, 0.002), 4),
                             "source": "generated", "generator_version": GENERATOR_VERSION, "seed": str(seed),
                             "dma_assignment": "synthetic", "osm_id": ""})
    df = pd.DataFrame(rows, columns=list(orig.columns) + ["source", "generator_version", "seed",
                                                         "dma_assignment", "osm_id"])
    return df.sort_values("site_id", kind="mergesort").reset_index(drop=True)
