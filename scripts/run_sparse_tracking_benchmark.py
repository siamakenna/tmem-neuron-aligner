#!/usr/bin/env python3
"""Run a private read-only 488 detection benchmark or write a software fixture."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tmem_align.audit_v1.sparse_tracking_benchmark import make_fixture, run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--input", type=Path)
    modes.add_argument("--make-fixture", type=Path)
    parser.add_argument("--expected-input-sha256")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--max-distance-px", type=float)
    parser.add_argument("--ambiguity-margin-px", type=float)
    args = parser.parse_args(argv)
    if args.make_fixture is not None:
        if any(
            v is not None
            for v in (
                args.out,
                args.expected_input_sha256,
                args.max_distance_px,
                args.ambiguity_margin_px,
            )
        ):
            parser.error("--make-fixture is separate from comparison options")
    elif args.out is None:
        parser.error("--input requires --out")
    try:
        if args.make_fixture is not None:
            print("Private software fixture:", make_fixture(args.make_fixture))
            return 0
        result = run(
            args.input,
            args.out,
            expected_sha256=args.expected_input_sha256,
            max_distance_px=60.0 if args.max_distance_px is None else args.max_distance_px,
            ambiguity_margin_px=10.0
            if args.ambiguity_margin_px is None
            else args.ambiguity_margin_px,
        )
    except (OSError, UnicodeError, RecursionError, TypeError, OverflowError):
        parser.exit(2, "BENCHMARK_BLOCKED: input/output or metadata format error\n")
    except ValueError as exc:
        parser.exit(2, f"BENCHMARK_BLOCKED: {exc}\n")
    print("Private benchmark:", args.out)
    counts = result["counts"]
    print(
        "Detections:",
        counts["detections"],
        "| Scheduled pairs:",
        counts["scheduled_pairs"],
        "| Candidate rows:",
        counts["candidate_links"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
