# Rough check of the R4 impact ranker: run the platform once a day, see where real leaks land in the queue.
# Truth = physical_leak_onset rows in data/labels/events.csv (active between start and end).
# Run: PYTHONPATH="backend;." .venv/Scripts/python.exe experiments/impact_ranker/quick_eval.py
import csv, json, random, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from app.intel import pipeline, ranker

ROOT = Path(__file__).resolve().parents[2]
P = lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
ev = list(csv.DictReader(open(ROOT / "data/labels/events.csv", encoding="utf8")))
leaks = [(e["dma_id"], P(e["start_ts"]), P(e["end_ts"])) for e in ev if e["type"] == "physical_leak_onset"]
noise = [(e["dma_id"], P(e["start_ts"]), P(e["end_ts"]), e["type"]) for e in ev if e["type"] != "physical_leak_onset"]

state = pipeline.build_state(("a", "b", "c", "d", "e", "h"))
VARIANTS = {
    "ranker (rank_score)": lambda i: i["rank_score"],
    "priority, no confidence": lambda i: i["priority"],
    "likelihood only": lambda i: i["likelihood"],
    "consequence only": lambda i: i["consequence"],
    "loss volume only": lambda i: i["factors"]["loss_volume"],
}
rng = random.Random(0)
stats = {k: {"days": 0, "hit1": 0, "hit3": 0, "rr": 0.0, "rec3": 0.0, "noise_top3": 0} for k in list(VARIANTS) + ["random"]}
day, end = datetime(2025, 9, 10, 6, tzinfo=timezone.utc), datetime(2025, 12, 3, 6, tzinfo=timezone.utc)
t0 = time.time()
while day <= end:
    now = day.strftime("%Y-%m-%dT%H:%M:%SZ")
    # give a leak 1 day to show up in daily data
    pos = {d for d, s, e in leaks if s + timedelta(days=1) <= day <= e}
    nz = {d for d, s, e, _ in noise if s <= day <= e + timedelta(days=1)} - pos
    if pos:
        items = ranker.build_queue(pipeline.run(state, now), state)["items"]
        for k in stats:
            if k == "random":
                order = [i["dma_id"] for i in items]; rng.shuffle(order)
            else:
                order = [i["dma_id"] for i in sorted(items, key=lambda i: (-VARIANTS[k](i), i["dma_id"]))]
            s = stats[k]; s["days"] += 1
            s["hit1"] += order[0] in pos
            s["hit3"] += any(d in pos for d in order[:3])
            s["rec3"] += len(pos & set(order[:3])) / min(3, len(pos))
            s["rr"] += 1 / (1 + min(order.index(d) for d in pos))
            s["noise_top3"] += any(d in nz for d in order[:3])
    day += timedelta(days=1)

out = {}
for k, s in stats.items():
    n = s["days"]
    out[k] = {"hit@1": round(s["hit1"] / n, 2), "hit@3": round(s["hit3"] / n, 2), "recall@3": round(s["rec3"] / n, 2),
              "MRR": round(s["rr"] / n, 2), "nuisance_in_top3": round(s["noise_top3"] / n, 2), "days": n}
    print(k, out[k])
print("secs", round(time.time() - t0))
json.dump(out, open(Path(__file__).parent / "results" / "results_quick.json", "w"), indent=1)
