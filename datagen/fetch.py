"""`python -m datagen fetch` - download and cache public data (public mode only).

Raw downloads -> data/external/raw/<source>/...
Derived small artifacts -> data/external/derived/*.json (see derive.py)
Provenance -> data/external/MANIFEST.json (url, fetch time, license, sha256)

Every source: at most 2 retries, then log + skip (the build falls back to the
offline defaults for that source). Nothing here ever blocks the build.
Sources larger than 50 MB are never auto-downloaded.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .io import read_original, sha256_file, write_json
from .paths import Layout

log = logging.getLogger("datagen.fetch")

USER_AGENT = "datagen/1.0 (NeuraHack hackathon synthetic-data generator; non-commercial)"
MAX_BYTES = 50 * 1024 * 1024
RETRIES = 2

SOURCES = {
    "open_meteo": {
        "license": "CC BY 4.0 (free API tier: non-commercial use)",
        "attribution": "Weather data by Open-Meteo.com (ERA5 reanalysis, Copernicus/ECMWF). "
                       "Zippenfenig, P. (2023). Open-Meteo.com Weather API. doi:10.5281/zenodo.7970649",
    },
    "osm_overpass": {
        "license": "ODbL 1.0",
        "attribution": "(c) OpenStreetMap contributors, data available under the Open Database License",
    },
    "battledim": {
        "license": "CC BY 4.0",
        "attribution": "Vrachimis, S.G. et al. (2020). Dataset of BattLeDIM: Battle of the Leakage Detection "
                       "and Isolation Methods. Zenodo. doi:10.5281/zenodo.4017658",
    },
    "nyc311": {
        "license": "NYC Open Data Terms of Use (public data, free reuse)",
        "attribution": "NYC OpenData, 311 Service Requests from 2010 to Present (erm2-nwe9), "
                       "City of New York. Aggregates only; no addresses or free text retained.",
    },
    "yorkshire": {
        "license": "CC BY 4.0 (per Datamill North dataset page)",
        "attribution": "Yorkshire Water, Leakage DMA 15 Minute Data 2016/17, via Datamill North "
                       "(datamillnorth.org/dataset/yorkshire-water-leakage-dma-15-minute-data)",
    },
    "istanbul": {
        "license": "Istanbul Metropolitan Municipality Open Data License (per Kaggle dataset page)",
        "attribution": "Istanbul Metropolitan Municipality (IBB) Open Data Portal, via Kaggle: "
                       "fatihardazengin/istanbul-daily-water-intake-and-consumption-data (manually supplied)",
    },
    "banglatlit": {
        "license": "MIT (per Hugging Face dataset card)",
        "attribution": "Fahim et al. (2024). BanglaTLit: A Benchmark Dataset for Back-Transliteration of "
                       "Romanized Bangla. Findings of EMNLP 2024. hf: aplycaebous/BanglaTLit",
    },
}

BATTLEDIM_FILES = [
    "README.txt",
    "dataset_configuration.yaml",
    "2018_Fixed_Leakages_Report.txt",
    "2018_SCADA_Flows.csv",
    "2018_SCADA_Pressures.csv",
    "2018_Leakages.csv",
]
BATTLEDIM_BASE = "https://zenodo.org/api/records/4017659/files/{}/content"

# Yorkshire Water (Datamill North). Area files are ~160 MB each, so they are OPT-IN
# (`fetch --yorkshire-areas E1 W1`); the user approved exceeding the 50 MB default for
# this source only. Companion files are small and fetched with any area.
YORKSHIRE_BASE = "https://datamillnorth.org/download/2zlgn/"
YORKSHIRE_AREAS = {
    "E1": "105d2790-e720-4c57-b924-9c922f339ed6", "E2": "796cd3c5-78e7-4f4f-a1d1-3cb93e0d8b0c",
    "E3": "9d4ef7f4-f0ca-4b18-bc39-835f26a96189", "E4": "6a7769b5-7cca-42f2-9b7d-2a030fb314e5",
    "E5": "b6e92eb3-7740-4438-8812-18721351a394", "N1": "647a0476-0dc6-4c5f-845f-a0102f1934b0",
    "N2": "62cb60c0-0888-45ac-8550-fb5021bdb362", "N3": "e2e9862b-8029-4d27-9984-a13889d9f17e",
    "N4": "7728e628-f816-4fe4-99f1-648af54df878", "N5": "5a10e857-430e-4320-9479-b955a24d7c7d",
    "S1": "5d7dfdb1-db10-4ab5-a885-8360b3335e91", "S2": "d52ed167-23f3-4ffc-a434-abd681b1732e",
    "S3": "628907f5-f67b-4031-a299-6a23c13ba8c0", "S4": "5b0519fd-b129-41a3-915f-6c18152151f0",
    "S5": "84b82d99-17fc-4214-a603-52ddba68ebf4", "W1": "6b20517c-7302-4bac-b06d-6ecfed46fba8",
    "W2": "48538540-aa12-44e7-9360-4db8f82e2359", "W3": "be2d8669-7944-4273-bba1-d6dd065e8612",
    "W4": "bf44dfc7-3186-4e87-9932-5df17d951230", "W5": "3c6a4efe-d004-4279-ae97-28ac43fe45b9",
}
YORKSHIRE_COMPANIONS = {
    "Mains Repairs 2016-17.csv": "d68be986-2edf-4253-9911-8fe528177579",
    "DMA Property Count 2016_2017.csv": "730cc173-e932-4dcb-9d01-f01f6233f40a",
}
YORKSHIRE_MAX_BYTES = 250 * 1024 * 1024

# Romanised spelling variants whose relative frequency we estimate from BanglaTLit.
BANGLISH_VARIANTS = {
    "pani": ["pani", "paani", "pany", "panee"],
    "chap": ["chap", "chaap", "chapp"],  # "cap" dropped: collides with the English word
    "nai": ["nai", "nei", "nay", "nae"],
    "kom": ["kom", "kam", "kum"],
    "moyla": ["moyla", "moila", "mayla"],
    "ashe": ["ashe", "ase", "asche", "ashche"],
}


# --------------------------------------------------------------------------- manifest
class Manifest:
    def __init__(self, path: Path):
        self.path = path
        self.data = {"entries": {}, "failures": {}}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
                self.data.setdefault("entries", {})
                self.data.setdefault("failures", {})
            except json.JSONDecodeError:
                pass

    def record(self, key: str, source: str, url: str, path: Path, extra: dict | None = None):
        self.data["entries"][key] = {
            "source": source,
            "url": url,
            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "license": SOURCES[source]["license"],
            "attribution": SOURCES[source]["attribution"],
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size,
            "path": Path(path).resolve().relative_to(self.path.parent.resolve()).as_posix(),
            **(extra or {}),
        }
        self.data["failures"].pop(source, None)

    def fail(self, source: str, msg: str):
        self.data["failures"][source] = {
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "error": msg[:500]}

    def save(self):
        write_json(self.data, self.path)


# --------------------------------------------------------------------------- http
def _get(url: str, *, params=None, data=None, stream=False, timeout=90):
    import requests  # local import: offline builds never need it

    last = None
    for attempt in range(RETRIES + 1):
        try:
            if data is not None:
                r = requests.post(url, data=data, timeout=timeout, headers={"User-Agent": USER_AGENT})
            else:
                r = requests.get(url, params=params, timeout=timeout, stream=stream,
                                 headers={"User-Agent": USER_AGENT})
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:  # network errors
            last = repr(e)
        if attempt < RETRIES:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(last or "unknown error")


def _download(url: str, dest: Path, *, params=None, max_bytes: int = MAX_BYTES) -> Path:
    r = _get(url, params=params, stream=True)
    size = int(r.headers.get("Content-Length") or 0)
    if size > max_bytes:
        r.close()
        raise RuntimeError(f"refusing to download {size/1e6:.1f} MB (> {max_bytes/1e6:.0f} MB limit): {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    n = 0
    with open(tmp, "wb") as f:
        for chunk in r.iter_content(1 << 16):
            n += len(chunk)
            if n > max_bytes:
                f.close()
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"download exceeded {max_bytes/1e6:.0f} MB, aborted: {url}")
            f.write(chunk)
    tmp.replace(dest)
    return dest


def _write_json_raw(obj, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
    return dest


# --------------------------------------------------------------------------- window
def generation_window(days: int) -> tuple[str, str]:
    """Union of all per-DMA backcast windows (+ the original/scenario days)."""
    m = read_original("dma_metrics")
    firsts = m.groupby("dma_id")["ts"].min()
    first_min = min(datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ") for t in firsts)
    start = first_min - timedelta(days=days)
    end = datetime(2025, 12, 3)  # last scenario day (scenario D)
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- sources
def fetch_open_meteo(layout: Layout, man: Manifest, days: int, force: bool):
    start, end = generation_window(max(days, 365))
    dest = layout.raw / "open_meteo" / f"dhaka_daily_{start}_{end}.json"
    if dest.exists() and not force:
        log.info("open_meteo: cached %s", dest.name)
        return
    url = "https://archive-api.open-meteo.com/v1/archive"
    params = dict(latitude=23.76, longitude=90.38, start_date=start, end_date=end,
                  daily="temperature_2m_max,temperature_2m_mean,precipitation_sum",
                  timezone="Asia/Dhaka")
    r = _get(url, params=params)
    _write_json_raw(r.json(), dest)
    man.record("open_meteo/dhaka_daily", "open_meteo",
               r.url, dest, {"window": [start, end]})
    log.info("open_meteo: saved %s", dest.name)


def fetch_open_meteo_istanbul(layout: Layout, man: Manifest, istanbul_csv: str, force: bool):
    """Daily Istanbul weather over the Istanbul consumption record, to estimate how demand
    responds to temperature and rain (calibrates the Dhaka background sensitivity)."""
    import pandas as pd

    from .derive import parse_daily_dates
    d = pd.read_csv(istanbul_csv, encoding="utf-8-sig")
    idx, _ = parse_daily_dates(d[d.columns[0]])
    if idx is None:
        raise RuntimeError("could not parse Istanbul dates")
    start, end = idx.min().strftime("%Y-%m-%d"), idx.max().strftime("%Y-%m-%d")
    dest = layout.raw / "open_meteo" / f"istanbul_daily_{start}_{end}.json"
    if dest.exists() and not force:
        return
    url = "https://archive-api.open-meteo.com/v1/archive"
    r = _get(url, params=dict(latitude=41.01, longitude=28.98, start_date=start, end_date=end,
                              daily="temperature_2m_max,precipitation_sum", timezone="Europe/Istanbul"))
    _write_json_raw(r.json(), dest)
    man.record("open_meteo/istanbul_daily", "open_meteo", r.url, dest, {"window": [start, end]})


def fetch_osm(layout: Layout, man: Manifest, force: bool):
    master = read_original("dma_master")
    dest_sites = layout.raw / "osm" / "critical_sites_overpass.json"
    dest_places = layout.raw / "osm" / "places_overpass_v2.json"  # v2: query returns coordinates
    url = "https://overpass-api.de/api/interpreter"
    if force or not dest_sites.exists():
        parts = [f'nwr(around:1500,{r.centroid_lat},{r.centroid_lon})'
                 f'["amenity"~"^(school|hospital|clinic|doctors)$"];' for r in master.itertuples()]
        q = "[out:json][timeout:120];(" + "".join(parts) + ");out center tags;"
        r = _get(url, data={"data": q}, timeout=180)
        _write_json_raw(r.json(), dest_sites)
        man.record("osm/critical_sites", "osm_overpass", url + "  [query: amenity school|hospital|clinic|doctors "
                   "within 1500 m of each DMA centroid]", dest_sites)
        log.info("osm: saved %s", dest_sites.name)
    if force or not dest_places.exists():
        parts = [f'node(around:3000,{r.centroid_lat},{r.centroid_lon})'
                 f'["place"~"^(neighbourhood|suburb|quarter)$"];' for r in master.itertuples()]
        q = "[out:json][timeout:120];(" + "".join(parts) + ");out body;"
        r = _get(url, data={"data": q}, timeout=180)
        _write_json_raw(r.json(), dest_places)
        man.record("osm/places", "osm_overpass", url + "  [query: place neighbourhood|suburb|quarter "
                   "within 3000 m of each DMA centroid]", dest_places)
        log.info("osm: saved %s", dest_places.name)


def fetch_battledim(layout: Layout, man: Manifest, force: bool):
    for name in BATTLEDIM_FILES:
        dest = layout.raw / "battledim" / name
        if dest.exists() and not force:
            continue
        url = BATTLEDIM_BASE.format(name)
        _download(url, dest)
        man.record(f"battledim/{name}", "battledim", url, dest)
        log.info("battledim: saved %s", name)


NYC_DESCRIPTORS = {
    "No Water (WNW)": "no_water",
    "LOW WATER PRESSURE - WLWP": "low_pressure",
    "Leak (Use Comments) (WA2)": "visible_leak",
    "Possible Water Main Break (Use Comments) (WA1)": "visible_leak",
    "Dirty Water (WE)": "dirty_water",
}


def fetch_nyc311(layout: Layout, man: Manifest, force: bool):
    url = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"
    base_where = ("agency='DEP' AND complaint_type='Water System' AND "
                  "created_date between '2024-01-01T00:00:00' and '2024-12-31T23:59:59'")
    dest_counts = layout.raw / "nyc311" / "dep_water_descriptor_counts_2024.json"
    if force or not dest_counts.exists():
        q = {"$select": "descriptor, count(*) as n", "$where": base_where,
             "$group": "descriptor", "$order": "n DESC", "$limit": 200}
        r = _get(url, params=q)
        _write_json_raw(r.json(), dest_counts)
        man.record("nyc311/descriptor_counts", "nyc311", r.url, dest_counts)
    # Only created/closed timestamps + descriptor (no address, no free text).
    for desc in NYC_DESCRIPTORS:
        safe = "".join(ch if ch.isalnum() else "_" for ch in desc)[:40]
        dest = layout.raw / "nyc311" / f"durations_{safe}.json"
        if dest.exists() and not force:
            continue
        q = {"$select": "created_date, closed_date",
             "$where": base_where + f" AND descriptor='{desc}' AND status='Closed' AND closed_date IS NOT NULL",
             "$order": "created_date", "$limit": 5000}
        r = _get(url, params=q)
        _write_json_raw(r.json(), dest)
        man.record(f"nyc311/durations/{safe}", "nyc311", r.url, dest)
    log.info("nyc311: done")


def fetch_banglatlit(layout: Layout, man: Manifest, force: bool):
    url = "https://datasets-server.huggingface.co/search"
    for canon, variants in BANGLISH_VARIANTS.items():
        for v in variants:
            dest = layout.raw / "banglatlit" / f"search_{v}.json"
            if dest.exists() and not force:
                continue
            params = dict(dataset="aplycaebous/BanglaTLit", config="default", split="train",
                          query=v, offset=0, length=100)
            r = _get(url, params=params)
            js = r.json()
            # keep only the romanised text column (drop ids) to stay minimal
            slim = {"num_rows_total": js.get("num_rows_total"),
                    "texts": [row["row"].get("text_transliterated") for row in js.get("rows", [])]}
            _write_json_raw(slim, dest)
            man.record(f"banglatlit/{v}", "banglatlit", r.url, dest)
    log.info("banglatlit: done")


def fetch_yorkshire(layout: Layout, man: Manifest, areas, force: bool):
    if not areas:
        log.info("yorkshire: no --yorkshire-areas given; skipped (opt-in, ~160 MB per area)")
        return
    from urllib.parse import quote
    files = {f"{a} 2016_2017.csv": YORKSHIRE_AREAS[a] for a in areas}
    files.update(YORKSHIRE_COMPANIONS)
    for name, uid in files.items():
        dest = layout.raw / "yorkshire" / name
        if dest.exists() and not force:
            continue
        url = YORKSHIRE_BASE + uid + "/" + quote(name)
        log.info("yorkshire: downloading %s", name)
        _download(url, dest, max_bytes=YORKSHIRE_MAX_BYTES)
        man.record(f"yorkshire/{name}", "yorkshire", url, dest)


FETCHERS = {
    "open_meteo": lambda L, M, a: fetch_open_meteo(L, M, a.days, a.force),
    "osm_overpass": lambda L, M, a: fetch_osm(L, M, a.force),
    "battledim": lambda L, M, a: fetch_battledim(L, M, a.force),
    "nyc311": lambda L, M, a: fetch_nyc311(L, M, a.force),
    "banglatlit": lambda L, M, a: fetch_banglatlit(L, M, a.force),
    "yorkshire": lambda L, M, a: fetch_yorkshire(L, M, a.yorkshire_areas, a.force),
}


def run_fetch(layout: Layout, args) -> dict:
    layout.ensure()
    man = Manifest(layout.manifest)
    status = {}
    skip = set(args.skip or [])
    for name, fn in FETCHERS.items():
        if name in skip:
            status[name] = "skipped"
            continue
        try:
            fn(layout, man, args)
            status[name] = "ok"
        except Exception as e:
            log.warning("%s: fetch failed after %d retries -> offline fallback. %s", name, RETRIES, e)
            man.fail(name, str(e))
            status[name] = f"failed: {e}"[:200]
        man.save()
    if args.istanbul_csv:
        man.record("istanbul/manual", "istanbul",
                   "https://www.kaggle.com/datasets/fatihardazengin/istanbul-daily-water-intake-and-consumption-data",
                   Path(args.istanbul_csv), {"supplied": "manually by user"})
        if "open_meteo" not in skip:
            try:
                fetch_open_meteo_istanbul(layout, man, args.istanbul_csv, args.force)
            except Exception as e:
                log.warning("open_meteo (Istanbul) failed -> Istanbul temperature response skipped. %s", e)
                man.fail("open_meteo_istanbul", str(e))
    from .derive import derive_all
    derived = derive_all(layout, yorkshire_csv=args.yorkshire_csv, istanbul_csv=args.istanbul_csv)
    status["derived"] = derived
    man.save()
    return status
