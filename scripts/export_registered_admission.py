#!/usr/bin/env python3
"""Prepare a private exact-clearance request or export an approved 488 metadata packet."""

import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tmem_align.audit_v1 import registered_admission_export as bridge

GATE_MESSAGES = {
    "Missing or mismatched exact frozen dispositions",
    "Incomplete cohort: Phase 3 and geometry eligible pair sets differ",
    "No admitted multiwell cohort",
    "Wrong written clearance envelope",
    "Written clearance does not cover this exact packet or purpose",
    "Written clearance does not match exact original/registered source roster",
    "Phase 3 authorization receipt does not match written clearance",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Write only an unauthorized clearance request")
    export = commands.add_parser("export", help="Verify exact clearance and export metadata")
    for command in (prepare, export):
        command.add_argument(
            "--config", type=Path, required=True, help="Explicit locked JSON profile"
        )
        command.add_argument("--out", type=Path, required=True, help="New private directory")
    export.add_argument("--clearance", type=Path, required=True)
    export.add_argument("--expected-clearance-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            bridge.prepare(args.config, args.out)
            print("NOT_AUTHORIZED: see clearance-request.json. No runnable packet was written.")
        else:
            bridge.export(
                args.config,
                args.clearance,
                args.out,
                expected_clearance_sha256=args.expected_clearance_sha256,
            )
            print("Exact metadata packet admitted. Next: preflight researcher-workflow.json.")
    except bridge.ExportError as error:
        parser.exit(2, f"REGISTERED_ADMISSION_BLOCKED: {error}\n")
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        reason = str(error)
        if reason not in GATE_MESSAGES:
            reason = (
                "Check locked JSON schemas, complete source/visit coverage, exact clearance "
                "and a new private output outside the project and input locations."
            )
        parser.exit(2, f"REGISTERED_ADMISSION_BLOCKED: {reason}.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
