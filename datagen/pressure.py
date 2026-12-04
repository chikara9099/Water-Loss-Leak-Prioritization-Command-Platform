"""Pressure events coupled to injected leaks, plus benign (demand-peak) events.

drop_frac = alpha * leak_frac_of_inflow * (1 + noise); pressure = P0 * (1 - drop_frac)
alpha (relative pressure drop per relative leak flow) and the benign share come
from BattLeDIM in public mode, else defaults (0.8, 15%).
Severity from pressure (consistent with the starter rows 155/142/128 kPa):
  >= 148 kPa -> low,  134-148 -> medium,  < 134 -> high.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import GENERATOR_VERSION
from .calib import Calib
from .io import fmt
from .metrics import DAY, MetricsResult, ts
from .rng import stream

KNOWN_SENSORS = {"DMA-GUL-014": "SNS-GUL-14A", "DMA-MDP-007": "SNS-MDP-07B", "DMA-DHN-003": "SNS-DHN-03"}


def sensor_for(dma_id: str) -> str:
    if dma_id in KNOWN_SENSORS:
        return KNOWN_SENSORS[dma_id]
    _, zone, num = dma_id.split("-")
    return f"SNS-{zone}-{int(num):02d}A"


def severity(p: float) -> str:
    return "low" if p >= 148 else ("medium" if p >= 134 else "high")


def build_pressure(seed: int, mr: MetricsResult, calib: Calib):
    rng = stream(seed, "pressure")
    alpha, benign_share = calib.pressure["alpha"], calib.pressure["benign_share"]
    recs, labels = [], []
    p0 = {d: float(rng.uniform(165, 185)) for d in sorted(mr.series)}

    def feed_status(s, i):
        if s.stale[i]:
            return "offline" if (i > 0 and s.stale[i - 1] and rng.random() < 0.5) else "stale"
        return "live"

    # leak-linked events: daily hazard grows with leak fraction, highest in the first days
    for lk in mr.leaks:
        s = mr.series[lk["dma_id"]]
        for i, day in enumerate(s.dates):
            if s.leak_event[i] != lk["event_id"]:
                continue
            frac = s.leak_kl[i] / s.anchor["I0"]
            age = (day + DAY / 2 - lk["onset"]) / DAY
            hazard = 1 - np.exp(-(3.0 * frac) * (2.0 if age < 3 else 1.0) * 4)
            if rng.random() >= hazard:
                continue
            drop = float(np.clip(alpha * frac * rng.lognormal(0, 0.25), 0.02, 0.45))
            p = p0[lk["dma_id"]] * (1 - drop)
            hour = int(rng.integers(0, 24))
            start = max(day + pd.Timedelta(hours=hour, minutes=int(rng.integers(0, 60))), lk["onset"])
            if start >= day + DAY:
                continue
            dur = pd.Timedelta(minutes=int(np.clip(rng.lognormal(np.log(180), 0.6), 30, 18 * 60)))
            recs.append({"dma_id": lk["dma_id"], "ts_start": start, "dur": dur, "p": p,
                         "feed": feed_status(s, i), "benign": False, "link": lk["event_id"], "drop": drop})

    # benign events: evening demand peaks (18-22 local = 12-16Z), more likely on heat days
    n_leak = len(recs)
    n_benign = max(3, int(round(benign_share / (1 - benign_share) * n_leak)))
    cand = [(d, i) for d in sorted(mr.series) for i in range(len(mr.series[d].dates))
            if mr.series[d].leak_kl[i] == 0]
    w = np.array([2.5 if mr.series[d].heat[i] else 1.0 for d, i in cand])
    pick = rng.choice(len(cand), size=min(n_benign, len(cand)), replace=False, p=w / w.sum())
    for k in sorted(pick):
        d, i = cand[k]
        s = mr.series[d]
        drop = float(np.clip(rng.lognormal(np.log(0.07), 0.35), 0.03, 0.22))
        start = s.dates[i] + pd.Timedelta(hours=int(rng.integers(12, 17)), minutes=int(rng.integers(0, 60)))
        dur = pd.Timedelta(minutes=int(np.clip(rng.lognormal(np.log(90), 0.5), 20, 300)))
        recs.append({"dma_id": d, "ts_start": start, "dur": dur, "p": p0[d] * (1 - drop),
                     "feed": feed_status(s, i), "benign": True, "link": "", "drop": drop})

    recs.sort(key=lambda r: (r["ts_start"], r["dma_id"]))
    rows = []
    for j, r in enumerate(recs, 1):
        eid = f"PE-G-{j:05d}"
        open_ended = rng.random() < 0.05
        rows.append({"event_id": eid, "dma_id": r["dma_id"], "ts_start": ts(r["ts_start"].floor("min")),
                     "ts_end": "" if open_ended else ts((r["ts_start"] + r["dur"]).floor("min")),
                     "severity": severity(r["p"]), "pressure_kpa": fmt(r["p"], 1),
                     "sensor_id": sensor_for(r["dma_id"]), "feed_status": r["feed"],
                     "source": "generated", "generator_version": GENERATOR_VERSION, "seed": str(seed)})
        labels.append({"event_id": eid, "is_benign": str(r["benign"]).lower(), "linked_event_id": r["link"],
                       "true_drop_frac": fmt(r["drop"], 4), "baseline_kpa": fmt(p0[r["dma_id"]], 1)})
    return pd.DataFrame(rows), pd.DataFrame(labels)
