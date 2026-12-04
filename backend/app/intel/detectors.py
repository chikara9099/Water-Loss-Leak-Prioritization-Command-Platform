# Leak detectors for R1, taken from the teammate's experiment
# (experiments/temporal_anomaly, docs/EXPERIMENT_TEMPORAL.md section 7).
# Alarm when the Z-score detector OR the CUSUM detector fires.
#   Z-score: 21-day baseline, mean of night-flow z and loss z >= 1.65, effect >= 0.65%, 2 days in a row
#   CUSUM:   56-day baseline, running sum of min(night-flow z, loss z) - 0.61 >= 2.27
# Baseline = median and IQR/1.349 of the previous days, skipping flagged rows.

DETECTOR_VERSION = "zscore-or-cusum-1.0"

EXCLUDE_FLAGS = ["billing_batch", "stale", "estimated", "interpolated"]
MIN_PERIODS = 7

Z_WINDOW = 21
Z_K = 1.65
Z_MIN_EFFECT = 0.0065
Z_PERSIST = 2

CUSUM_WINDOW = 56
CUSUM_K = 0.61
CUSUM_H = 2.27
CUSUM_ZCLIP = 6.86
# our addition: the CUSUM sum fades slowly after a repair, so the alarm also needs
# today's own effect to be above the minimum (otherwise a fixed leak stays alarmed for days)
CUSUM_MIN_EFFECT = 0.0065


def quantile(values, q):
    # linear interpolation, same as pandas
    v = sorted(values)
    pos = (len(v) - 1) * q
    low = int(pos)
    high = min(low + 1, len(v) - 1)
    return v[low] + (v[high] - v[low]) * (pos - low)


def loss_of(row):
    if row["inflow_kl"] is None or row["metered_consumption_kl"] is None:
        return None
    return row["inflow_kl"] - row["metered_consumption_kl"]


def usable(row):
    for f in row["flags"]:
        if f in EXCLUDE_FLAGS:
            return False
    return True


def features(rows, i, window):
    # z-values and effect sizes of day i against the previous `window` days
    past = [r for r in rows[max(0, i - window):i] if usable(r)]
    if len(past) < MIN_PERIODS:
        return None
    today = rows[i]

    nf_values = [r["night_flow_kl_h"] for r in past]
    nf_med = quantile(nf_values, 0.5)
    nf_scale = max((quantile(nf_values, 0.75) - quantile(nf_values, 0.25)) / 1.349, 0.01 * nf_med, 1e-6)
    z_nf = (today["night_flow_kl_h"] - nf_med) / nf_scale
    nf_pct = today["night_flow_kl_h"] / nf_med - 1 if nf_med else 0.0

    loss_values = [loss_of(r) for r in past if loss_of(r) is not None]
    inflow_values = [r["inflow_kl"] for r in past if r["inflow_kl"] is not None]
    loss_today = loss_of(today)
    if loss_today is None or len(loss_values) < MIN_PERIODS or not inflow_values:
        # no inflow: loss falls back to night flow, as in the experiment
        z_loss = z_nf
        loss_share = nf_pct
    else:
        inflow_med = quantile(inflow_values, 0.5)
        loss_med = quantile(loss_values, 0.5)
        loss_scale = max((quantile(loss_values, 0.75) - quantile(loss_values, 0.25)) / 1.349,
                         0.005 * inflow_med, 1e-6)
        z_loss = (loss_today - loss_med) / loss_scale
        loss_share = (loss_today - loss_med) / inflow_med
    return {"z_nf": z_nf, "z_loss": z_loss, "nf_pct": nf_pct, "loss_share": loss_share}


def run_detectors(rows):
    # rows: daily rows of one DMA, oldest first, the last one is the day being scored
    z_raw = []
    cusum = 0.0
    building = 0
    last = None
    for i in range(len(rows)):
        fz = features(rows, i, Z_WINDOW)
        if fz is None:
            z_raw.append(False)
        else:
            z_mean = (fz["z_nf"] + fz["z_loss"]) / 2
            effect = (fz["nf_pct"] + fz["loss_share"]) / 2
            z_raw.append(z_mean >= Z_K and effect >= Z_MIN_EFFECT)

        fc = features(rows, i, CUSUM_WINDOW)
        if fc is not None:
            z = max(-CUSUM_ZCLIP, min(CUSUM_ZCLIP, min(fc["z_nf"], fc["z_loss"])))
            cusum = max(0.0, cusum + z - CUSUM_K)
            building = building + 1 if cusum > 0 else 0
        if i == len(rows) - 1:
            last = {"z": fz, "c": fc}

    fz, fc = last["z"], last["c"]
    z_alarm = len(z_raw) >= Z_PERSIST and all(z_raw[-Z_PERSIST:])
    cusum_effect = min(fc["nf_pct"], fc["loss_share"]) if fc else 0.0
    cusum_alarm = fc is not None and cusum >= CUSUM_H and cusum_effect >= CUSUM_MIN_EFFECT
    effect = max(fz["nf_pct"], fz["loss_share"]) if fz else 0.0
    return {
        "version": DETECTOR_VERSION,
        "z_alarm": z_alarm,
        "z_mean": round((fz["z_nf"] + fz["z_loss"]) / 2, 2) if fz else None,
        "cusum_alarm": cusum_alarm,
        "cusum": round(cusum, 2),
        "cusum_days": building,
        "effect": round(effect, 4),
        "alarm": z_alarm or cusum_alarm,
    }
