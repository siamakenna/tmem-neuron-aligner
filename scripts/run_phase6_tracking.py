#!/usr/bin/env python3
"""Run private synthetic tracking or an explicitly cleared 488 metadata packet."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tmem_align.audit_v1 import phase6_benchmark as benchmark


def _file_lock(parser, name):
    parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument(f"--expected-{name}-sha256", required=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    generate = sub.add_parser("generate", help="Generate invented observations and separate truth")
    evaluate = sub.add_parser("evaluate", help="Evaluate a digest-bound synthetic dataset")
    lock = sub.add_parser("lock", help="Pin the method options, code, and both holdouts")
    adapt = sub.add_parser("adapt", help="Evaluate a Phase 3 admitted and cleared metadata packet")
    for command in (generate, evaluate, lock, adapt):
        command.add_argument("--out", type=Path, required=True)
    for command in (generate, evaluate):
        command.add_argument("--split", choices=benchmark.SEEDS, required=True)
    evaluate.add_argument("--benchmark", choices=benchmark.BENCHMARKS, required=True)
    _file_lock(evaluate, "observations")
    _file_lock(evaluate, "truth")
    evaluate.add_argument("--lock", type=Path)
    evaluate.add_argument("--expected-lock-sha256")
    _file_lock(lock, "development-manifest")
    for dataset in ("heldout", "historical"):
        for kind in ("observations", "truth"):
            lock.add_argument(f"--{dataset}-{kind}-sha256", required=True)
    for name in ("bundle", "evidence", "authorization"):
        _file_lock(adapt, name)
    adapt.add_argument("--mode", choices=("fixture", "authentic"), required=True)
    adapt.add_argument(
        "--experimental-affine",
        action="store_true",
        help="Opt in to experimental affine rescue for cleared authentic metadata.",
    )
    args = parser.parse_args(argv)
    try:
        if args.action == "generate":
            benchmark.write_fixture(args.split, args.out)
            print(f"Invented {args.split} metadata and separate truth generated.")
        elif args.action == "evaluate":
            benchmark.run(
                args.observations,
                args.truth,
                args.out,
                benchmark=args.benchmark,
                split=args.split,
                expected_observations_sha256=args.expected_observations_sha256,
                expected_truth_sha256=args.expected_truth_sha256,
                lock_path=args.lock,
                expected_lock_sha256=args.expected_lock_sha256,
            )
            print("Synthetic evaluation completed. Authentic comparison NOT_EVALUATED.")
        elif args.action == "lock":
            benchmark.write_lock(
                args.development_manifest,
                args.out,
                expected_development_manifest_sha256=args.expected_development_manifest_sha256,
                heldout_observations_sha256=args.heldout_observations_sha256,
                heldout_truth_sha256=args.heldout_truth_sha256,
                historical_observations_sha256=args.historical_observations_sha256,
                historical_truth_sha256=args.historical_truth_sha256,
            )
            print("Development recommendation, evaluation code, and both holdouts locked.")
        else:
            from tmem_align.audit_v1 import phase6_admission_adapter as adapter

            result = adapter.run(
                args.bundle,
                args.evidence,
                args.authorization,
                args.out,
                mode=args.mode,
                expected_bundle_sha256=args.expected_bundle_sha256,
                expected_evidence_sha256=args.expected_evidence_sha256,
                expected_authorization_sha256=args.expected_authorization_sha256,
                experimental_affine=args.experimental_affine,
            )
            print(
                f"Metadata diagnostic comparison: {result['authentic_comparison']}. Accuracy NOT_EVALUATED."
            )
    except (
        ValueError,
        OSError,
        UnicodeError,
        RecursionError,
        TypeError,
        OverflowError,
        RuntimeError,
    ) as exc:
        # Do not echo malformed supplied paths or private provenance records.
        reason = str(exc) if type(exc) is ValueError else "invalid metadata or unsafe input/output"
        parser.exit(2, f"PHASE6_BLOCKED: {reason}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
