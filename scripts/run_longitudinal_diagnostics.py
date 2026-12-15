#!/usr/bin/env python3
"""Run private synthetic longitudinal 488 diagnostics; authentic inputs are blocked."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from tmem_align.audit_v1.longitudinal_diagnostics import make_fixture, run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--input", type=Path)
    modes.add_argument("--make-fixture", type=Path)
    parser.add_argument("--expected-input-sha256")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.make_fixture is not None:
        if args.out is not None or args.expected_input_sha256 is not None:
            parser.error("--make-fixture cannot be used with comparison options")
    elif args.out is None or args.expected_input_sha256 is None:
        parser.error("--input requires --out and --expected-input-sha256")
    try:
        if args.make_fixture is not None:
            print("Private synthetic fixture:", make_fixture(args.make_fixture))
            return 0
        report = run(args.input, args.out, expected_sha256=args.expected_input_sha256)
    except (OSError, UnicodeError, RecursionError, TypeError, OverflowError):
        parser.exit(2, "DIAGNOSTIC_BLOCKED: input/output or metadata format error\n")
    except ValueError as exc:
        parser.exit(2, f"DIAGNOSTIC_BLOCKED: {exc}\n")
    counts = report["counts"]
    print(
        f"Synthetic only: {counts['groups']} scopes; {counts['scheduled_visits']} visits; "
        f"{counts['scheduled_pairs']} scheduled pairs. Authentic comparison blocked."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
