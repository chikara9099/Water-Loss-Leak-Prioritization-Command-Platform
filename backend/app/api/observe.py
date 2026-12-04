# Metrics of the backend API, shown at /metrics (Prometheus text format).
from app.common import metrics

INGEST_ROWS = metrics.Counter("ingest_rows_total", "Ingested rows by entity and result", ("entity", "status"))
CASE_TRANSITIONS = metrics.Counter("case_transitions_total", "Case actions by action and new status", ("action", "to"))
QUEUE_BUILDS = metrics.Counter("queue_builds_total", "Queue builds by source (intel or fallback)", ("source",))
QUEUE_CACHE = metrics.Counter("queue_cache_total", "Queue requests served from cache or rebuilt", ("result",))
INTEL_CALL = metrics.Histogram("intel_call_duration_seconds", "Time of the backend call to intel /score", ("result",))
FALLBACK_ACTIVE = metrics.Gauge("queue_fallback_active", "1 when the last queue came from the fallback ranker")
QUEUE_REVIEW = metrics.Gauge("queue_review_required", "Queue items that need human review")
QUEUE_ITEMS = metrics.Gauge("queue_items", "Items in the last queue")
FEED_STALENESS = metrics.Gauge("feed_staleness_seconds", "Sim time since a sensor was last live (0 = live)",
                               ("dma_id", "sensor_id", "status"))
ROLE_UP = metrics.Gauge("role_up", "Intel role status seen by the API (1 up, 0 disabled)", ("role",))
SCENARIOS = metrics.Counter("scenario_replays_total", "Scenario replays", ("scenario",))
QUEUE_RESPONSES = metrics.Counter("api_queue_responses_total", "GET /queue responses by source", ("source",))
INTEL_FALLBACKS = metrics.Gauge("api_intel_fallbacks_total", "Times the fallback ranker answered since start")
INTEL_LAST_MS = metrics.Gauge("api_intel_last_call_ms", "Time of the last good intel call (ms)")
INGEST_ACCEPTED = metrics.Counter("ingest_rows_accepted_total", "Accepted rows by entity", ("entity",))
INGEST_REJECTED = metrics.Counter("ingest_rows_rejected_total", "Rejected rows by entity", ("entity",))
INGEST_DUPLICATES = metrics.Counter("ingest_rows_duplicates_total", "Duplicate rows by entity", ("entity",))

API_METRICS = [metrics.HTTP_DURATION, metrics.HTTP_REQUESTS, INGEST_ROWS, CASE_TRANSITIONS, QUEUE_BUILDS,
               QUEUE_CACHE, INTEL_CALL, FALLBACK_ACTIVE, QUEUE_REVIEW, QUEUE_ITEMS, FEED_STALENESS, ROLE_UP,
               SCENARIOS, metrics.API_DURATION, metrics.API_REQUESTS, QUEUE_RESPONSES, INTEL_FALLBACKS,
               INTEL_LAST_MS, INGEST_ACCEPTED, INGEST_REJECTED, INGEST_DUPLICATES]


def render():
    return metrics.render(API_METRICS)
