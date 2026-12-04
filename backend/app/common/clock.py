# Simulation clock. The data lives on 2025-12-01, so we never use the wall clock.
import os
from datetime import datetime, timezone

DEFAULT_SIM_NOW = "2025-12-01T18:00:00Z"

sim_now = os.getenv("SIM_NOW", DEFAULT_SIM_NOW)


def parse_ts(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def get_now():
    return parse_ts(sim_now)


def move_forward(ts_text):
    # replays move the clock forward, never back
    global sim_now
    if parse_ts(ts_text) > parse_ts(sim_now):
        sim_now = ts_text
    return sim_now
