#!/usr/bin/env python3
"""Generate or evaluate the private, synthetic-only advanced tracking benchmark."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tmem_align.audit_v1.advanced_tracking_benchmark import SEEDS, run, write_fixture


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--generate", choices=tuple(SEEDS))
    action.add_argument("--input", type=Path)
    parser.add_argument("--truth", type=Path)
    parser.add_argument("--expected-input-sha256")
    parser.add_argument("--expected-truth-sha256")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    locks = (args.truth, args.expected_input_sha256, args.expected_truth_sha256)
    if args.generate and any(x is not None for x in locks):
        parser.error("--generate does not accept a truth file or digest locks")
    if args.input and not all(locks):
        parser.error("--input requires --truth and both SHA-256 locks")
    try:
        if args.generate:
            write_fixture(args.generate, args.out)
            print(f"Synthetic {args.generate} observations and separate truth generated.")
        else:
            manifest = run(
                args.input,
                args.truth,
                args.out,
                expected_input_sha256=args.expected_input_sha256,
                expected_truth_sha256=args.expected_truth_sha256,
            )
            print(
                f"Synthetic {manifest['split']} benchmark complete. Authentic comparison NOT_EVALUATED."
            )
    except (OSError, UnicodeError, RecursionError, TypeError, OverflowError, RuntimeError):
        parser.exit(2, "BENCHMARK_BLOCKED: input/output or synthetic metadata format error\n")
    except ValueError as exc:
        parser.exit(2, f"BENCHMARK_BLOCKED: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
