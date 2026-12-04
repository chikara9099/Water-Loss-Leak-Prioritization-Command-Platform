"""CLI: python -m datagen {fetch,build,validate}"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .paths import DEFAULT_OUT, Layout


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m datagen")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="output root (default ./data)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="download + cache public data, then derive calibration artifacts")
    f.add_argument("--days", type=int, default=90)
    f.add_argument("--force", action="store_true", help="re-download even if cached")
    f.add_argument("--skip", nargs="*", choices=["open_meteo", "osm_overpass", "battledim", "nyc311", "banglatlit", "yorkshire"])
    f.add_argument("--yorkshire-areas", nargs="*", default=[], metavar="AREA",
                   help="opt-in Yorkshire Water area files to download, e.g. E1 W1 (~160 MB each)")
    f.add_argument("--yorkshire-csv", help="manually downloaded Yorkshire Water DMA 15-min CSV")
    f.add_argument("--istanbul-csv", help="manually downloaded Istanbul daily consumption CSV (Kaggle)")

    b = sub.add_parser("build", help="generate data/generated + data/labels")
    b.add_argument("--seed", type=int, default=42)
    b.add_argument("--days", type=int, default=90)
    b.add_argument("--mode", choices=["offline", "public"], default="offline")
    b.add_argument("--yorkshire-csv", help="derive Yorkshire profile before building (public mode)")
    b.add_argument("--istanbul-csv", help="derive Istanbul profile before building (public mode)")
    b.add_argument("--anonymize-osm-names", action="store_true")

    sub.add_parser("validate", help="schema + invariant checks")

    au = sub.add_parser("audit", help="read-only audit of ./Data_Pack (see docs/DATA_PACK_AUDIT.md)")
    au.add_argument("--json", metavar="PATH", help="also write findings as JSON")

    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    layout = Layout(Path(a.out))

    if a.cmd == "fetch":
        from .fetch import run_fetch
        status = run_fetch(layout, a)
        print(json.dumps(status, indent=2, ensure_ascii=False))
        print("ok: fetch finished (failures fall back to offline defaults at build time)")
        return 0
    if a.cmd == "build":
        if a.days < 14:
            ap.error("--days must be >= 14")
        if a.mode == "public" and (a.yorkshire_csv or a.istanbul_csv):
            from .derive import derive_istanbul, derive_yorkshire
            layout.ensure()
            print(derive_yorkshire(layout, a.yorkshire_csv), derive_istanbul(layout, a.istanbul_csv))
        from .build import run_build
        res = run_build(layout, a.seed, a.days, a.mode, anonymize_osm=a.anonymize_osm_names)
        print(json.dumps(res, indent=2))
        return 0
    if a.cmd == "audit":
        from .audit import audit_json, print_audit, run_audit
        findings = run_audit()
        print_audit(findings)
        if a.json:
            Path(a.json).parent.mkdir(parents=True, exist_ok=True)
            Path(a.json).write_text(json.dumps(audit_json(findings), indent=2, ensure_ascii=False), encoding="utf-8")
        return 1 if any(f.severity == "error" for f in findings) else 0
    if a.cmd == "validate":
        from .validate import run_validate
        r = run_validate(layout)
        return 0 if r["schema_failures_total"] == 0 and r["invariant_violations_total"] == 0 else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
