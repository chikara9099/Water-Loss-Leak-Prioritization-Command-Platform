# R1: Temporal / NRW anomaly role.
# Looks at one DMA's daily metrics against its own 28-day baseline and says
# whether the latest day looks like a leak, a billing artifact, a demand surge,
# or nothing unusual.
from datetime import date
from statistics import median

from app.common.schema import DAILY, FLAGS_ONLY
from app.intel.detectors import run_detectors

ROLE_VERSION = "temporal-1.2"

BASELINE_DAYS = 28
Z_LIMIT = 3.0

# weekday profile: learnt from the last 8 weeks, used only when some weekday
# is at least 3% away from the normal level (the Data_Pack rows have no weekday pattern)
PROFILE_DAYS = 56
MIN_WEEKDAY_SAMPLES = 3
MIN_WEEKDAY_EFFECT = 0.03

# demand rule: consumption up by a clear amount, and inflow went up with it
# (more water really went out, so it is not a billing artifact)
DEMAND_Z = 1.5
DEMAND_INFLOW_SHARE = 0.6
# a demand surge is a fresh jump: consumption up at least 3% on the last clean day.
# A level that has stayed the same for days is not a surge (it can be a seam
# between generated history and real rows, or a new normal).
MIN_DEMAND_JUMP_PCT = 3.0

# minimum change before we call it real (the pack noise is very small)
MIN_NIGHT_FLOW_PCT = 5.0     # night flow up at least 5%
MIN_LOSS_SHARE = 0.02        # extra loss at least 2% of normal inflow
MIN_CONSUMPTION_PCT = 5.0    # consumption up at least 5%

# how much change gives a full score
FULL_NIGHT_FLOW_PCT = 20.0
FULL_LOSS_SHARE = 0.10

NIGHT_FLOW_ONLY_CAP = 0.6

# a leak found only by the Z-score/CUSUM vote (small or slow) still gets a score;
# both detectors together count a bit more
VOTE_FLOOR_ONE = 0.35
VOTE_FLOOR_BOTH = 0.45
SMALL_EFFECT = 0.03          # under 3% of the baseline: found only about half the time with noise


def clip(x, low=0.0, high=1.0):
    return max(low, min(high, x))


def day_of(ts):
    return ts[:10]


def loss_of(row):
    if row["inflow_kl"] is None or row["metered_consumption_kl"] is None:
        return None
    return row["inflow_kl"] - row["metered_consumption_kl"]


def stats(values, floor):
    # robust centre and spread; floor stops tiny noise from making huge z-scores
    m = median(values)
    mad = median([abs(v - m) for v in values])
    sigma = max(1.4826 * mad, floor, 1e-6)
    return m, sigma


def weekday_of(day):
    y, m, d = day.split("-")
    return date(int(y), int(m), int(d)).weekday()


def weekday_factors(days, series, key):
    # median of each weekday / median of all days; None when there is no clear weekday effect
    values = [(weekday_of(d), series[d][key]) for d in days if series[d][key] is not None]
    if not values:
        return None
    overall = median(v for w, v in values)
    if overall <= 0:
        return None
    factors = {}
    for w in range(7):
        same = [v for wd, v in values if wd == w]
        if len(same) < MIN_WEEKDAY_SAMPLES:
            return None
        factors[w] = median(same) / overall
    if max(abs(f - 1) for f in factors.values()) < MIN_WEEKDAY_EFFECT:
        return None
    return factors


def baseline_of(history_days, series, key, factors, today, floor_share):
    # centre and spread of the history, adjusted to today's weekday when there is a profile
    if factors is None:
        values = [series[d][key] for d in history_days if series[d][key] is not None]
        if not values:
            return None, None
        return stats(values, floor_share * median(values))
    values = [series[d][key] / factors[weekday_of(d)] for d in history_days if series[d][key] is not None]
    if not values:
        return None, None
    m, sigma = stats(values, floor_share * median(values))
    return m * factors[weekday_of(today)], sigma * factors[weekday_of(today)]


def daily_series(rows, dma_id):
    series = {}
    for r in rows:
        if r["dma_id"] == dma_id and r["obs_type"] == DAILY:
            series[day_of(r["ts"])] = r
    return series


def latest_flag_overlay(rows, dma_id, now_ts):
    # scenario C style rows: flags that apply from their ts onward
    latest = None
    for r in rows:
        if r["dma_id"] == dma_id and r["obs_type"] == FLAGS_ONLY and r["ts"] <= now_ts:
            if latest is None or r["ts"] > latest["ts"]:
                latest = r
    return latest


def score_dma(rows, dma_id, now_ts):
    series = daily_series(rows, dma_id)
    days = sorted(d for d in series if d <= day_of(now_ts))
    if not days:
        return empty_result(dma_id, "no daily data")

    day = days[-1]
    cur = series[day]

    # baseline: previous 28 days, skipping billing artifacts so they do not bend it
    clean_days = [d for d in days[:-1] if "billing_batch" not in series[d]["flags"]]
    history_days = clean_days[-BASELINE_DAYS:]
    history = [series[d] for d in history_days]
    if len(history) < 7:
        return empty_result(dma_id, "baseline shorter than 7 days")

    nf_values = [h["night_flow_kl_h"] for h in history]
    loss_values = [loss_of(h) for h in history if loss_of(h) is not None]

    # consumption and inflow follow the week (offices, markets); night flow does not
    profile_days = clean_days[-PROFILE_DAYS:]
    cons_factors = weekday_factors(profile_days, series, "metered_consumption_kl")
    inflow_factors = cons_factors and weekday_factors(profile_days, series, "inflow_kl")

    nf_base, nf_sigma = stats(nf_values, 0.01 * median(nf_values))
    cons_base, cons_sigma = baseline_of(history_days, series, "metered_consumption_kl", cons_factors, day, 0.01)
    inflow_base, inflow_sigma = baseline_of(history_days, series, "inflow_kl", inflow_factors, day, 0.01)
    if loss_values and inflow_base:
        loss_base, loss_sigma = stats(loss_values, 0.005 * inflow_base)
    else:
        loss_base, loss_sigma = None, None

    nf = cur["night_flow_kl_h"]
    cons = cur["metered_consumption_kl"]
    loss = loss_of(cur)
    night_flow_only = loss is None or loss_base is None

    nf_pct = 100.0 * (nf / nf_base - 1)
    nf_z = (nf - nf_base) / nf_sigma
    nf_up = nf_z >= Z_LIMIT and nf_pct >= MIN_NIGHT_FLOW_PCT

    cons_pct = 100.0 * (cons / cons_base - 1) if cons is not None else 0.0
    cons_z = (cons - cons_base) / cons_sigma if cons is not None else 0.0
    cons_up = cons_z >= Z_LIMIT and cons_pct >= MIN_CONSUMPTION_PCT
    # a smaller rise still counts as demand when inflow rose with it
    inflow = cur["inflow_kl"]
    if not cons_up and cons is not None and inflow is not None and inflow_base:
        followed = (inflow - inflow_base) >= DEMAND_INFLOW_SHARE * (cons - cons_base)
        cons_up = cons_z >= DEMAND_Z and cons_pct >= MIN_CONSUMPTION_PCT and followed

    prev_cons = series[clean_days[-1]]["metered_consumption_kl"]
    jump_pct = 100.0 * (cons / prev_cons - 1) if cons is not None and prev_cons else 0.0
    demand_up = cons_up and jump_pct >= MIN_DEMAND_JUMP_PCT
    steady_level = cons_up and not demand_up

    if night_flow_only:
        excess_loss = None
        loss_z = None
        loss_up = False
        demand_part = None
    else:
        excess_loss = loss - loss_base
        loss_z = excess_loss / loss_sigma
        loss_up = loss_z >= Z_LIMIT and excess_loss >= MIN_LOSS_SHARE * inflow_base
        demand_part = cons - cons_base

    # change against yesterday, so a new jump shows up even inside a long leak
    yesterday = series[days[-2]]
    day_change = None
    if not night_flow_only and loss_of(yesterday) is not None:
        day_change = {
            "demand_part": round(cons - yesterday["metered_consumption_kl"], 1),
            "loss_part": round(loss - loss_of(yesterday), 1),
            "night_flow": round(nf - yesterday["night_flow_kl_h"], 2),
        }

    # pick the pattern
    flags = list(cur["flags"])
    billing = "billing_batch" in flags
    if not night_flow_only and cons_up and loss < 0 and abs(cur["inflow_kl"] - inflow_base) < 0.03 * inflow_base:
        billing = True

    detect = run_detectors([series[d] for d in days])
    vote_floor = VOTE_FLOOR_BOTH if detect["z_alarm"] and detect["cusum_alarm"] else VOTE_FLOOR_ONE

    nf_strength = clip((nf_pct - MIN_NIGHT_FLOW_PCT) / (FULL_NIGHT_FLOW_PCT - MIN_NIGHT_FLOW_PCT))
    loss_strength = 0.0
    if not night_flow_only:
        share = excess_loss / inflow_base
        loss_strength = clip((share - MIN_LOSS_SHARE) / (FULL_LOSS_SHARE - MIN_LOSS_SHARE))

    if billing:
        pattern = "billing_artifact"
        score = 0.0
    elif night_flow_only:
        if nf_up or detect["alarm"]:
            pattern = "night_flow_uplift"
            score = nf_strength
            if detect["alarm"]:
                score = max(score, vote_floor)
            score = min(score, NIGHT_FLOW_ONLY_CAP)
        else:
            pattern = "none"
            score = 0.0
    else:
        leak = (nf_up and loss_up) or detect["alarm"]
        if leak and demand_up:
            pattern = "leak+demand"
        elif leak:
            pattern = "leak"
        elif demand_up:
            pattern = "demand_surge"
        elif nf_up:
            pattern = "night_flow_uplift"
        elif loss_up:
            pattern = "loss_widening"
        else:
            pattern = "none"

        if leak:
            score = 0.6 * nf_strength + 0.4 * loss_strength
            if detect["alarm"]:
                score = max(score, vote_floor)
        elif nf_up or loss_up:
            score = 0.5 * max(nf_strength, loss_strength)
        else:
            score = 0.0

    # flags from a later flags-only overlay (scenario C)
    overlay = latest_flag_overlay(rows, dma_id, now_ts)
    if overlay:
        for f in overlay["flags"]:
            if f not in flags:
                flags.append(f)

    generated = sum(1 for h in history if h["is_generated"])

    nrw_band = None
    if not night_flow_only and excess_loss > 0:
        low = max(0.0, excess_loss - 2 * loss_sigma)
        high = excess_loss + 2 * loss_sigma
        nrw_band = [round(low), round(high)]

    evidence = make_evidence(cur, nf_base, nf_pct, loss_base, excess_loss, cons_base, cons_pct,
                             pattern, len(history), generated, night_flow_only)
    if detect["z_alarm"]:
        evidence.append("z-score detector: mean z %.1f of night_flow_kl_h and apparent loss, %d days in a row (21-day baseline)"
                        % (detect["z_mean"], 2))
    if detect["cusum_alarm"]:
        evidence.append("CUSUM detector: running sum %.1f (limit 2.3), building for %d days (56-day baseline)"
                        % (detect["cusum"], detect["cusum_days"]))
    small_effect = pattern in ("leak", "leak+demand", "night_flow_uplift") and detect["effect"] < SMALL_EFFECT
    if small_effect:
        evidence.append("small effect (%.1f%% of baseline): lower certainty" % (100 * detect["effect"]))
    if steady_level:
        evidence.append("metered_consumption_kl above baseline but level with %s (%+.1f%%): steady level, not a new demand surge"
                        % (clean_days[-1], jump_pct))
    if cons_factors:
        evidence.append("consumption baseline adjusted for weekday (%s x%.2f)"
                        % (date.fromisoformat(day).strftime("%a"), cons_factors[weekday_of(day)]))

    return {
        "role": "temporal",
        "version": ROLE_VERSION,
        "dma_id": dma_id,
        "day": day,
        "obs_ts": cur["ts"],
        "score": round(score, 3),
        "pattern": pattern,
        "night_flow_only": night_flow_only,
        "flags": flags,
        "overlay_ts": overlay["ts"] if overlay else None,
        "values": {
            "night_flow_kl_h": nf,
            "metered_consumption_kl": cons,
            "inflow_kl": cur["inflow_kl"],
            "apparent_loss_kl": round(loss, 1) if loss is not None else None,
        },
        "baseline": {
            "night_flow_kl_h": round(nf_base, 2),
            "metered_consumption_kl": round(cons_base, 1),
            "inflow_kl": round(inflow_base, 1) if inflow_base else None,
            "apparent_loss_kl": round(loss_base, 1) if loss_base is not None else None,
        },
        "z": {
            "night_flow": round(nf_z, 1),
            "consumption": round(cons_z, 1),
            "loss": round(loss_z, 1) if loss_z is not None else None,
        },
        "night_flow_pct": round(nf_pct, 1),
        "consumption_pct": round(cons_pct, 1),
        "consumption_jump_pct": round(jump_pct, 1),
        "excess_loss_kl_day": round(excess_loss, 1) if excess_loss is not None else None,
        "demand_part_kl_day": round(demand_part, 1) if demand_part is not None else None,
        "day_change": day_change,
        "nrw_band_kl_day": nrw_band,
        "history_days": len(history),
        "weekday_adjusted": cons_factors is not None,
        "detectors": detect,
        "small_effect": small_effect,
        "generated_share": round(generated / len(history), 2),
        "evidence": evidence,
    }


def make_evidence(cur, nf_base, nf_pct, loss_base, excess_loss, cons_base, cons_pct,
                  pattern, n_hist, generated, night_flow_only):
    day = day_of(cur["ts"])
    lines = []
    lines.append("night_flow_kl_h %.1f on %s vs %d-day baseline %.1f (%+.0f%%)"
                 % (cur["night_flow_kl_h"], day, n_hist, nf_base, nf_pct))
    if not night_flow_only:
        loss = loss_of(cur)
        lines.append("apparent loss (inflow_kl - metered_consumption_kl) %.0f kL vs baseline %.0f (%+.0f kL/day)"
                     % (loss, loss_base, excess_loss))
        lines.append("metered_consumption_kl %.0f vs baseline %.0f (%+.0f%%)"
                     % (cur["metered_consumption_kl"], cons_base, cons_pct))
    else:
        lines.append("inflow_kl missing: night flow only, lower certainty")
    if pattern == "billing_artifact":
        lines.append("consumption rose but inflow did not: suspected billing data issue, not a leak")
    if pattern == "leak+demand":
        lines.append("loss and night flow up together with demand: two causes at once")
    if generated > 0:
        lines.append("baseline has %d generated days out of %d" % (generated, n_hist))
    return lines


def empty_result(dma_id, reason):
    return {
        "role": "temporal",
        "version": ROLE_VERSION,
        "dma_id": dma_id,
        "score": 0.0,
        "pattern": "unknown",
        "history_days": 0,
        "evidence": [reason],
        "error": reason,
    }


def score_all(rows, dma_ids, now_ts):
    return {dma_id: score_dma(rows, dma_id, now_ts) for dma_id in dma_ids}
