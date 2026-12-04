"""Python load test with the same traffic mix as ops/k6/load.js, for machines without k6/Docker.

    python ops/loadtest.py --base http://localhost:8000 --users 20 --duration 60

Each virtual user loops: GET /queue, then one of /dma/{id} (50 %), /context (15 %),
/cases (20 %) or /system (15 %), then waits 1-2 s (think time; --no-think for a stress run).
Prints a summary and writes it to ops/results/loadtest-<timestamp>.json. The numbers are
measured, never estimated: report them as they come out.
"""
import argparse
import asyncio
import json
import random
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

RESULTS = Path(__file__).resolve().parent / "results"


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = max(0, min(len(values) - 1, int(round(p / 100 * (len(values) - 1)))))
    return values[k]


async def user(client, base, dmas, stop_at, think, samples, errors, sources):
    while time.monotonic() < stop_at:
        calls = [("queue", "/queue")]
        roll = random.random()
        if roll < 0.5:
            calls.append(("dma", "/dma/%s?days=60" % random.choice(dmas)))
        elif roll < 0.65:
            calls.append(("context", "/context"))
        elif roll < 0.85:
            calls.append(("cases", "/cases"))
        else:
            calls.append(("system", "/system"))
        for name, path in calls:
            t0 = time.perf_counter()
            try:
                r = await client.get(base + path)
                ms = (time.perf_counter() - t0) * 1000
                samples.setdefault(name, []).append(ms)
                if r.status_code >= 400:
                    errors[name] = errors.get(name, 0) + 1
                elif name == "queue":
                    src = r.json().get("source", "unknown")
                    sources[src] = sources.get(src, 0) + 1
            except httpx.HTTPError:
                samples.setdefault(name, []).append((time.perf_counter() - t0) * 1000)
                errors[name] = errors.get(name, 0) + 1
        if think:
            await asyncio.sleep(1 + random.random())


async def main(args):
    base = args.base.rstrip("/") + "/api/v1"
    limits = httpx.Limits(max_connections=args.users * 2)
    async with httpx.AsyncClient(timeout=30, limits=limits) as client:
        r = await client.get(base + "/queue")
        r.raise_for_status()
        dmas = [i["dma_id"] for i in r.json().get("items", [])] or ["DMA-01"]
        samples, errors, sources = {}, {}, {}
        started = time.monotonic()
        stop_at = started + args.duration
        await asyncio.gather(*[user(client, base, dmas, stop_at, not args.no_think, samples, errors, sources)
                               for _ in range(args.users)])
        elapsed = time.monotonic() - started

    all_ms = [v for vs in samples.values() for v in vs]
    total = len(all_ms)
    failed = sum(errors.values())
    summary = {
        "tool": "ops/loadtest.py",
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base": args.base,
        "users": args.users,
        "duration_s": round(elapsed, 1),
        "think_time": not args.no_think,
        "requests": total,
        "rps": round(total / elapsed, 1),
        "error_rate_pct": round(100 * failed / total, 2) if total else None,
        "latency_ms": {
            "p50": round(statistics.median(all_ms), 1) if all_ms else None,
            "p95": round(pct(all_ms, 95), 1) if all_ms else None,
            "p99": round(pct(all_ms, 99), 1) if all_ms else None,
            "max": round(max(all_ms), 1) if all_ms else None,
        },
        "per_endpoint": {
            name: {"n": len(v), "p50": round(statistics.median(v), 1), "p95": round(pct(v, 95), 1),
                   "errors": errors.get(name, 0)}
            for name, v in sorted(samples.items())
        },
        "queue_sources": sources,
    }
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / ("loadtest-%s.json" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("load test: %d users for %.0f s against %s" % (args.users, elapsed, args.base))
    print("requests:   %d (%.1f/s), errors %.2f %%" % (total, summary["rps"], summary["error_rate_pct"] or 0))
    lat = summary["latency_ms"]
    print("latency ms: p50 %s  p95 %s  p99 %s  max %s" % (lat["p50"], lat["p95"], lat["p99"], lat["max"]))
    for name, s in summary["per_endpoint"].items():
        print("  %-8s n=%-5d p50 %7.1f  p95 %7.1f  errors %d" % (name, s["n"], s["p50"], s["p95"], s["errors"]))
    print("queue source:", sources)
    print("saved", out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--users", type=int, default=20)
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--no-think", action="store_true", help="no pause between iterations (stress)")
    asyncio.run(main(ap.parse_args()))
