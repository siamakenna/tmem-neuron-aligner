#!/usr/bin/env python3
"""Check two digest-locked 488 metadata receipts; do not execute tracking."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tmem_align.audit_v1.cohort_admission import run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--expected-bundle-sha256", required=True)
    parser.add_argument("--expected-evidence-sha256", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = run(
            args.bundle,
            args.evidence,
            args.out,
            expected_bundle_sha256=args.expected_bundle_sha256,
            expected_evidence_sha256=args.expected_evidence_sha256,
        )
    except (OSError, UnicodeError, RecursionError, TypeError, OverflowError):
        parser.exit(2, "ADMISSION_BLOCKED: input/output or metadata format error\n")
    except ValueError as exc:
        parser.exit(2, f"ADMISSION_BLOCKED: {exc}\n")
    print(
        f"Authentic multiwell admission: {report['authentic_multiwell_admission']}; "
        "method comparison not evaluated."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
