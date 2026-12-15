"""A deliberately small, synchronous durable queue using only the standard library.

``load_manifest(path)`` validates a version-1 JSON document. ``Queue(path, run_root)``
pins its exact bytes and executable/source/config fingerprints in a persistent run
directory. ``status()`` explains all blocks and includes prior attempt receipts.
``run(task_id, execute=False, admission=None)`` defaults to a dry run and performs
at most one attempt per call. Eligible software/fixture retries require another
explicit call; all attempts together are capped at two. A changed binding or
tampered successful output invalidates the existing run; choose a new, reviewed
manifest/run directory instead of resetting history.

Only reviewed manifest argv arrays are executable. There is no event ingestion,
shell, scheduler, network client, background worker, or autonomous approval here.
This is an execution guard, not an OS sandbox: reviewed programs retain the
operator's OS permissions. All source/config files used by a program must be
declared in ``inputs`` (or embedded literally in the immutable argv).

Scientific/approval-gated execution needs an operator-pinned
``authorization_sha256``. It must match ``canonical_sha256(admission)`` for an
exact, explicitly approved admission binding the queue, task definition and input
declarations. ``task_definition_sha256`` omits only that authorization field, so
approval can be prepared without a circular manifest hash. Events cannot mint
this pinned authority. Blocked records/reference/source tasks cannot be admitted.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable


INITIAL_STATES = {"READY", "BLOCKED_RECORDS", "BLOCKED_REFERENCE", "BLOCKED_SOURCE", "NEEDS_APPROVAL"}
KINDS = {"software", "fixture", "scientific"}
MAX_TASKS = 1000
MAX_BUDGET_SECONDS = 86400
MAX_LOG_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_SHELLS = {"sh", "bash", "dash", "zsh", "fish", "csh", "tcsh", "ksh", "cmd", "cmd.exe", "powershell", "pwsh"}
LEASE_DIRECTORY = ".tmem-output-leases"
# realpath(run_root/.queue.lock) -> (owning pid, descriptor). Keyed by pid so a
# forked child never inherits its parent's claim.
_HELD_LOCKS: dict[str, tuple[int, int]] = {}


class ManifestError(ValueError):
    """The manifest is malformed or contains an unsupported declaration."""


class QueueError(RuntimeError):
    """The durable run cannot be safely opened or continued."""


class QueueBusy(QueueError):
    """Another process owns this queue's execution lock."""


def canonical_sha256(value: Any) -> str:
    """Hash the exact canonical JSON representation used by admission bindings."""
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def task_definition_sha256(task: dict) -> str:
    return canonical_sha256({key: value for key, value in task.items() if key != "authorization_sha256"})


def inputs_sha256(manifest: dict) -> str:
    return canonical_sha256({"source_root": manifest["source_root"],
                             "source_revision": manifest.get("source_revision"),
                             "inputs": manifest["inputs"]})


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ManifestError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=lambda value: (_ for _ in ()).throw(ManifestError(f"Invalid number {value}")))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise QueueError(f"Cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ManifestError(f"Expected JSON object: {path}")
    return value


def _keys(value: dict, allowed: set, required: set, name: str) -> None:
    if not isinstance(value, dict):
        raise ManifestError(f"{name} must be an object")
    if set(value) - allowed:
        raise ManifestError(f"Unknown {name} fields: {sorted(set(value) - allowed)}")
    if required - set(value):
        raise ManifestError(f"Missing {name} fields: {sorted(required - set(value))}")


def _positive_number(value: Any, name: str, maximum: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not 0 < value <= maximum:
        raise ManifestError(f"{name} must be > 0 and <= {maximum}")


def _relative(value: Any, name: str, allow_dot: bool = False) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ManifestError(f"{name} must be a nonempty relative path")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or (str(path) == "." and not allow_dot):
        raise ManifestError(f"{name} must stay inside source_root")
    return value


def _argv(value: Any, name: str) -> None:
    if not isinstance(value, list) or not 1 <= len(value) <= 256 or any(
        not isinstance(arg, str) or not arg or "\x00" in arg or len(arg) > 65536 for arg in value
    ):
        raise ManifestError(f"{name} must be a nonempty bounded argv list")
    if not Path(value[0]).is_absolute():
        raise ManifestError(f"{name}[0] must pin an absolute executable path")
    if Path(value[0]).name.lower() in _SHELLS or Path(value[0]).resolve().name.lower() in _SHELLS:
        raise ManifestError(f"{name} cannot invoke a shell")


def load_manifest(path: str | Path) -> dict:
    """Return a validated, unmodified manifest dict; do not execute or admit work."""
    path = Path(path)
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ManifestError("Manifest exceeds 4 MiB")
    manifest = _read_json(path)
    required = {"schema_version", "queue_id", "source_root", "budget_seconds", "max_tasks", "inputs", "tasks"}
    _keys(manifest, required | {"source_revision", "max_log_bytes", "description"}, required, "manifest")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ManifestError("Only schema_version 1 is supported")
    if not isinstance(manifest["queue_id"], str) or not _ID.fullmatch(manifest["queue_id"]):
        raise ManifestError("Invalid queue_id")
    if not isinstance(manifest["source_root"], str) or not manifest["source_root"] or "\x00" in manifest["source_root"]:
        raise ManifestError("source_root must be an explicit path")
    if "source_revision" in manifest and (not isinstance(manifest["source_revision"], str) or not manifest["source_revision"].strip()):
        raise ManifestError("source_revision must be a nonempty string")
    _positive_number(manifest["budget_seconds"], "budget_seconds", MAX_BUDGET_SECONDS)
    if type(manifest["max_tasks"]) is not int or not 1 <= manifest["max_tasks"] <= MAX_TASKS:
        raise ManifestError(f"max_tasks must be an integer in 1..{MAX_TASKS}")
    if "max_log_bytes" in manifest and (type(manifest["max_log_bytes"]) is not int or not 1 <= manifest["max_log_bytes"] <= MAX_LOG_BYTES):
        raise ManifestError(f"max_log_bytes must be an integer in 1..{MAX_LOG_BYTES}")
    if not isinstance(manifest["inputs"], list):
        raise ManifestError("inputs must be a list of path/sha256 pins")
    input_paths = set()
    for item in manifest["inputs"]:
        _keys(item, {"path", "sha256"}, {"path", "sha256"}, "input")
        rel = _relative(item["path"], "input.path")
        if rel in input_paths or not isinstance(item["sha256"], str) or not _SHA.fullmatch(item["sha256"]):
            raise ManifestError("Input paths must be unique with lowercase SHA-256 pins")
        input_paths.add(rel)
    tasks = manifest["tasks"]
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= manifest["max_tasks"]:
        raise ManifestError("tasks must be nonempty and within declared max_tasks")
    ids, output_owners = set(), {}
    for task in tasks:
        required_task = {"id", "kind", "dependencies", "state"}
        _keys(task, required_task | {"reason", "description", "command", "acceptance_commands", "cwd", "outputs",
                                    "timeout_seconds", "max_attempts", "retry_on", "authorization_sha256"},
              required_task, "task")
        task_id = task["id"]
        if not isinstance(task_id, str) or not _ID.fullmatch(task_id) or task_id in ids:
            raise ManifestError("Task IDs must be unique portable identifiers")
        ids.add(task_id)
        if not isinstance(task["kind"], str) or not isinstance(task["state"], str) or task["kind"] not in KINDS or task["state"] not in INITIAL_STATES:
            raise ManifestError(f"Unknown task kind/state: {task_id}")
        if not isinstance(task["dependencies"], list) or any(not isinstance(dep, str) for dep in task["dependencies"]) or len(set(task["dependencies"])) != len(task["dependencies"]):
            raise ManifestError(f"dependencies must be an explicit unique list: {task_id}")
        if task["state"].startswith("BLOCKED_") and not str(task.get("reason", "")).strip():
            raise ManifestError(f"Blocked task requires reason: {task_id}")
        if task["state"] == "READY":
            missing = {"command", "acceptance_commands", "cwd", "outputs", "timeout_seconds"} - set(task)
            if missing:
                raise ManifestError(f"READY task {task_id} lacks {sorted(missing)}")
        if "command" in task:
            _argv(task["command"], f"{task_id}.command")
        acceptance = task.get("acceptance_commands", [])
        if not isinstance(acceptance, list) or len(acceptance) > 16:
            raise ManifestError(f"acceptance_commands must be a list of at most 16 argv lists: {task_id}")
        for argv in acceptance:
            _argv(argv, f"{task_id}.acceptance_commands")
        if task["state"] == "READY" and task["kind"] in {"software", "fixture"} and not acceptance:
            raise ManifestError(f"READY software/fixture task requires acceptance commands: {task_id}")
        if "cwd" in task:
            _relative(task["cwd"], f"{task_id}.cwd", allow_dot=True)
        if "timeout_seconds" in task:
            _positive_number(task["timeout_seconds"], f"{task_id}.timeout_seconds", manifest["budget_seconds"])
        outputs = task.get("outputs", [])
        if not isinstance(outputs, list):
            raise ManifestError(f"outputs must be a list: {task_id}")
        for output in outputs:
            _relative(output, f"{task_id}.output")
            if LEASE_DIRECTORY in Path(output).parts:
                raise ManifestError(f"Output may not be inside a {LEASE_DIRECTORY} ownership directory: {output}")
            normalized = str(Path(output))
            if normalized in output_owners or normalized in {str(Path(p)) for p in input_paths}:
                raise ManifestError(f"Output is duplicate or overwrites a pinned input: {output}")
            output_owners[normalized] = task_id
        attempts = task.get("max_attempts", 1)
        retry_on = task.get("retry_on", [])
        if type(attempts) is not int or attempts not in (1, 2) or not isinstance(retry_on, list) or any(f not in {"exit", "timeout"} for f in retry_on):
            raise ManifestError(f"Invalid retry policy: {task_id}")
        if task["kind"] == "scientific" and (attempts != 1 or retry_on):
            raise ManifestError("Scientific tasks cannot retry automatically or have multiple attempts")
        if "authorization_sha256" in task and (not isinstance(task["authorization_sha256"], str) or not _SHA.fullmatch(task["authorization_sha256"])):
            raise ManifestError(f"Invalid authorization_sha256: {task_id}")
    by_id = {task["id"]: task for task in tasks}
    pending = {task_id: set(task["dependencies"]) for task_id, task in by_id.items()}
    if any(deps - ids for deps in pending.values()):
        raise ManifestError("Unknown dependency")
    while pending:
        complete = {task_id for task_id, deps in pending.items() if not deps}
        if not complete:
            raise ManifestError("Dependency cycle")
        pending = {task_id: deps - complete for task_id, deps in pending.items() if task_id not in complete}
    return manifest


def _sha_file(path: Path, deadline: float | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            if deadline is not None and time.monotonic() >= deadline:
                raise QueueError("Reserved runtime exhausted during hash verification")
            digest.update(block)
    return digest.hexdigest()


def _confined(root: Path, rel: str) -> Path:
    path = root / rel
    if not path.resolve().is_relative_to(root):
        raise QueueError(f"Path escapes pinned root: {rel}")
    current = root
    for part in Path(rel).parts:
        current = current / part
        if current.is_symlink():
            raise QueueError(f"Symlink paths are not permitted: {rel}")
    return path


def _atomic_json(path: Path, value: dict) -> None:
    data = _json_bytes(value)
    descriptor, temporary = tempfile.mkstemp(prefix=".queue-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _process_identity(pid: int) -> str | None:
    """Linux birth identity prevents killing an unrelated reused PID on recovery."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return f"{boot}:{fields[19]}"
    except (OSError, IndexError):
        return None


def _output_identity(path: Path, deadline: float | None = None) -> dict | None:
    """Identity of a regular output file, never following a symlink; None if not a regular file."""
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        return None
    return {"sha256": _sha_file(path, deadline), "size": info.st_size, "st_dev": info.st_dev, "st_ino": info.st_ino}


def _read_nofollow(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        chunks = []
        while True:
            block = os.read(descriptor, 65536)
            if not block:
                return b"".join(chunks)
            chunks.append(block)
    finally:
        os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _create_lease(lease: Path, owner: dict) -> str:
    """Exclusively create a complete lease file, or report who already owns it.

    The lease is written to a private temporary file and published with link(2),
    which fails if the lease exists. A reader therefore never observes a partial
    lease, and an existing lease is never overwritten. Returns CREATED, OURS, or
    a blocking reason.
    """
    directory = lease.parent
    if directory.is_symlink():
        return f"OUTPUT_LEASE_UNVERIFIABLE: lease directory is a symlink: {directory}"
    try:
        directory.mkdir(exist_ok=True)
    except OSError as exc:
        return f"OUTPUT_LEASE_UNVERIFIABLE: cannot create lease directory {directory}: {exc}"
    if directory.is_symlink() or not directory.is_dir():
        return f"OUTPUT_LEASE_UNVERIFIABLE: lease directory is not a plain directory: {directory}"
    data = _json_bytes(owner)
    descriptor, temporary = tempfile.mkstemp(prefix=".lease-tmp-", dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, lease)
            _fsync_directory(directory)
            return "CREATED"
        except FileExistsError:
            pass
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    try:
        existing = json.loads(_read_nofollow(lease), object_pairs_hook=_unique_object)
    except (OSError, ValueError, ManifestError) as exc:
        return f"OUTPUT_LEASE_UNVERIFIABLE: existing lease {lease} cannot be read safely ({type(exc).__name__}); preserved for operator review"
    if existing == owner:
        return "OURS"
    if not isinstance(existing, dict):
        return f"OUTPUT_LEASE_UNVERIFIABLE: existing lease {lease} is malformed; preserved for operator review"
    return (f"OUTPUT_OWNED_BY_OTHER_RUN: {owner['output']} resolves to {owner['output_realpath']}, which is leased by "
            f"run {existing.get('run_root')} task {existing.get('task_id')}; nothing executed")


class Queue:
    """One finite queue bound forever to one manifest and durable run directory."""

    def __init__(self, manifest_path: str | Path, run_root: str | Path, *, create: bool = True):
        """``create=False`` opens an existing run read-only for reporting; it never creates state."""
        self.manifest_path = Path(manifest_path).absolute()
        if self.manifest_path.is_symlink():
            raise QueueError("Manifest path must not be a symlink")
        self.manifest = load_manifest(self.manifest_path)
        manifest_bytes = self.manifest_path.read_bytes()
        parsed_bytes = json.loads(manifest_bytes, object_pairs_hook=_unique_object)
        self.definition_hash = canonical_sha256(self.manifest)
        if canonical_sha256(parsed_bytes) != self.definition_hash:
            raise QueueError("Manifest changed while loading; no run was initialized")
        self.manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
        declared_root = Path(self.manifest["source_root"])
        if not declared_root.is_absolute():
            declared_root = self.manifest_path.parent / declared_root
        self.source_root = declared_root.resolve()
        self.run_root = Path(run_root).absolute()
        if self.run_root.resolve() != self.run_root:
            raise QueueError("run_root must be a canonical path without symlinks")
        self.state_path = self.run_root / "state.json"
        if not create and not self.state_path.is_file():
            raise QueueError("No existing durable queue state; read-only open does not create a run")
        self.run_root.mkdir(parents=True, exist_ok=True)
        if self.state_path.is_symlink():
            raise QueueError("state.json must not be a symlink")
        self.tasks = {task["id"]: task for task in self.manifest["tasks"]}
        self.input_hash = inputs_sha256(self.manifest)
        self.runtime_pins, self.runtime_issues = self._runtime_fingerprints()
        if not self.state_path.exists():
            with self._lock():
                if not self.state_path.exists():
                    snapshot = self.run_root / "manifest.json"
                    if snapshot.exists():
                        raise QueueError("Partial existing run: manifest snapshot without state; preserve it and use a new run_root")
                    with snapshot.open("xb") as handle:
                        handle.write(manifest_bytes)
                        handle.flush()
                        os.fsync(handle.fileno())
                    _atomic_json(self.state_path, {
                        "schema_version": 1, "queue_id": self.manifest["queue_id"],
                        "manifest_sha256": self.manifest_hash, "manifest_definition_sha256": self.definition_hash,
                        "inputs_sha256": self.input_hash,
                        "source_root": str(self.source_root), "runtime_pins": self.runtime_pins,
                        "created_at": _now(), "consumed_seconds": 0.0,
                        "tasks": {task_id: {"status": "PENDING", "attempts": []} for task_id in self.tasks},
                    })

    def _lock_key(self) -> str:
        # Key by the canonical run directory, but never resolve the lock file itself:
        # it is opened with O_NOFOLLOW so a planted symlink is refused.
        return str(Path(os.path.realpath(self.run_root)) / ".queue.lock")

    def _holds_lock(self) -> bool:
        held = _HELD_LOCKS.get(self._lock_key())
        return held is not None and held[0] == os.getpid()

    @contextmanager
    def _lock(self):
        """Own the run's claim through exactly one descriptor per process.

        A process that already owns this run's claim never reopens or re-probes
        the lock file: flock ownership is per open file description locally,
        but some network filesystems emulate flock with per-process record
        locks, where a second open/close could release the first claim.
        """
        key = self._lock_key()
        if self._holds_lock():
            raise QueueError("Nested queue claim requested while this process already owns it")
        descriptor = os.open(self.run_root / ".queue.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise QueueBusy("Another executor holds the queue claim lock") from exc
            _HELD_LOCKS[key] = (os.getpid(), descriptor)
            try:
                yield
            finally:
                _HELD_LOCKS.pop(key, None)
        finally:
            os.close(descriptor)

    def _claim_active(self) -> bool:
        """Read-only claim report: never re-probe a claim this process already owns."""
        if self._holds_lock():
            return True
        try:
            with self._lock():
                return False
        except QueueBusy:
            return True

    def _state(self) -> dict:
        if self.state_path.is_symlink():
            raise QueueError("state.json must not be a symlink")
        state = _read_json(self.state_path)
        if state.get("schema_version") != 1 or not isinstance(state.get("tasks"), dict) or not isinstance(state.get("consumed_seconds"), (int, float)):
            raise QueueError("Malformed persistent state; preserve run_root for investigation")
        return state

    def _runtime_fingerprints(self, deadline: float | None = None) -> tuple[dict, list]:
        pins, issues = {}, []
        for task in self.tasks.values():
            for argv in ([task["command"]] if "command" in task else []) + task.get("acceptance_commands", []):
                executable = Path(argv[0])
                if str(executable) in pins:
                    continue
                try:
                    pins[str(executable)] = {"resolved": str(executable.resolve()), "sha256": _sha_file(executable, deadline)}
                    if not os.access(executable, os.X_OK):
                        issues.append(f"Executable is not executable: {executable}")
                except (OSError, QueueError) as exc:
                    issues.append(f"Executable unavailable: {executable}: {exc}")
        return pins, issues

    def _binding_issues(self, state: dict, deadline: float | None = None) -> list[str]:
        issues = list(state.get("recovery_issues", []))
        if canonical_sha256(self.manifest) != state.get("manifest_definition_sha256"):
            issues.append("In-memory manifest declaration changed; execution refused")
        if self.run_root.resolve() != self.run_root:
            issues.append("Durable run directory path changed or became a symlink")
        try:
            if _sha_file(self.manifest_path, deadline) != state.get("manifest_sha256") or self.manifest_hash != state.get("manifest_sha256"):
                issues.append("Manifest bytes changed; existing run cannot be rebound")
            if _sha_file(self.run_root / "manifest.json", deadline) != state.get("manifest_sha256"):
                issues.append("Immutable manifest snapshot changed")
        except OSError as exc:
            issues.append(f"Manifest binding unavailable: {exc}")
        if state.get("inputs_sha256") != self.input_hash or state.get("source_root") != str(self.source_root):
            issues.append("Source/config input declaration or source root changed")
        if self.source_root.resolve() != self.source_root:
            issues.append("Pinned source root changed or became a symlink")
        if not self.source_root.is_dir():
            issues.append(f"Source root unavailable: {self.source_root}")
        runtime_pins, runtime_issues = self._runtime_fingerprints(deadline)
        issues.extend(runtime_issues)
        if runtime_pins != state.get("runtime_pins"):
            issues.append("Pinned runtime executable changed")
        for item in self.manifest["inputs"]:
            try:
                path = _confined(self.source_root, item["path"])
                if not path.is_file() or _sha_file(path, deadline) != item["sha256"]:
                    issues.append(f"Pinned source/config input missing or changed: {item['path']}")
            except (OSError, QueueError) as exc:
                issues.append(f"Invalid pinned input {item['path']}: {exc}")
        for task in self.tasks.values():
            if "cwd" in task and task["state"] in {"READY", "NEEDS_APPROVAL"}:
                try:
                    if not _confined(self.source_root, task["cwd"]).is_dir():
                        issues.append(f"Pinned cwd unavailable: {task['id']}:{task['cwd']}")
                except QueueError as exc:
                    issues.append(str(exc))
            for output in task.get("outputs", []):
                try:
                    path = _confined(self.source_root, output)
                    if path == self.manifest_path or path.is_relative_to(self.run_root):
                        issues.append(f"Output overlaps manifest or durable run directory: {output}")
                except QueueError as exc:
                    issues.append(str(exc))
        return issues

    def _receipt(self, attempt: dict) -> dict:
        path = _confined(self.run_root, attempt["receipt"])
        if _sha_file(path) != attempt["receipt_sha256"]:
            raise QueueError("Attempt receipt hash changed")
        return _read_json(path)

    def _attempt_reports(self, record: dict) -> tuple[list, list]:
        reports, issues = [], []
        for attempt in record.get("attempts", []):
            if "receipt" not in attempt:
                reports.append(dict(attempt))
                continue
            try:
                reports.append(self._receipt(attempt))
            except (OSError, KeyError, QueueError, ManifestError) as exc:
                issues.append(f"Prior receipt cannot be verified: {exc}")
                reports.append(dict(attempt))
        return reports, issues

    def status(self) -> dict:
        """Read-only report; inspect output hashes before treating success as reusable."""
        state = self._state()
        issues = self._binding_issues(state)
        claim_active = self._claim_active()
        reports = {}
        for task_id, task in self.tasks.items():
            record = state["tasks"].get(task_id, {"status": "PENDING", "attempts": []})
            attempts, receipt_issues = self._attempt_reports(record)
            issues.extend(f"{task_id}: {issue}" for issue in receipt_issues)
            status, reason = record["status"], record.get("reason", "")
            if status == "SUCCEEDED" and attempts and not receipt_issues:
                expected_outputs = attempts[-1].get("output_sha256", {})
                if set(expected_outputs) != set(task.get("outputs", [])):
                    issues.append(f"{task_id}: successful receipt output set changed")
                for output, expected in expected_outputs.items():
                    try:
                        if _sha_file(_confined(self.source_root, output)) != expected:
                            issues.append(f"{task_id}: successful output hash changed: {output}")
                    except (OSError, QueueError) as exc:
                        issues.append(f"{task_id}: successful output unavailable: {output}: {exc}")
            if status == "PENDING":
                status = task["state"]
                reason = task.get("reason", "")
                if status == "READY" and (task["kind"] == "scientific" or "authorization_sha256" in task):
                    status, reason = "NEEDS_APPROVAL", "Explicit operator-pinned admission required"
            elif status == "RUNNING" and not claim_active:
                status, reason = "STOPPED", "Prior RUNNING claim has no owner; explicit recovery will preserve evidence and reserve its full runtime"
            retry_eligible = (status == "FAILED" and task["kind"] != "scientific"
                              and len(attempts) < task.get("max_attempts", 1) and bool(attempts)
                              and attempts[-1].get("failure_type") in task.get("retry_on", []))
            reports[task_id] = {"id": task_id, "kind": task["kind"], "status": status,
                                "reason": reason, "attempts": attempts, "retry_eligible": retry_eligible,
                                "task_definition_sha256": task_definition_sha256(task)}
        for task_id, task in self.tasks.items():
            report = reports[task_id]
            if report["status"] in {"READY", "NEEDS_APPROVAL"}:
                missing = [f"{dep}={reports[dep]['status']}" for dep in task["dependencies"] if reports[dep]["status"] != "SUCCEEDED"]
                if missing:
                    report.update(status="BLOCKED_SOURCE", reason="Unsatisfied dependencies: " + ", ".join(missing), retry_eligible=False)
        remaining = max(0.0, self.manifest["budget_seconds"] - state["consumed_seconds"])
        if issues:
            for report in reports.values():
                report.update(status="BLOCKED_SOURCE", reason="Run invalidated: " + "; ".join(issues), retry_eligible=False)
        elif remaining <= 0:
            for report in reports.values():
                if report["status"] in {"READY", "NEEDS_APPROVAL"} or report["retry_eligible"]:
                    report.update(status="STOPPED", reason="Declared cumulative runtime budget exhausted", retry_eligible=False)
        retired = {}
        for task_id, record in state["tasks"].items():
            if task_id not in self.tasks:
                attempts, _ = self._attempt_reports(record)
                retired[task_id] = {"status": record["status"], "reason": record.get("reason", ""), "attempts": attempts}
        return {"queue_id": self.manifest["queue_id"], "manifest_sha256": state.get("manifest_sha256"),
                "inputs_sha256": self.input_hash, "run_root": str(self.run_root),
                "budget_seconds": self.manifest["budget_seconds"], "consumed_seconds": state["consumed_seconds"],
                "remaining_seconds": remaining, "invalidated": bool(issues), "invalidation_reasons": issues,
                "tasks": reports, "retired_tasks": retired, "claim_active": claim_active}

    def _admission_error(self, task: dict, admission: dict | None) -> str | None:
        if task["kind"] != "scientific" and task["state"] != "NEEDS_APPROVAL" and "authorization_sha256" not in task:
            return None
        if not task.get("authorization_sha256"):
            return "Task has no operator-pinned authorization_sha256"
        required = {"schema_version", "queue_id", "task_id", "task_definition_sha256", "inputs_sha256",
                    "approved", "approved_by", "approval_reference", "evidence"}
        if not isinstance(admission, dict) or set(admission) != required:
            return "Admission missing or has unsupported fields"
        if type(admission["schema_version"]) is not int or admission["schema_version"] != 1 or admission["approved"] is not True:
            return "Admission is not explicitly approved version 1"
        for key in ("approved_by", "approval_reference", "evidence"):
            if not isinstance(admission[key], str) or not admission[key].strip():
                return f"Admission requires nonempty {key}"
        expected = {"queue_id": self.manifest["queue_id"], "task_id": task["id"],
                    "task_definition_sha256": task_definition_sha256(task), "inputs_sha256": self.input_hash}
        if any(admission[key] != value for key, value in expected.items()):
            return "Admission does not bind this queue, task definition and source/config inputs"
        if canonical_sha256(admission) != task["authorization_sha256"]:
            return "Admission hash does not match operator-pinned authority"
        return None

    def _finish(self, state: dict, task_id: str, receipt: dict, attempt_dir: Path, filename: str = "receipt.json") -> None:
        path = _confined(self.run_root, str((attempt_dir / filename).relative_to(self.run_root)))
        if path.exists():
            if path.read_bytes() != _json_bytes(receipt):
                raise QueueError(f"Refusing to overwrite prior attempt evidence: {path}")
        else:
            _atomic_json(path, receipt)
        state["tasks"][task_id]["attempts"][-1] = {"receipt": str(path.relative_to(self.run_root)), "receipt_sha256": _sha_file(path)}
        state["tasks"][task_id].update(status=receipt["status"], reason=receipt.get("reason", ""))
        state["consumed_seconds"] += receipt["elapsed_seconds"]
        _atomic_json(self.state_path, state)

    def _recover_interrupted(self, state: dict) -> None:
        for task_id, record in state["tasks"].items():
            if record["status"] != "RUNNING":
                continue
            attempt = record["attempts"][-1]
            directory = _confined(self.run_root, attempt["directory"])
            completed = _confined(self.run_root, str((directory / "receipt.json").relative_to(self.run_root)))
            if completed.exists():
                final = _read_json(completed)
                identity_fields = ("task_id", "attempt", "manifest_sha256", "inputs_sha256", "task_definition_sha256")
                if (all(final.get(key) == attempt.get(key) for key in identity_fields)
                        and final.get("status") in {"SUCCEEDED", "FAILED", "STOPPED"}
                        and isinstance(final.get("elapsed_seconds"), (int, float))
                        and math.isfinite(final["elapsed_seconds"]) and final["elapsed_seconds"] >= 0):
                    self._finish(state, task_id, final, directory)
                    continue
            receipt = dict(attempt)
            process = attempt.get("process", {})
            pid, identity = process.get("pid"), process.get("identity")
            if type(pid) is int and identity and _process_identity(pid) == identity:
                try:
                    os.killpg(pid, signal.SIGKILL)
                    receipt["recovered_process_group"] = pid
                except ProcessLookupError:
                    pass
            else:
                unresolved = not process
                if type(pid) is int:
                    try:
                        os.killpg(pid, 0)
                        unresolved = True
                    except ProcessLookupError:
                        pass
                if unresolved:
                    state.setdefault("recovery_issues", []).append(
                        f"{task_id}: interrupted process identity cannot be safely verified; operator process review required before any new execution")
            receipt.update(status="STOPPED", failure_type="interrupted", finished_at=_now(),
                           elapsed_seconds=attempt["allocated_seconds"],
                           reason="Previous executor stopped without a final receipt; charged its entire reserved budget; no automatic retry")
            if completed.exists():
                receipt["uncommitted_receipt_sha256"] = _sha_file(completed)
            self._finish(state, task_id, receipt, directory, "recovery-receipt.json")

    # ---- Output ownership and attempt-bound freshness -------------------------------

    def _lease_location(self, output: str) -> tuple[Path, Path, Path]:
        """Create missing output parents inside source_root (never through symlinks) and
        return (declared path, canonical real path, lease file). The lease lives beside the
        canonical output, so every run whose declaration resolves to the same file meets
        the same lease regardless of source_root spelling or run directory."""
        path = _confined(self.source_root, output)
        current = self.source_root
        for part in Path(output).parent.parts:
            current = current / part
            if current.is_symlink():
                raise QueueError(f"Symlink paths are not permitted: {output}")
            if not current.exists():
                try:
                    os.mkdir(current)
                except FileExistsError:
                    pass
            if current.is_symlink() or not current.is_dir():
                raise QueueError(f"Output parent is not a plain directory: {output}")
        real_parent = Path(os.path.realpath(path.parent))
        if not real_parent.is_relative_to(self.source_root):
            raise QueueError(f"Output parent escapes pinned root: {output}")
        canonical = real_parent / path.name
        return path, canonical, real_parent / LEASE_DIRECTORY / (path.name + ".lease.json")

    def _lease_owner(self, task_id: str, output: str, canonical: Path) -> dict:
        return {"schema": "tmem.queue.output_lease.v1", "output": output, "output_realpath": str(canonical),
                "source_root": str(self.source_root), "run_root": str(self.run_root),
                "queue_id": self.manifest["queue_id"], "manifest_sha256": self.manifest_hash, "task_id": task_id}

    def _release_created_leases(self, created: list[tuple[Path, bytes]]) -> None:
        """Remove only leases this call created, and only if they still hold our exact bytes."""
        for lease, data in reversed(created):
            try:
                if _read_nofollow(lease) == data:
                    os.unlink(lease)
            except FileNotFoundError:
                pass

    def _acquire_output_leases(self, task: dict) -> tuple[list[dict] | None, list[tuple[Path, bytes]], str | None]:
        """All-or-nothing ownership of every declared output, in deterministic canonical order."""
        entries = []
        for output in task["outputs"]:
            path, canonical, lease = self._lease_location(output)
            entries.append((str(canonical), output, lease))
        if len({canonical for canonical, _, _ in entries}) != len(entries):
            return None, [], "OUTPUT_ALIAS: two declared outputs of this task resolve to the same file"
        entries.sort(key=lambda entry: entry[0])
        created, leases = [], []
        try:
            for canonical, output, lease in entries:
                owner = self._lease_owner(task["id"], output, Path(canonical))
                outcome = _create_lease(lease, owner)
                if outcome not in {"CREATED", "OURS"}:
                    self._release_created_leases(created)
                    return None, [], outcome
                data = _json_bytes(owner)
                if outcome == "CREATED":
                    created.append((lease, data))
                leases.append({"output": output, "output_realpath": canonical, "lease": str(lease),
                               "lease_sha256": hashlib.sha256(data).hexdigest(), "acquired": outcome})
        except BaseException:
            self._release_created_leases(created)
            raise
        return leases, created, None

    def _leases_intact(self, leases: list[dict]) -> list[str]:
        problems = []
        for item in leases:
            try:
                if hashlib.sha256(_read_nofollow(Path(item["lease"]))).hexdigest() != item["lease_sha256"]:
                    problems.append(f"OUTPUT_LEASE_CHANGED: {item['output']}")
            except OSError as exc:
                problems.append(f"OUTPUT_LEASE_LOST: {item['output']}: {exc}")
        return problems

    def _observe_outputs(self, task: dict) -> dict:
        observed = {}
        for output in task["outputs"]:
            try:
                path = _confined(self.source_root, output)
                if not os.path.lexists(path):
                    observed[output] = {"present": False}
                    continue
                identity = _output_identity(path)
                observed[output] = {"present": True, "regular_file": identity is not None, **(identity or {})}
            except (OSError, QueueError) as exc:
                observed[output] = {"present": None, "error": f"{type(exc).__name__}: {exc}"}
        return observed

    def _prepare_outputs(self, task: dict, number: int, record: dict, leases: list[dict]) -> tuple[dict | None, str | None]:
        """Require absent outputs before an attempt. Before a permitted retry, preserve only
        partial outputs proven to be the exact files observed when this run's failed attempt
        ended (absent before it, leased throughout, identical sha/size/device/inode now)."""
        prior_post = None
        if number > 1:
            try:
                prior_post = self._receipt(record["attempts"][-1]).get("post_attempt_outputs")
            except (OSError, KeyError, QueueError, ManifestError):
                prior_post = None
        run_tag = hashlib.sha256(str(self.run_root).encode()).hexdigest()[:12]
        prepared, moves = {}, []
        for item in leases:
            output = item["output"]
            path = _confined(self.source_root, output)
            preserved = Path(item["lease"]).parent / "partial" / f"{path.name}.{run_tag}.attempt-{number - 1:04d}"
            seen = (prior_post or {}).get(output) or {}
            if os.path.lexists(path):
                if number == 1 or not prior_post:
                    return None, (f"PREEXISTING_OUTPUT: {output} exists before attempt {number} and is not proven to "
                                  "belong to a failed attempt of this run; left untouched")
                if seen.get("present") is not True or seen.get("regular_file") is not True:
                    return None, f"PREEXISTING_OUTPUT: {output} appeared after the failed attempt ended; left untouched"
                identity = _output_identity(path)
                if identity is None or any(identity[key] != seen.get(key) for key in identity):
                    return None, f"OUTPUT_CHANGED_SINCE_FAILED_ATTEMPT: {output}; left untouched for operator review"
                moves.append((output, path, preserved, identity))
            elif number > 1 and seen.get("present") is True:
                identity = _output_identity(preserved) if os.path.lexists(preserved) else None
                if identity is None or any(identity[key] != seen.get(key) for key in ("sha256", "size")):
                    return None, f"PARTIAL_OUTPUT_UNACCOUNTED: {output} was present after the failed attempt but is neither in place nor preserved"
                prepared[output] = {"state": "preserved_from_attempt", "attempt": number - 1,
                                    "preserved_path": str(preserved), **identity}
            else:
                prepared[output] = {"state": "absent"}
        for output, path, preserved, identity in moves:
            try:
                preserved.parent.mkdir(exist_ok=True)
                if preserved.parent.is_symlink():
                    raise OSError("partial-output directory is a symlink")
                os.link(path, preserved)   # never overwrites; same directory tree, same device
                os.unlink(path)
            except OSError as exc:
                return None, f"PARTIAL_OUTPUT_PRESERVATION_FAILED: {output}: {exc}; nothing was copied or deleted"
            prepared[output] = {"state": "preserved_from_attempt", "attempt": number - 1,
                                "preserved_path": str(preserved), **identity}
        return prepared, None

    def run(self, task_id: str, execute: bool = False, admission: dict | None = None) -> dict:
        """Run one eligible attempt only when execute=True; return its task report."""
        if type(execute) is not bool:
            raise QueueError("execute must be an explicit boolean")
        if task_id not in self.tasks:
            raise QueueError(f"Unknown task: {task_id}")
        if not execute:
            result = dict(self.status()["tasks"][task_id], dry_run=True, executed=False)
            error = self._admission_error(self.tasks[task_id], admission)
            if error and result["status"] in {"READY", "NEEDS_APPROVAL"}:
                result.update(status="NEEDS_APPROVAL", reason=error)
            return result
        with self._lock():
            state = self._state()
            self._recover_interrupted(state)
            current = self.status()["tasks"][task_id]
            if current["status"] == "SUCCEEDED":
                return dict(current, dry_run=False, executed=False, reused=True)
            if current["status"] not in {"READY", "NEEDS_APPROVAL"} and not current["retry_eligible"]:
                return dict(current, dry_run=False, executed=False)
            task = self.tasks[task_id]
            error = self._admission_error(task, admission)
            if error:
                return dict(current, status="NEEDS_APPROVAL", reason=error, dry_run=False, executed=False)
            if not {"command", "acceptance_commands", "cwd", "outputs", "timeout_seconds"}.issubset(task):
                return dict(current, status="BLOCKED_SOURCE", reason="Admitted task lacks executable work definition", dry_run=False, executed=False)
            if task["kind"] in {"software", "fixture"} and not task["acceptance_commands"]:
                return dict(current, status="BLOCKED_SOURCE", reason="Software/fixture work lacks acceptance commands", dry_run=False, executed=False)
            record = state["tasks"][task_id]
            number = len(record["attempts"]) + 1
            if number > task.get("max_attempts", 1) or number > 2:
                return dict(current, reason="Attempt cap exhausted", dry_run=False, executed=False)
            allocated = min(task["timeout_seconds"], self.manifest["budget_seconds"] - state["consumed_seconds"])
            leases, created, prepared, blocked = [], [], None, None
            try:
                leases, created, blocked = self._acquire_output_leases(task)
                if not blocked:
                    prepared, blocked = self._prepare_outputs(task, number, record, leases)
            except (OSError, QueueError) as exc:
                blocked = f"OUTPUT_OWNERSHIP_UNVERIFIABLE: {type(exc).__name__}: {exc}"
            if blocked:
                self._release_created_leases(created)
                # No attempt is consumed and no command runs; existing files and other runs' leases are untouched.
                return dict(current, status="BLOCKED_SOURCE", reason=blocked, retry_eligible=False,
                            dry_run=False, executed=False)
            attempt_nonce = secrets.token_hex(16)
            attempt_dir = _confined(self.run_root, f"attempts/{task_id}/attempt-{number:04d}")
            attempt_dir.mkdir(parents=True, exist_ok=False)
            receipt = {"task_id": task_id, "attempt": number, "kind": task["kind"], "started_at": _now(),
                       "allocated_seconds": allocated, "directory": str(attempt_dir.relative_to(self.run_root)),
                       "manifest_sha256": self.manifest_hash, "inputs_sha256": self.input_hash,
                       "task_definition_sha256": task_definition_sha256(task), "commands": [], "output_sha256": {},
                       "attempt_nonce": attempt_nonce, "output_leases": leases, "pre_attempt_outputs": prepared}
            if admission is not None:
                receipt["admission_sha256"] = canonical_sha256(admission)
            record["attempts"].append(dict(receipt))
            record.update(status="RUNNING", reason="Explicit execution claimed")
            _atomic_json(self.state_path, state)
            started = time.monotonic()
            deadline = started + allocated
            status, failure_type, reason = "SUCCEEDED", None, "Command, acceptance and output checks passed"
            try:
                cwd = _confined(self.source_root, task["cwd"])
                commands = [task["command"]] + task["acceptance_commands"]

                def process_started(process):
                    identity = {"pid": process.pid, "identity": _process_identity(process.pid)}
                    receipt["process"] = identity
                    record["attempts"][-1]["process"] = identity
                    _atomic_json(self.state_path, state)

                for index, argv in enumerate(commands):
                    phase = "command" if index == 0 else f"acceptance-{index:02d}"
                    result = self._execute(argv, cwd, deadline, attempt_dir, phase, process_started,
                                           {"TMEM_QUEUE_ATTEMPT_NONCE": attempt_nonce})
                    receipt["commands"].append(result)
                    if result["timed_out"] or result["returncode"] != 0:
                        status = "FAILED"
                        failure_type = ("timeout" if result["timed_out"] else "exit") if index == 0 else "gate"
                        reason = f"{phase} {'timed out' if result['timed_out'] else 'exited ' + str(result['returncode'])}"
                        break
                if status == "SUCCEEDED":
                    receipt["output_identity"] = {}
                    for output in task["outputs"]:
                        path = _confined(self.source_root, output)
                        if path == self.manifest_path or path.is_relative_to(self.run_root):
                            raise QueueError("Output overlaps the manifest or durable run directory")
                        # Absent (or preserved aside) before this attempt and leased throughout:
                        # a regular file now present was produced during this attempt window.
                        identity = _output_identity(path, deadline)
                        if identity is None:
                            raise QueueError(f"Output is not a regular file: {output}")
                        receipt["output_identity"][output] = identity
                        receipt["output_sha256"][output] = identity["sha256"]
                    lease_problems = self._leases_intact(leases)
                    if lease_problems:
                        status, failure_type, reason = "FAILED", "gate", "; ".join(lease_problems)
                    elif time.monotonic() > deadline:
                        status, failure_type, reason = "FAILED", "gate", "Output verification exceeded reserved runtime"
                changed = self._binding_issues(state, deadline) if time.monotonic() < deadline else []
                if changed:
                    status, failure_type, reason = "FAILED", "gate", "Bindings changed during attempt: " + "; ".join(changed)
            except (KeyboardInterrupt, SystemExit):
                status, failure_type, reason = "STOPPED", "interrupted", "Execution interrupted; no automatic retry"
            except Exception as exc:
                status, failure_type, reason = "FAILED", "gate", f"Execution/output verification failed: {type(exc).__name__}: {exc}"
            receipt["post_attempt_outputs"] = self._observe_outputs(task)
            receipt.update(status=status, failure_type=failure_type, reason=reason, finished_at=_now(),
                           elapsed_seconds=time.monotonic() - started)
            self._finish(state, task_id, receipt, attempt_dir)
            return dict(self.status()["tasks"][task_id], dry_run=False, executed=True, reused=False)

    def _execute(self, argv: list, cwd: Path, deadline: float, directory: Path, phase: str,
                 on_start: Callable[[subprocess.Popen], None], extra_env: dict | None = None) -> dict:
        """Drain bounded durable logs synchronously; kill process groups on exit/timeout."""
        cap = self.manifest.get("max_log_bytes", 1024 * 1024)
        result = {"phase": phase, "argv": argv, "cwd": str(cwd), "returncode": None,
                  "timed_out": False, "stdout_bytes": 0, "stderr_bytes": 0,
                  "stdout_truncated": False, "stderr_truncated": False}
        paths = {name: directory / f"{phase}.{name}.log" for name in ("stdout", "stderr")}
        result.update({f"{name}_log": str(path.relative_to(self.run_root)) for name, path in paths.items()})
        handles = {name: path.open("xb") for name, path in paths.items()}
        process = None
        selector = selectors.DefaultSelector()

        def stop_group():
            if process is not None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        try:
            if time.monotonic() >= deadline:
                result["timed_out"] = True
                return result

            def arm_child_deadline():
                # POSIX interval timers survive exec. This primary-process guard
                # retains its deadline if the queue executor is abruptly killed.
                # Commands must not replace this guard; this is not an OS sandbox.
                signal.signal(signal.SIGALRM, signal.SIG_DFL)
                signal.setitimer(signal.ITIMER_REAL, max(.001, deadline - time.monotonic()))

            process = subprocess.Popen(argv, cwd=cwd, shell=False, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=True, close_fds=True,
                                       preexec_fn=arm_child_deadline,
                                       env={"PATH": os.defpath, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONHASHSEED": "0",
                                            **(extra_env or {})})
            on_start(process)
            for name in ("stdout", "stderr"):
                stream = getattr(process, name)
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, name)
            killed = False
            while selector.get_map() or process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 and not killed:
                    result["timed_out"] = True
                    stop_group()
                    killed = True
                if process.poll() is not None:
                    stop_group()  # A manifest command cannot leave descendants running.
                for key, _ in selector.select(max(0.0, min(0.05, remaining))):
                    data = os.read(key.fileobj.fileno(), 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    name = key.data
                    prior = result[f"{name}_bytes"]
                    result[f"{name}_bytes"] += len(data)
                    handles[name].write(data[:max(0, cap - prior)])
                    if prior + len(data) > cap:
                        result[f"{name}_truncated"] = True
            result["returncode"] = process.wait()
            if result["returncode"] == -signal.SIGALRM:
                result["timed_out"] = True
            return result
        finally:
            stop_group()
            if process is not None:
                process.wait()
                for name in ("stdout", "stderr"):
                    stream = getattr(process, name)
                    if stream is not None:
                        stream.close()
            selector.close()
            for handle in handles.values():
                handle.flush()
                os.fsync(handle.fileno())
                handle.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate, inspect, or explicitly execute a finite local durable queue")
    commands = parser.add_subparsers(dest="operation", required=True)
    validate = commands.add_parser("validate", help="Validate manifest declarations only; never execute")
    validate.add_argument("manifest")
    for name in ("status", "run"):
        command = commands.add_parser(name)
        command.add_argument("manifest")
        command.add_argument("run_root")
        if name == "run":
            command.add_argument("task_id")
            command.add_argument("--execute", action="store_true", help="Actually execute one eligible attempt; default is dry run")
            command.add_argument("--admission", help="Operator-approved hash-pinned admission JSON; cannot override blocked inputs")
    args = parser.parse_args(argv)
    try:
        if args.operation == "validate":
            manifest = load_manifest(args.manifest)
            report = {"valid": True, "queue_id": manifest["queue_id"], "tasks": len(manifest["tasks"]),
                      "manifest_sha256": _sha_file(Path(args.manifest)), "inputs_sha256": inputs_sha256(manifest), "executed": False}
        else:
            queue = Queue(args.manifest, args.run_root)
            if args.operation == "status":
                report = queue.status()
            else:
                admission = _read_json(Path(args.admission)) if args.admission else None
                report = queue.run(args.task_id, execute=args.execute, admission=admission)
        print(json.dumps(report, indent=2, sort_keys=True))
        if report.get("invalidated") or report.get("status") in {"FAILED", "STOPPED"}:
            return 1
        return 0
    except (ManifestError, QueueError, OSError) as exc:
        print(json.dumps({"error": str(exc), "executed": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
