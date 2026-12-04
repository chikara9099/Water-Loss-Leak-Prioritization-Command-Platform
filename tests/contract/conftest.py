"""Selects the platform implementation under test.

    pytest tests/contract                                        # reference adapter
    PLATFORM_ADAPTER=backend.contract_adapter:Adapter pytest tests/contract   # real backend
"""
import importlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


@pytest.fixture
def adapter():
    spec = os.environ.get("PLATFORM_ADAPTER", "reference_adapter:ReferenceAdapter")
    mod, cls = spec.split(":")
    a = getattr(importlib.import_module(mod), cls)()
    a.reset()
    return a
