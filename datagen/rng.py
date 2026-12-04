"""Deterministic, named random streams.

Each component draws from its own stream derived from (seed, name), so adding
draws in one component never shifts another component's output.
"""
from __future__ import annotations

import zlib

import numpy as np


def stream(seed: int, name: str) -> np.random.Generator:
    return np.random.default_rng([int(seed), zlib.crc32(name.encode("utf-8"))])
