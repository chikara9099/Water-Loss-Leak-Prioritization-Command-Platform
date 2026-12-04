# Temporary history maker so R1 has a 28-day baseline.
# Will be replaced by the real generator (data/generator.py) once it is in the database.
import random
from datetime import datetime, timedelta

from app.common.schema import DAILY


def make_history(rows, days=35, seed=42):
    rnd = random.Random(seed)

    first_rows = {}
    for r in rows:
        if r["obs_type"] != DAILY or r["is_generated"]:
            continue
        old = first_rows.get(r["dma_id"])
        if old is None or r["ts"] < old["ts"]:
            first_rows[r["dma_id"]] = r

    new_rows = []
    for dma_id in sorted(first_rows):
        a = first_rows[dma_id]
        cons0 = a["metered_consumption_kl"]
        loss0 = a["inflow_kl"] - cons0
        nf0 = a["night_flow_kl_h"]
        day0 = datetime.strptime(a["ts"], "%Y-%m-%dT%H:%M:%SZ")

        for k in range(1, days + 1):
            day = day0 - timedelta(days=k)
            # no weekday pattern: the Data_Pack rows do not show one
            cons = cons0 * (1 + rnd.gauss(0, 0.015))
            loss = loss0 * (1 + rnd.gauss(0, 0.05))
            nf = nf0 * (1 + rnd.gauss(0, 0.015))
            new_rows.append({
                "dma_id": dma_id,
                "ts": day.strftime("%Y-%m-%dT00:00:00Z"),
                "obs_type": DAILY,
                "metered_consumption_kl": round(cons, 1),
                "night_flow_kl_h": round(nf, 2),
                "inflow_kl": round(cons + loss, 1),
                "flags": ["ok"],
                "is_generated": True,
                "source": "synthetic_v1",
            })
    return new_rows
