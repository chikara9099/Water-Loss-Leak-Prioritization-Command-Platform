# Public data sources: survey and how each is used

This survey covers Kaggle, Hugging Face, Zenodo, Mendeley, data.gov(.uk), HDX, NYC Open Data, OSM
and Open-Meteo. Nobody publishes real DMA data with leak labels, and nobody publishes a Bangla
water-complaint corpus. Real data therefore **calibrates** the generator: shapes, variance,
durations and vocabulary come from it, while the generator keeps control of the labels.
Licences were checked on the source pages where noted. Re-check them before any commercial use.

## Integrated (automatic in `python -m datagen fetch`)

| Source | Licence | Used for | Derived artifact |
|---|---|---|---|
| [Open-Meteo archive](https://open-meteo.com/en/docs/historical-weather-api), Dhaka 23.76N 90.38E, daily Tmax/Tmean/precip | CC BY 4.0 (free tier non-commercial) | Temperature-driven demand, real heat spells, rain dampening | `weather_dhaka.json` |
| [OSM Overpass](https://overpass-api.de) amenity=school/hospital/clinic/doctors within 1.5 km of each DMA centroid; place=neighbourhood/suburb/quarter within 3 km | ODbL | `critical_sites_extended.csv` (source=osm). Out-of-gazetteer landmark names for "unknown landmark" reports | `osm_sites.json`, `osm_places.json` |
| [BattLeDIM 2018](https://zenodo.org/record/4017658) (Zenodo, KIOS et al.): `2018_SCADA_Flows.csv`, `2018_SCADA_Pressures.csv`, `2018_Leakages.csv`, `dataset_configuration.yaml` (~33 MB total, each file < 50 MB; the 92 MB xlsx is not downloaded) | CC BY 4.0 | Daily flow AR(1) φ / σ / Student-t df and weekday factors. Leak incipient/abrupt share, ramp days, repair days, peak leak as a fraction of inflow. Pressure statistics are recorded but **not applied** (see DATA_NOTE) | `battledim_profile.json` |
| [NYC 311](https://data.cityofnewyork.us/d/erm2-nwe9) DEP "Water System" 2024: descriptor counts, plus created/closed timestamps for 5 descriptors (no addresses, no free text) | NYC Open Data ToU | Report intent prior (blended 50/50 with a Dhaka prior). Time-to-close for pressure surveys and no-leak-found WOs | `nyc311_profile.json` |
| [BanglaTLit](https://huggingface.co/datasets/aplycaebous/BanglaTLit) (HF datasets-server search API, ≤100 rows per spelling variant, romanised text only) | MIT | Relative frequency of Banglish spellings (pani/paani, chap/chaap, nai/nei, kom/kam, moyla/moila) | `banglish_variants.json` |

## Integrated as an opt-in download (large files)

| Source | Licence | Used for | How |
|---|---|---|---|
| [Yorkshire Water Leakage DMA 15-min data 2016/17](https://datamillnorth.org/dataset/yorkshire-water-leakage-dma-15-minute-data) (Datamill North) | CC BY 4.0 (Datamill North page) | **Real DMA flows.** Per-DMA AR(1) φ, σ, t-df, weekday factors and night/average ratio, kept for the 46 of 225 DMAs with ≥ 1,500 properties. **Real leak sizes**: drop in minimum night flow across 177 real mains repairs (`Mains Repairs 2016-17.csv`) | `python -m datagen fetch --yorkshire-areas E1 W1` (~160 MB per area; the 50 MB cap is lifted for this source only). Companion files (repairs 85 KB, property counts 39 KB) are fetched automatically. → `yorkshire_profiles.json` |

File format (checked): long format with columns `"DMA","Date","Time","Flow","Flow Validity Code"`,
dd/mm/yyyy, 15-min steps. Validity `V` (valid; 96% of rows), `M`, `I`; only `V` rows are used.
Flow is in the utility's unit (probably L/s); only ratios are used. A single file you download
yourself also works with `--yorkshire-csv PATH`.

## Manual-path input (cannot be fetched automatically)

| Source | Why manual | Flag |
|---|---|---|
| [Istanbul daily water intake and consumption](https://www.kaggle.com/datasets/fatihardazengin/istanbul-daily-water-intake-and-consumption-data) (Kaggle) | Kaggle downloads need a logged-in account or API token (no secrets in the repo). The original Istanbul municipality portal (data.ibb.gov.tr) timed out from our network | `--istanbul-csv PATH` → `istanbul_profile.json` (real city-level daily noise; used only when Yorkshire is absent). Format (checked): `Date` **m/d/yyyy** (detected automatically, never guessed day-first), ten reservoir columns, `Total_Consumption` m³/day; 4,797 consecutive days with no gaps |

**Both are used, for different things.** Yorkshire gives local noise, weekday shape and leak size
(one real DMA profile per synthetic DMA). Istanbul, joined to Open-Meteo Istanbul daily weather for
2011–2024, gives the demand response to temperature (+0.64% per °C) and rain (−3.2% on > 10 mm
days). Fallback order for the noise: Yorkshire > Istanbul > BattLeDIM > defaults.

## LLM-generated text

| Artifact | Model | Used for |
|---|---|---|
| `datagen/resources/llm_report_bank.jsonl` (198 phrases; prompt and metadata in `llm_report_bank.meta.json`) | **Claude Opus 5.5** (`claude-opus-5-5`, Anthropic), written in a Claude Code session on 2026-12-04; no API call at build time | 60% of water-intent report texts and all non-supply/off-topic texts. Rows are marked `source=llm_generated` |

## Surveyed, not integrated (and why)

| Source | Reason |
|---|---|
| LeakDB (Zenodo, 13.9 GB) | Too large. Only its incipient/abrupt leak taxonomy is reused |
| Kaggle water-leak datasets (ziya07, talha97s, gadingo, municipal SCADA logs), Kaggle synthetic consumption sets | Synthetic. Calibrating synthetic data on someone else's synthetic data adds nothing |
| Stockholm leak dataset (Zenodo 2026), BATADAL | Size unchecked / cyber-attack focus |
| [BanglaPSG](https://data.mendeley.com/datasets/kcr8zfmtvb) (Mendeley) | Closest domain match (real Bangla water grievances). Mendeley download, licence to confirm. **Deferred**: needs a manual download and intent weak-labelling |
| BnSentMix, bangla-youtube-comments (HF/Kaggle), BanglaTOD, bangla-ecom-voice-decisions | Useful for code-mix statistics, trilingual phrasing and `other` negatives. Deferred (time) |
| BMD station weather (Kaggle), GHCN by city | Ends 2020–2022, so it can't cover the 2025 window. Open-Meteo is used instead |
| DC Water main breaks, WSSC work orders, Rockville breaks | Would refine WO durations. Deferred |
| HDX health facilities, Bangladesh geodash ward boundaries | OSM via Overpass already covers sites. Boundaries need geo libraries outside the allowed dependency list |
| Kaggle "Dhaka hospitals (Google Maps)" | Scraped from Google Maps; licence unclear. Avoided |
| Kaggle "Bangladesh School Information List" | Mislabelled: contains US (Arkansas) districts |
