import csv, sys, math, random, json
from datetime import datetime, timedelta, timezone

pack = sys.argv[1]


def read(p):
    return list(csv.DictReader(open(pack + "/" + p, encoding="utf-8")))


def T(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def med(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def clip(x, a=0.0, b=1.0):
    return max(a, min(b, x))


master = {r["dma_id"]: r for r in read("samples/dma_master.csv")}
sites = read("samples/critical_sites.csv")
maxpop = max(int(r["population_est"]) for r in master.values())


def load_metrics(rows, store):
    for r in rows:
        store.setdefault(r["dma_id"], {})[r["ts"][:10]] = {
            "cons": float(r["metered_consumption_kl"]), "inflow": float(r["inflow_kl"]),
            "nf": float(r["night_flow_kl_h"]), "flags": r["data_quality_flags"].split("|"), "gen": False}


def generate(store, days=35, seed=42):
    rnd = random.Random(seed)
    for dma, series in store.items():
        first = min(series)
        a = series[first]
        loss0 = a["inflow"] - a["cons"]
        d0 = datetime.strptime(first, "%Y-%m-%d")
        for k in range(1, days + 1):
            d = d0 - timedelta(days=k)
            wk = 0.96 if d.weekday() in (4, 5) else 1.0
            cons = a["cons"] * wk * (1 + rnd.gauss(0, 0.015))
            loss = loss0 * (1 + rnd.gauss(0, 0.05))
            series[d.strftime("%Y-%m-%d")] = {"cons": cons, "inflow": cons + loss, "nf": a["nf"] * (1 + rnd.gauss(0, 0.015)), "flags": ["ok"], "gen": True}


def temporal(series, day):
    hist = [v for d, v in series.items() if d < day][-0:]
    hist = [series[d] for d in sorted(series) if d < day][-28:]
    cur = series[day]
    out = {}
    for k, f in [("nf", lambda v: v["nf"]), ("cons", lambda v: v["cons"]), ("inflow", lambda v: v["inflow"]), ("loss", lambda v: v["inflow"] - v["cons"])]:
        xs = [f(v) for v in hist]
        m = med(xs)
        mad = med([abs(x - m) for x in xs])
        floor = 0.01 * abs(m) if k != "loss" else 0.04 * abs(m)
        sig = max(1.4826 * mad, floor, 1e-6)
        out[k] = {"base": m, "val": f(cur), "z": (f(cur) - m) / sig}
    z = {k: out[k]["z"] for k in out}
    excess = out["loss"]["val"] - out["loss"]["base"]
    demand_part = out["cons"]["val"] - out["cons"]["base"]
    if "billing_batch" in cur["flags"] or (z["cons"] > 4 and abs(z["inflow"]) < 3 and out["loss"]["val"] < 0):
        pattern, score = "billing_artifact", 0.0
    else:
        score = clip(min(z["nf"], z["loss"]) / 6)
        leak = z["nf"] > 3 and z["loss"] > 3
        surge = z["cons"] > 3 and demand_part / out["cons"]["base"] > 0.05
        pattern = "leak+demand" if leak and surge else "leak" if leak else "demand_surge" if surge else "none"
    return {"score": score, "pattern": pattern, "excess": excess, "demand_part": demand_part,
            "nf_pct": 100 * (out["nf"]["val"] / out["nf"]["base"] - 1), "z": {k: round(v, 1) for k, v in z.items()},
            "base_inflow": out["inflow"]["base"], "n_hist": len(hist)}


SEV = {"low": 0.3, "medium": 0.6, "high": 1.0}
WOT = {"suspected_leak": 1.0, "pressure_survey": 0.6, "meter_audit": 0.3, "illegal_connection_review": 0.3}
CH = {"social": 0.5, "app": 1.0, "call_center": 1.0, "ward_booth": 1.0}
SITEW = {"hospital": 1.0, "clinic": 0.8, "school": 0.6, "other": 0.3}


def run(name, now, metrics, reports, wos, pressure, feed, dq, wphys=0.85, whyd=0.5, wrep=0.4, show=True):
    rows = []
    for dma in master:
        series = metrics[dma]
        day = max(d for d in series if d <= now.strftime("%Y-%m-%d"))
        t = temporal(series, day)
        p = 0
        for e in pressure:
            if e["dma_id"] != dma:
                continue
            if not e["ts_end"]:
                p = max(p, SEV[e["severity"]])
            else:
                age = (now - T(e["ts_end"])).total_seconds() / 3600
                p = max(p, SEV[e["severity"]] * 0.5 ** (age / 24))
        w = 0
        urg = 0
        for o in wos:
            if o["dma_id"] != dma or o["status"] == "closed":
                continue
            age_d = (now - T(o["opened_at"])).total_seconds() / 86400
            w = max(w, WOT[o["type"]] * clip(age_d / 14))
            urg = max(urg, clip(1 - float(o["sla_hours_remaining"]) / 120))
        hyd = 0.6 * p + 0.4 * w
        groups = {}
        for r in reports:
            if r["dma"] != dma or T(r["ts"]) > now:
                continue
            groups.setdefault(r["group"], []).append(r)
        eff = 0
        for g in groups.values():
            age = min((now - T(x["ts"])).total_seconds() / 3600 for x in g)
            eff += max(CH[x["channel"]] for x in g) * g[0]["clarity"] * (1 + 0.25 * math.log(len(g))) * 0.5 ** (age / 12)
        rep = 1 - math.exp(-eff / 2.5)
        st = feed.get(dma, "live")
        flags = dq.get(dma, [])
        avail = {"phys": True, "hyd": st != "offline", "rep": True}
        c_phys = min(1, t["n_hist"] / 28) * (0.6 if "stale" in flags else 1) * (0.8 if "estimated" in flags else 1)
        c_hyd = {"live": 1.0, "stale": 0.4, "offline": 0.0}[st]
        allr = [x for g in groups.values() for x in g]
        soc = sum(1 for x in allr if x["channel"] == "social") / len(allr) if allr else 0
        c_rep = 1 - 0.5 * soc
        prod = 1.0
        for s, wt, ok in [(t["score"], wphys, avail["phys"]), (hyd, whyd, avail["hyd"]), (rep, wrep, avail["rep"])]:
            if ok:
                prod *= 1 - wt * s
        L = 1 - prod
        conflicts = []
        if rep > 0.5 and t["score"] < 0.2 and p < 0.3:
            conflicts.append("F1 reports-vs-scada")
        if t["pattern"] == "billing_artifact":
            conflicts.append("F2 billing artifact")
        eps = 0.05
        ws = [(wphys * t["score"] + eps, c_phys, avail["phys"]), (whyd * hyd + eps, c_hyd, avail["hyd"]), (wrep * rep + eps, c_rep, avail["rep"])]
        conf = sum(a * b for a, b, ok in ws if ok) / sum(a for a, b, ok in ws if ok)
        if not all(avail.values()):
            conf *= 0.7
        if conflicts:
            conf = min(conf * 0.75 ** len(conflicts), 0.55)
        if st != "live" or "stale" in flags:
            conf = min(conf, 0.6)
        sw = sorted([SITEW[s["site_type"]] for s in sites if s["dma_id"] == dma], reverse=True)
        site = clip(sw[0] + 0.1 * (len(sw) - 1)) if sw else 0
        vol = clip(max(t["excess"], 0) / t["base_inflow"] / 0.20)
        pop = int(master[dma]["population_est"]) / maxpop
        C = 0.4 * site + 0.4 * vol + 0.2 * pop
        pri = L * (0.4 + 0.6 * C) + 0.1 * urg * (1 if L > 0.05 else 0.3)
        rs = pri * (0.6 + 0.4 * conf)
        add = 0.35 * t["score"] + 0.20 * hyd + 0.15 * rep + 0.20 * (0.6 * site + 0.4 * pop) + 0.10 * urg
        rows.append((rs, dma, pri, conf, L, C, t, hyd, rep, urg, conflicts, st, add * (0.6 + 0.4 * conf)))
    rows.sort(reverse=True)
    if show:
        print("\n=== %s  now=%s ===" % (name, now.strftime("%m-%d %H:%M")))
        for i, (rs, dma, pri, conf, L, C, t, hyd, rep, urg, conflicts, st, add) in enumerate(rows, 1):
            band = "high" if conf >= 0.7 else "med" if conf >= 0.45 else "low"
            print("%d %s rank=%.2f pri=%.2f conf=%.2f(%s) L=%.2f C=%.2f | phys=%.2f %s nf%+.0f%% excess=%+.0f dem=%+.0f | hyd=%.2f rep=%.2f urg=%.1f | %s %s | oldformula=%.2f" % (
                i, dma[4:], rs, pri, conf, band, L, C, t["score"], t["pattern"], t["nf_pct"], t["excess"], t["demand_part"], hyd, rep, urg, st, ",".join(conflicts), add))
    return [r[1] for r in rows]


def base_state():
    metrics = {}
    load_metrics(read("samples/dma_metrics.csv"), metrics)
    generate(metrics)
    reports = []
    for r in read("samples/citizen_reports.csv"):
        reports.append({"dma": r["dma_id_hint"], "ts": r["ts"], "channel": r["channel"], "group": r["duplicate_of"] or r["report_id"], "clarity": 1.0})
    wos = read("samples/work_orders.csv")
    pressure = read("samples/pressure_events.csv")
    return metrics, reports, wos, pressure


def add_b(metrics, reports):
    grp = {"RPT-B-0006": 0.5, "RPT-B-0009": 0.5}
    for r in read("scenarios/scenario_b_report_flood/citizen_reports_burst.csv"):
        reports.append({"dma": "DMA-DHN-003", "ts": r["ts"], "channel": r["channel"], "group": r["duplicate_of"] or r["report_id"], "clarity": grp.get(r["report_id"], 1.0)})


now = T("2025-12-01T18:00:00Z")
m, rp, wo, pe = base_state()
run("BASELINE", now, m, rp, wo, pe, {}, {})

m, rp, wo, pe = base_state()
load_metrics(read("scenarios/scenario_a_billing_spike/dma_metrics_overlay.csv"), m)
run("A billing spike", T("2025-12-02T06:00:00Z"), m, rp, wo, pe, {}, {})

m, rp, wo, pe = base_state()
add_b(m, rp)
run("B report flood", now, m, rp, wo, pe, {}, {})

feedC = {"DMA-GUL-014": "stale", "DMA-MDP-007": "offline", "DMA-DHN-003": "live"}
dqC = {"DMA-GUL-014": ["stale", "estimated"], "DMA-MDP-007": ["stale"]}
m, rp, wo, pe = base_state()
run("C stale pressure", now, m, rp, wo, pe, feedC, dqC)

m, rp, wo, pe = base_state()
add_b(m, rp)
run("B + C together", now, m, rp, wo, pe, feedC, dqC)

m, rp, wo, pe = base_state()
load_metrics(read("scenarios/scenario_d_combined_stress/dma_metrics_overlay.csv"), m)
run("D day 12-02", T("2025-12-02T06:00:00Z"), m, rp, wo, pe, {}, {})
run("D day 12-03", T("2025-12-03T06:00:00Z"), m, rp, wo, pe, {}, {})

m, rp, wo, pe = base_state()
load_metrics(read("scenarios/scenario_e_case_closure/dma_metrics_normalize.csv"), m)
upd = json.load(open(pack + "/scenarios/scenario_e_case_closure/work_order_update.json"))
for o in wo:
    if o["wo_id"] == upd["wo_id"]:
        o["status"] = upd["status"]
run("E closure", T("2025-12-02T06:00:00Z"), m, rp, wo, pe, {}, {})

print("\n=== role ablation on baseline (top 4 order) ===")
m, rp, wo, pe = base_state()
for label, kw in [("all roles", {}), ("no temporal", {"wphys": 0}), ("no hydraulic", {"whyd": 0}), ("no reports", {"wrep": 0})]:
    print(label, "->", [d[4:] for d in run(label, now, m, rp, wo, pe, {}, {}, show=False, **kw)[:4]])
m, rp, wo, pe = base_state()
add_b(m, rp)
for label, kw in [("B all roles", {}), ("B no reports", {"wrep": 0})]:
    print(label, "->", [d[4:] for d in run(label, now, m, rp, wo, pe, {}, {}, show=False, **kw)[:4]])

print("\n=== holdout (night flow only, same rule for both rows) ===")
m, rp, wo, pe = base_state()
for r in read("samples/holdout_injection.csv"):
    s = m[r["dma_id"]]
    hist = [s[d]["nf"] for d in sorted(s) if d < "2025-12-02"][-28:]
    b = med(hist)
    sig = max(1.4826 * med([abs(x - b) for x in hist]), 0.01 * b)
    z = (float(r["night_flow_kl_h"]) - b) / sig
    print(r["dma_id"], "nf", r["night_flow_kl_h"], "base %.1f z=%.1f" % (b, z), "-> flagged" if z > 3 else "-> not flagged", "| truth:", r["ground_truth_tag"])
