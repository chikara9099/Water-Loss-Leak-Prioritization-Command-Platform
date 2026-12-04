"""Filesystem layout. All outputs go below an output root (default ./data)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import os

ROOT = Path(__file__).resolve().parents[1]
DATA_PACK_ROOT = ROOT / "Data_Pack"  # protected tree: nothing below it is ever written


def _find_data_pack() -> Path:
    """Same convention as backend/app/intel/loader.py: $DATA_PACK_DIR, else the repo copy
    Data_Pack/Data_Pack (unzipped Data_Pack.zip), else a flat Data_Pack/."""
    env = os.getenv("DATA_PACK_DIR")
    if env:
        return Path(env)
    nested = DATA_PACK_ROOT / "Data_Pack"
    return nested if (nested / "samples").exists() else DATA_PACK_ROOT


DATA_PACK = _find_data_pack()
SAMPLES = DATA_PACK / "samples"
SCHEMAS = DATA_PACK / "schemas"
DEFAULT_OUT = ROOT / "data"


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def generated(self) -> Path:
        return self.root / "generated"

    @property
    def labels(self) -> Path:
        return self.root / "labels"

    @property
    def external(self) -> Path:
        return self.root / "external"

    @property
    def raw(self) -> Path:
        return self.external / "raw"

    @property
    def derived(self) -> Path:
        return self.external / "derived"

    @property
    def manifest(self) -> Path:
        return self.external / "MANIFEST.json"

    def ensure(self) -> None:
        for p in (self.generated, self.labels, self.raw, self.derived):
            p.mkdir(parents=True, exist_ok=True)
        # Hard guard: never allow the output root to sit inside Data_Pack.
        assert_not_in_data_pack(self.root)


def assert_not_in_data_pack(path: Path) -> None:
    p = Path(path).resolve()
    for dp in {DATA_PACK.resolve(), DATA_PACK_ROOT.resolve()}:
        if p == dp or dp in p.parents:
            raise RuntimeError(f"Refusing to write inside Data_Pack: {p}")
