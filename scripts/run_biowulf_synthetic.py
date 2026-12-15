#!/usr/bin/env python3
"""Run or verify a private, checkpointed synthetic-only tracking job."""

import argparse
import importlib.metadata
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tmem_align.audit_v1 import advanced_tracking_benchmark as phase5
from tmem_align.audit_v1 import phase6_benchmark as phase6
from tmem_align.audit_v1.cohort_admission import _read_locked
from tmem_align.audit_v1.full_plate import plain, private_output, sha

PROFILE = "tmem.biowulf_synthetic.v1"
EVIDENCE = "SOFTWARE_FIXTURE_ONLY"
RECEIPT = "completion.json"
CAP = 64 * 1024**2
INPUTS = ("observations.json", "truth.json")
PHASE5_RESULTS = (
    "association_outcomes.json",
    "benchmark_manifest.json",
    "METHOD_COMPARISON.csv",
    "MULTIWELL_SYNTHETIC_RESULTS.csv",
    "telemetry.json",
)
PHASE6_RESULTS = (
    "association_outcomes.json",
    "benchmark_manifest.json",
    "method_rows.json",
    "result_rows.json",
    "telemetry.json",
    "track_hypotheses.json",
)


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def checked_profile(mode, path, expected):
    if mode == "smoke":
        need(path is None and expected is None, "Smoke accepts no external input or profile")
        return None
    need(path is not None and expected is not None, "Benchmark requires an exact profile lock")
    profile, digest = _read_locked(path, expected)
    need(
        isinstance(profile, dict)
        and set(profile) == {"schema_version", "evidence_type", "split", "experimental_affine"}
        and profile["schema_version"] == PROFILE
        and profile["evidence_type"] == EVIDENCE
        and profile["split"] == "heldout"
        and profile["experimental_affine"] is True,
        "Only the explicit heldout synthetic profile with experimental opt-in is accepted",
    )
    return digest


def checkout_commit(expected):
    need(re.fullmatch(r"[0-9a-f]{40}", expected), "Expected commit must be a full Git SHA")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()

    actual = git("rev-parse", "HEAD")
    need(actual == expected, "Checkout commit differs from the expected commit")
    need(not git("status", "--porcelain", "--untracked-files=all"), "Checkout is not clean")
    return actual


def layout(mode):
    if mode == "smoke":
        return {f"inputs/{f}" for f in INPUTS} | {f"results/{f}" for f in PHASE5_RESULTS}
    return {
        f"{split}/{kind}/{f}"
        for split in ("development", "heldout")
        for kind, names in (("inputs", INPUTS), ("results", PHASE6_RESULTS))
        for f in names
    } | {"lock/benchmark_lock.json"}


def file_digest(path, *, limit=CAP):
    p = plain(path)
    info = p.stat()
    need(stat.S_ISREG(info.st_mode) and info.st_size <= limit, "Unsafe checkpoint file")
    return sha(p)


def artifact_hashes(directory, expected, *, completed=False):
    directory = plain(directory)
    need(directory.is_dir(), "Checkpoint must be a plain directory")
    allowed_dirs = {
        parent.as_posix()
        for name in expected
        for parent in Path(name).parents
        if parent != Path(".")
    }
    actual = set()
    for child in directory.rglob("*"):
        relative = child.relative_to(directory).as_posix()
        need(not child.is_symlink(), "Checkpoint contains a symlink")
        if child.is_dir():
            need(relative in allowed_dirs, "Unexpected checkpoint directory")
        else:
            actual.add(relative)
    need(
        actual == expected | ({RECEIPT} if completed else set()),
        "Incomplete or unexpected checkpoint",
    )
    return {name: file_digest(directory / name) for name in sorted(expected)}


def verify(directory, binding, expected):
    marker = plain(directory / RECEIPT)
    digest = file_digest(marker, limit=256 * 1024)
    receipt, _ = _read_locked(marker, digest)
    actual = artifact_hashes(directory, expected, completed=True)
    need(
        receipt == {**binding, "artifacts": actual}, "Completion receipt or artifact hash mismatch"
    )


def evaluate_phase6(inputs, dest, split, lock=None):
    return phase6.run(
        inputs / "observations.json",
        inputs / "truth.json",
        dest,
        benchmark=phase6.INDEPENDENT,
        split=split,
        expected_observations_sha256=sha(inputs / "observations.json"),
        expected_truth_sha256=sha(inputs / "truth.json"),
        lock_path=lock,
        expected_lock_sha256=sha(lock) if lock else None,
    )


def produce(directory, mode):
    if mode == "smoke":
        inputs = directory / "inputs"
        phase5.write_fixture("development", inputs)
        result = phase5.run(
            inputs / "observations.json",
            inputs / "truth.json",
            directory / "results",
            expected_input_sha256=sha(inputs / "observations.json"),
            expected_truth_sha256=sha(inputs / "truth.json"),
        )
        need(result["evidence_type"] == EVIDENCE, "Unexpected smoke evidence")
        return
    for split in ("development", "heldout"):
        phase6.write_fixture(split, directory / split / "inputs")
    dev = directory / "development" / "results"
    held = directory / "heldout"
    evaluate_phase6(directory / "development" / "inputs", dev, "development")
    lock = directory / "lock" / "benchmark_lock.json"
    manifest = dev / "benchmark_manifest.json"
    phase6.write_lock(
        manifest,
        lock.parent,
        expected_development_manifest_sha256=sha(manifest),
        heldout_observations_sha256=sha(held / "inputs" / "observations.json"),
        heldout_truth_sha256=sha(held / "inputs" / "truth.json"),
        historical_observations_sha256=phase6.HISTORICAL_INPUTS["observations_sha256"],
        historical_truth_sha256=phase6.HISTORICAL_INPUTS["truth_sha256"],
    )
    result = evaluate_phase6(held / "inputs", held / "results", "heldout", lock)
    need(result["evidence_type"] == EVIDENCE, "Unexpected benchmark evidence")


def run(mode, out, scratch, expected_commit, profile=None, profile_sha256=None):
    need(mode in ("smoke", "benchmark"), "Invalid job mode")
    config_digest = checked_profile(mode, profile, profile_sha256)
    commit = checkout_commit(expected_commit)
    out, scratch = plain(out), plain(scratch)
    need(scratch.is_dir(), "Allocated scratch directory unavailable")
    related = (ROOT, scratch, *((plain(profile),) if profile else ()))
    need(
        not any(out.is_relative_to(p) or p.is_relative_to(out) for p in related),
        "Durable output must be separate from checkout, scratch and profile",
    )
    binding = {
        "schema_version": "tmem.biowulf_completion.v1",
        "evidence_type": EVIDENCE,
        "authentic_comparison": "NOT_EVALUATED",
        "commit": commit,
        "mode": mode,
        "profile_sha256": config_digest,
        "runtime": {
            "python": platform.python_version(),
            "numpy": importlib.metadata.version("numpy"),
            "scipy": importlib.metadata.version("scipy"),
        },
    }
    expected = layout(mode)
    if out.exists():
        verify(out, binding, expected)
        return "VERIFIED_REUSE"
    with TemporaryDirectory(dir=scratch, prefix="tmem-synthetic-") as temporary:
        result = Path(temporary)
        produce(result, mode)
        artifacts = artifact_hashes(result, expected)
        private_output(out, inputs=(scratch, *((profile,) if profile else ())))
        for name in sorted(artifacts):
            dest = out / name
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (result / name).open("rb") as source, dest.open("xb") as target:
                shutil.copyfileobj(source, target)
        need(artifact_hashes(out, expected) == artifacts, "Durable copy hash mismatch")
        phase5._write(out / RECEIPT, {**binding, "artifacts": artifacts})
        verify(out, binding, expected)
    return "VERIFIED_COMPLETE"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("smoke", "benchmark"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--expected-profile-sha256")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        status = run(
            args.mode,
            args.out,
            args.scratch,
            args.expected_commit,
            args.profile,
            args.expected_profile_sha256,
        )
    except (ValueError, OSError, subprocess.CalledProcessError, RecursionError) as exc:
        parser.exit(2, f"TMEM_JOB_BLOCKED: {exc}\n")
    print(f"{status}: {EVIDENCE}; authentic tracking NOT_EVALUATED")


if __name__ == "__main__":
    main()
