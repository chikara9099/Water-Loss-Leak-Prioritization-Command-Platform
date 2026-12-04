# Shared row format. Ingestion writes rows like this, intel reads them.
# Change this file only after both sides agree.

# allowed values from the Data_Pack schemas
QUALITY_FLAGS = ["ok", "estimated", "stale", "interpolated", "billing_batch"]
REPORT_CHANNELS = ["app", "call_center", "social", "ward_booth"]
REPORT_LANGUAGES = ["bn", "en", "mixed"]
FEED_STATUSES = ["live", "stale", "offline"]
WO_STATUSES = ["open", "assigned", "in_progress", "closed", "escalated"]
WO_TYPES = ["suspected_leak", "meter_audit", "pressure_survey", "illegal_connection_review"]

# obs_type of a metric row
DAILY = "daily"                    # normal row at T00:00:00Z, one per day
INTRADAY_CHECK = "intraday_check"  # same-day check, like scenario B at 18:00Z
FLAGS_ONLY = "flags_only"          # scenario C overlay, flags but no values

# metric row (dma_metrics.csv and overlays)
METRIC_FIELDS = [
    "dma_id",
    "ts",                      # UTC string, e.g. 2025-12-01T00:00:00Z
    "obs_type",                # daily / intraday_check / flags_only
    "metered_consumption_kl",  # float, or None for flags_only
    "night_flow_kl_h",         # float, or None for flags_only
    "inflow_kl",               # float or None (can be missing)
    "flags",                   # list of QUALITY_FLAGS
    "is_generated",            # True for rows we made, False for Data_Pack rows
    "source",                  # "data_pack", "synthetic_v1", ...
]

# citizen report row
REPORT_FIELDS = [
    "report_id", "ts", "channel", "text", "language",
    "landmark", "dma_id_hint", "lat", "lon", "duplicate_of",
]

# pressure event row
PRESSURE_FIELDS = [
    "event_id", "dma_id", "ts_start", "ts_end", "severity",
    "pressure_kpa", "sensor_id", "feed_status",
]

# sensor feed status (scenario C)
FEED_FIELDS = ["sensor_id", "dma_id", "feed_status", "last_live_at"]

# work order row
WORK_ORDER_FIELDS = [
    "wo_id", "dma_id", "opened_at", "type", "status", "priority_hint",
    "sla_hours_remaining", "assignee_role", "closed_at", "resolution_code", "notes",
]

# ground_truth_tag is never part of these rows.
# Ingestion stores it in a separate validation table.
