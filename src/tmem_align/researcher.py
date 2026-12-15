"""Check and run local 488 metadata diagnostics, or try an invented-data demo."""

import argparse
import json
import os
import re
import stat
from pathlib import Path

from .audit_v1 import advanced_tracking_benchmark as synthetic
from .audit_v1 import phase6_admission_adapter as adapter
from .audit_v1 import registered_admission_export as bridge
from .audit_v1 import sparse_tracking_benchmark as sparse
from .audit_v1.full_plate import plain, private_output, sha
from .source_context import PACKAGE, SourceReferenceError, reference_source, source_root

ROOT = source_root(required=False) or PACKAGE

SCHEMA = "tmem.researcher_workflow.v1"
ROLES = ("bundle", "evidence", "authorization")
CONFIG_CAP = 64 * 1024
SAFE_GATE_REASONS = {
    "Input SHA-256 mismatch": "A metadata digest differs from the independently supplied SHA-256.",
    "Input evidence kind does not match explicit adapter mode": (
        "This command accepts authentic metadata only; use demo for synthetic inputs."
    ),
    "No admitted multiwell cohort": "The packet has fewer than two admitted wells.",
    "Missing or mismatched exact frozen dispositions": (
        "The packet needs matching recorded frozen production dispositions."
    ),
    "Incomplete cohort: Phase 3 and geometry eligible pair sets differ": (
        "The Phase 3 admission and geometry-eligible pairs disagree."
    ),
}


class WorkflowError(ValueError):
    """A command-level message built without private input values."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid command or options; see researcher_workflow.py --help.\n")


def _config_path(value, parent):
    if (
        not isinstance(value, str)
        or not value
        or not value.strip()
        or any(
            ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF or char in "\\*?[]"
            for char in value
        )
        or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value)
        or value.startswith(("~", "//"))
    ):
        raise WorkflowError("Use explicit local JSON paths, not URLs, links, or patterns.")
    path = Path(value)
    return plain(path if path.is_absolute() else parent / path)


def load_config(config):
    """Read a strict bounded profile; expected receipt digests are never inferred."""
    try:
        config = plain(config)
        if config.suffix != ".json":
            raise WorkflowError("The profile must be a .json file.")
        with os.fdopen(
            os.open(config, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb"
        ) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > CONFIG_CAP:
                raise WorkflowError("Use a regular JSON profile no larger than 64 KiB.")
            payload = stream.read(CONFIG_CAP + 1)
        if len(payload) > CONFIG_CAP:
            raise WorkflowError("Use a regular JSON profile no larger than 64 KiB.")
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=sparse._unique_object,
            parse_constant=sparse._invalid_constant,
        )
    except WorkflowError:
        raise
    except (OSError, ValueError, RecursionError):
        raise WorkflowError(
            "Cannot read the profile: use a regular, unique-key UTF-8 JSON file."
        ) from None
    if (
        not isinstance(document, dict)
        or set(document) != {"schema_version", *ROLES}
        or document["schema_version"] != SCHEMA
    ):
        raise WorkflowError(
            "Profile must have the supported version and exactly three input roles."
        )
    paths, locks = [], {}
    for role in ROLES:
        record = document[role]
        if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
            raise WorkflowError(f"The {role} input requires exactly path and sha256.")
        digest = record["sha256"]
        if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise WorkflowError(f"The {role} input requires a lowercase SHA-256.")
        try:
            path = _config_path(record["path"], config.parent)
        except WorkflowError:
            raise
        except (OSError, ValueError):
            raise WorkflowError(
                f"The {role} path contains a symbolic link or parent traversal."
            ) from None
        if path.suffix != ".json":
            raise WorkflowError(f"The {role} input must be a JSON file.")
        paths.append(path)
        locks[f"expected_{role}_sha256"] = digest
    return tuple(paths), locks


def _check_output(out, inputs):
    try:
        out = plain(out)
        roots = (ROOT, PACKAGE, source_root(required=False))
        protected = tuple(root for root in roots if root is not None) + tuple(
            plain(item) for item in inputs
        )
        if any(out.is_relative_to(path) or path.is_relative_to(out) for path in protected):
            raise ValueError
        protected_stats = [ROOT.lstat()]
        for path in protected[1:]:
            try:
                protected_stats.append(path.lstat())
            except FileNotFoundError:
                # Admission reports missing receipts; do not misreport the output path.
                continue
        for ancestor in (out, *out.parents):
            try:
                info = ancestor.lstat()
            except FileNotFoundError:
                continue
            if (
                ancestor == out
                or not stat.S_ISDIR(info.st_mode)
                or any(os.path.samestat(info, item) for item in protected_stats)
            ):
                raise ValueError
            # In a wheel there is no implicit checkout root. Refuse any Git marker
            # on the destination path, including a worktree file or a broken link.
            try:
                (ancestor / ".git").lstat()
            except FileNotFoundError:
                continue
            raise ValueError
    except (OSError, ValueError):
        raise WorkflowError(
            "Choose a new, non-symlink output outside the checkout and inputs."
        ) from None
    return out


def _demo(out):
    out = private_output(out)
    inputs = synthetic.write_fixture("development", out / "inputs")
    observations, truth = inputs / "observations.json", inputs / "truth.json"
    synthetic.run(
        observations,
        truth,
        out / "diagnostics",
        expected_input_sha256=sha(observations),
        expected_truth_sha256=sha(truth),
    )
    print("SOFTWARE_FIXTURE_ONLY: authentic tracking and accuracy NOT_EVALUATED.")
    print("Inspect diagnostics/benchmark_manifest.json and diagnostics/association_outcomes.json.")


def run_workflow(action, *, config=None, out=None, source=None):
    """Run the existing sealed read-only or agreement-only workflow."""
    with reference_source(source):
        if action == "demo":
            _demo(_check_output(out, ()))
            return ()
        paths, locks = load_config(config)
        if action == "preflight":
            # Validate from the trusted reference when authentic provenance is needed.
            source_root()
            report = adapter.preflight(*paths, mode="authentic", **locks)
            return (json.dumps(report, sort_keys=True, separators=(",", ":")),)
        if action != "run":
            raise WorkflowError("Unsupported researcher workflow action.")
        source_root()
        output = _check_output(out, (*paths, config))
        adapter.run(*paths, output, mode="authentic", **locks)
        return (
            "Agreement-only diagnostics complete. Authentic accuracy NOT_EVALUATED.",
            "Inspect track_hypotheses.json and association_outcomes.json.",
            "Give authorized reviewers blinded_review_queue.json separately.",
        )


def workflow_error_message(exc, action):
    if isinstance(exc, (WorkflowError, SourceReferenceError)):
        return str(exc)
    fallback = (
        "Use a new writable private output and check the existing software environment."
        if action == "demo"
        else "Check that all three JSON inputs exist and that the packet satisfies written "
        "clearance, exact source and acquisition bindings, registration QC and frozen-link requirements."
    )
    return SAFE_GATE_REASONS.get(str(exc), fallback)


def run_bridge(action, *, config, out, source=None, clearance=None, expected_clearance_sha256=None):
    with reference_source(source):
        source_root()
        if action == "prepare-admission":
            bridge.prepare(config, out)
            return "NOT_AUTHORIZED: see clearance-request.json. No runnable packet was written."
        if action != "export-admission":
            raise WorkflowError("Unsupported admission action.")
        bridge.export(config, clearance, out, expected_clearance_sha256=expected_clearance_sha256)
        return "Exact metadata packet admitted. Next: preflight researcher-workflow.json."


def bridge_error_message(exc):
    known = {
        "Missing or mismatched exact frozen dispositions",
        "Incomplete cohort: Phase 3 and geometry eligible pair sets differ",
        "No admitted multiwell cohort",
        "Wrong written clearance envelope",
        "Written clearance does not cover this exact packet or purpose",
        "Written clearance does not match exact original/registered source roster",
        "Phase 3 authorization receipt does not match written clearance",
    }
    if isinstance(exc, (WorkflowError, SourceReferenceError, bridge.ExportError)) or str(exc) in known:
        return str(exc)
    return (
        "Check locked JSON schemas, complete source/visit coverage, exact clearance "
        "and a new private output outside the project and input locations."
    )


def main(argv=None):
    parser = Parser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    preflight = sub.add_parser("preflight", help="Check an exact authorized packet without writing")
    run = sub.add_parser("run", help="Run admitted agreement-only diagnostics in a new directory")
    demo = sub.add_parser(
        "demo", help="Generate invented examples; no authorization or images needed"
    )
    for command in (preflight, run):
        command.add_argument("--config", type=Path, required=True)
        command.add_argument("--source-root", type=Path)
    for command in (run, demo):
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        for line in run_workflow(
            args.command,
            config=getattr(args, "config", None),
            out=getattr(args, "out", None),
            source=getattr(args, "source_root", None),
        ):
            print(line)
    except (ValueError, OSError, TypeError, KeyError, RecursionError, RuntimeError) as exc:
        reason = workflow_error_message(exc, args.command)
        parser.exit(2, f"RESEARCHER_WORKFLOW_BLOCKED: {reason}\n")
    return 0
