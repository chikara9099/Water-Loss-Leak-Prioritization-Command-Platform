import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from datagen.build import run_build  # noqa: E402
from datagen.paths import Layout  # noqa: E402


@pytest.fixture
def no_network(monkeypatch):
    """Any attempt to open a socket fails the test."""
    def guard(*a, **k):
        raise RuntimeError("network access attempted during an offline test")
    monkeypatch.setattr(socket, "socket", guard)
    monkeypatch.setattr(socket, "create_connection", guard)
    yield


@pytest.fixture(scope="session")
def offline_build(tmp_path_factory):
    out = tmp_path_factory.mktemp("build_a")
    layout = Layout(out)
    run_build(layout, seed=42, days=90, mode="offline")
    return layout
