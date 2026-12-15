"""Finite, reviewed Slurm plans for existing durable-queue tasks.

Preparation is metadata-only and submission defaults to a dry run. No daemon,
network listener, credential forwarding or automatic scientific retry is used.
An array element owns one dependency-connected component and a private Queue
ledger. All component allocations together stay within the manifest budget.
Run this on the target shared filesystem; paths are deliberately not rewritten.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any

from tools.durable_queue.queue import Queue, QueueError, load_manifest, canonical_sha256

_SCHEMA = "tmem.nih.batch.plan.v1"
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
_SOURCE_METADATA_SUFFIXES = {".py", ".json", ".toml", ".yaml", ".yml", ".txt", ".csv", ".lock", ".ini", ".md"}
_PROFILE_KEYS = {"partition", "cpus", "memory_mb", "walltime_seconds", "concurrency", "max_tasks", "max_cpu_seconds"}


class BatchError(ValueError):
    """The staged plan, review or execution evidence cannot be admitted."""


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _pairs(items: list) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise BatchError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _read(path: Path) -> dict:
    if path.stat().st_size > 8 * 1024 * 1024:
        raise BatchError("Metadata JSON exceeds 8 MiB")
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_pairs,
                       parse_constant=lambda value: (_ for _ in ()).throw(BatchError("Nonfinite JSON number")))
    if not isinstance(value, dict):
        raise BatchError("Expected metadata object")
    return value


def _bytes(value: dict) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _exclusive(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(_bytes(value))
        handle.flush()
        os.fsync(handle.fileno())


def _pin(path: str | Path) -> dict:
    path = Path(path).absolute()
    if not path.is_file():
        raise BatchError(f"Pinned file is unavailable: {path}")
    return {"path": str(path), "sha256": _sha(path)}


def _verify_pin(pin: dict) -> Path:
    if not isinstance(pin, dict) or set(pin) != {"path", "sha256"} or not isinstance(pin["sha256"], str) or not _SHA.fullmatch(pin["sha256"]):
        raise BatchError("Invalid file pin")
    path = Path(pin["path"])
    if not path.is_absolute() or not path.is_file() or _sha(path) != pin["sha256"]:
        raise BatchError(f"Pinned file changed or missing: {path}")
    return path


def _prerequisite(pin: dict) -> dict:
    value = _read(_verify_pin(pin))
    if value.get("status") not in {"PASS", "SUCCEEDED"} or value.get("exit_code") != 0:
        raise BatchError("Prerequisite needs an explicit PASS/SUCCEEDED receipt and exit_code 0")
    return value


def _profile(value: dict, task_count: int, component_count: int, task_seconds: float) -> None:
    if not isinstance(value, dict) or set(value) != _PROFILE_KEYS:
        raise BatchError("Explicit partition, CPU, memory, walltime, concurrency, task and CPU-time budgets required")
    if not isinstance(value["partition"], str) or not _TOKEN.fullmatch(value["partition"]):
        raise BatchError("Invalid explicit partition name")
    for name, low, high in [("cpus", 1, 64), ("memory_mb", 128, 262144), ("walltime_seconds", 60, 86400),
                            ("concurrency", 1, 4), ("max_tasks", 1, 1000), ("max_cpu_seconds", 60, 345600)]:
        if type(value[name]) is not int or not low <= value[name] <= high:
            raise BatchError(f"Invalid bounded resource field: {name}")
    if task_count > value["max_tasks"]:
        raise BatchError("Task cap exceeded")
    if component_count * ((value["walltime_seconds"] + 59) // 60 * 60) * value["cpus"] + 300 > value["max_cpu_seconds"]:
        raise BatchError("Worst-case scheduler CPU allocation exceeds the reviewed total")


def _components(tasks: list[dict]) -> list[list[str]]:
    by_id = {task["id"]: task for task in tasks}
    neighbors = {name: set(task["dependencies"]) for name, task in by_id.items()}
    for name, task in by_id.items():
        for dep in task["dependencies"]:
            neighbors[dep].add(name)
    result, seen = [], set()
    for start in sorted(by_id):
        if start in seen:
            continue
        pending, members = [start], set()
        while pending:
            name = pending.pop()
            if name in members:
                continue
            members.add(name)
            pending.extend(neighbors[name] - members)
        seen |= members
        ordered = []
        while members:
            ready = sorted(name for name in members if not (set(by_id[name]["dependencies"]) & members))
            if not ready:
                raise BatchError("Dependency cycle")
            ordered.extend(ready)
            members -= set(ready)
        result.append(ordered)
    return result


def _git_revision(root: Path) -> str:
    completed = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
    dirty = subprocess.run(["git", "-C", str(root), "diff", "--quiet", "HEAD", "--"], capture_output=True, timeout=10)
    if completed.returncode or dirty.returncode or not re.fullmatch(r"[a-f0-9]{40}", completed.stdout.strip()):
        raise BatchError("Source needs an available, clean tracked Git revision")
    return completed.stdout.strip()


def prepare(manifest_path: str | Path, root: str | Path, profile: dict, *, python: str | Path = sys.executable,
            prerequisite_paths: list[str | Path] | None = None, admissions: dict[str, str | Path] | None = None) -> dict:
    """Stage an immutable metadata plan; never submit or read authentic image pixels."""
    manifest_path, root = Path(manifest_path).resolve(), Path(root).absolute()
    if root.resolve() != root:
        raise BatchError("Batch root must be canonical without symlink aliases")
    manifest = load_manifest(manifest_path)
    source = Path(manifest["source_root"])
    if not source.is_absolute():
        source = manifest_path.parent / source
    source = source.resolve()
    revision = _git_revision(source)
    if manifest.get("source_revision") != revision:
        raise BatchError("Manifest must name the exact current source_revision")
    for item in manifest["inputs"]:
        path = (source / item["path"]).resolve()
        if not path.is_relative_to(source) or path.suffix.lower() not in _SOURCE_METADATA_SUFFIXES or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            raise BatchError("Batch preparation accepts only bounded source/config/receipt metadata inputs, not raw images or bulk tables")
        if _sha(path) != item["sha256"]:
            raise BatchError("Declared source/config/receipt input hash does not match")
    components = _components(manifest["tasks"])
    by_id = {task["id"]: task for task in manifest["tasks"]}
    total_seconds = sum(float(task.get("timeout_seconds", 0)) for task in manifest["tasks"])
    if total_seconds > manifest["budget_seconds"]:
        raise BatchError("Sum of task deadlines exceeds the single reviewed manifest budget")
    _profile(profile, len(by_id), len(components), total_seconds)
    for group in components:
        if sum(float(by_id[name].get("timeout_seconds", 0)) for name in group) + 30 > profile["walltime_seconds"]:
            raise BatchError("A dependency component exceeds its scheduler walltime including 30-second reporting reserve")
    prerequisites = [_pin(path) for path in (prerequisite_paths or [])]
    for pin in prerequisites:
        _prerequisite(pin)
    admitted = {}
    for task_id, path in (admissions or {}).items():
        if task_id not in by_id:
            raise BatchError("Unknown admission task")
        admitted[task_id] = _pin(path)
    code_root = Path(__file__).resolve().parents[2]
    modules = [Path(__file__).resolve(), Path(__file__).with_name("queue.py").resolve(),
               Path(__file__).with_name("__init__.py").resolve()]
    tools_init = code_root / "tools" / "__init__.py"
    if tools_init.exists():
        modules.append(tools_init)
    code_pins = [_pin(path) for path in modules]
    python_pin = _pin(python)
    if not os.access(python_pin["path"], os.X_OK):
        raise BatchError("Pinned Python is not executable")
    for task in manifest["tasks"]:
        if task["kind"] == "scientific" or "authorization_sha256" in task or task["state"] == "NEEDS_APPROVAL":
            if task["id"] not in admitted:
                raise BatchError("Scientific or approval-gated tasks need a pre-reviewed pinned admission before staging")
    scripts = {}
    for phase in ("worker", "collect"):
        argv = [python_pin["path"], "-m", "tools.durable_queue.nih_batch", phase, str(root / "PLAN.json")]
        command = shlex.join(argv)
        if phase == "worker":
            command += ' "${SLURM_ARRAY_TASK_ID:?Missing array index}"'
        scripts[phase] = f"#!/bin/bash\nset -euo pipefail\numask 077\ncd {shlex.quote(str(code_root))}\nexec {command}\n"
    script_pins = [{"path": str(root / (phase + ".sbatch")), "sha256": hashlib.sha256(content.encode()).hexdigest()}
                   for phase, content in scripts.items()]
    plan = {"schema": _SCHEMA, "root": str(root), "manifest": _pin(manifest_path), "source_root": str(source),
            "source_revision": revision, "code_root": str(code_root), "code_pins": code_pins, "python": python_pin,
            "profile": profile, "components": components, "task_count": len(by_id), "task_budget_seconds": total_seconds,
            "manifest_budget_seconds": manifest["budget_seconds"], "prerequisites": prerequisites, "script_pins": script_pins,
            "admissions": admitted, "automatic_retries": 0, "mac_dependency": False,
            "scientific_acceptance": "Existing pinned task admission plus its acceptance commands; no new scientific authority"}
    # Admission semantics are checked by the queue, not trusted from a self-reported approved flag.
    for task_id, pin in admitted.items():
        admission = _read(_verify_pin(pin))
        probe = Queue(manifest_path, root / "preparation_probe")
        result = probe.run(task_id, admission=admission)
        error = probe._admission_error(by_id[task_id], admission)
        if error:
            raise BatchError(f"Admission rejected: {error}")
    root.mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(exist_ok=True)
    (root / "workers").mkdir(exist_ok=True)
    content = _bytes(plan)
    plan_path = root / "PLAN.json"
    if plan_path.exists():
        if plan_path.read_bytes() != content:
            raise BatchError("Changed staged plan preserved; use a new batch root")
    else:
        with plan_path.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    for phase, script in scripts.items():
        target = root / f"{phase}.sbatch"
        if target.exists() and target.read_text() != script:
            raise BatchError("Changed batch script preserved")
        if not target.exists():
            target.write_text(script)
            target.chmod(0o700)
    return {"status": "STAGED_NOT_SUBMITTED", "plan_path": str(plan_path), "plan_sha256": _sha(plan_path),
            "components": len(components), "task_count": len(by_id), "automatic_retries": 0}


def _read_plan(path: Path) -> dict:
    """Parse a plan and its root binding without trusting any destination it names."""
    plan = _read(path)
    if plan.get("schema") != _SCHEMA or Path(plan.get("root", "")) != path.parent:
        raise BatchError("Plan/root binding differs")
    return plan


def _verify_plan_bindings(plan: dict) -> None:
    _verify_pin(plan["manifest"])
    _verify_pin(plan["python"])
    for pin in plan["code_pins"] + plan["script_pins"]:
        _verify_pin(pin)
    for pin in plan["prerequisites"]:
        _prerequisite(pin)
    for pin in plan["admissions"].values():
        _verify_pin(pin)
    if _git_revision(Path(plan["source_root"])) != plan["source_revision"]:
        raise BatchError("Source revision or tracked files changed")
    manifest = load_manifest(plan["manifest"]["path"])
    if _components(manifest["tasks"]) != plan["components"]:
        raise BatchError("Component membership changed")
    _profile(plan["profile"], plan["task_count"], len(plan["components"]), plan["task_budget_seconds"])


def _load_plan(path: str | Path) -> tuple[Path, dict]:
    path = Path(path).resolve()
    plan = _read_plan(path)
    _verify_plan_bindings(plan)
    return path.parent, plan


def _review(plan_path: Path, review_path: str | Path, approved_review_sha256: str) -> dict:
    review_path = Path(review_path)
    if not _SHA.fullmatch(approved_review_sha256) or _sha(review_path) != approved_review_sha256:
        raise BatchError("Operator-pinned review hash differs")
    review = _read(review_path)
    fields = {"schema", "plan_sha256", "approved", "approved_by", "approval_reference"}
    if set(review) != fields or review["schema"] != "tmem.nih.batch.review.v1" or review["approved"] is not True:
        raise BatchError("Explicit operator batch review required")
    if review["plan_sha256"] != _sha(plan_path) or any(not isinstance(review[key], str) or not review[key].strip() for key in ("approved_by", "approval_reference")):
        raise BatchError("Review does not bind the exact plan or responsible approval")
    return review


def _admitted_plan(root: Path) -> dict:
    path = root / "PLAN_ADMISSION.json"
    if not path.is_file():
        raise BatchError("Worker/collector requires the operator-reviewed plan admission recorded before submission")
    value = _read(path)
    if set(value) != {"schema", "plan_sha256", "review"} or value["schema"] != "tmem.nih.plan.admission.v1":
        raise BatchError("Malformed reviewed-plan admission")
    if value["plan_sha256"] != _sha(root / "PLAN.json"):
        raise BatchError("Plan changed after operator admission")
    review_path = _verify_pin(value["review"])
    _review(root / "PLAN.json", review_path, value["review"]["sha256"])
    return value


SBATCH_TIMEOUT_SECONDS = 30
SCHEDULER_QUERY_TIMEOUT_SECONDS = 30
MAX_RECONCILIATION_QUERIES_ROUNDS = 2
RECONCILE_MIN_AGE_SECONDS = 300
MATCH_WINDOW_BEFORE_SECONDS = 120
MATCH_WINDOW_AFTER_SECONDS = 900


def _user() -> str:
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name
    except (ImportError, KeyError):
        import getpass
        return getpass.getuser()


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _job_names(plan_sha256: str) -> dict:
    return {"worker": f"tmemq-{plan_sha256[:12]}-worker", "collect": f"tmemq-{plan_sha256[:12]}-collect"}


def _submission_meta(plan: dict, plan_sha256: str, review_sha256: str, phase: str) -> dict:
    return {"phase": phase, "plan_sha256": plan_sha256, "review_sha256": review_sha256, "user": _user(),
            "workdir": plan["code_root"], "script": str(Path(plan["root"]) / f"{'worker' if phase == 'worker' else 'collect'}.sbatch"),
            "job_name": _job_names(plan_sha256)["worker" if phase == "worker" else "collect"],
            "comment": "tmem:" + plan_sha256}


def _call_sbatch(command: list[str], intent_path: Path, meta: dict | None = None) -> dict:
    # Intent is never deleted, including timeout/ambiguous responses: reconcile, never repeat.
    _exclusive(intent_path, {"schema": "tmem.nih.submission.intent.v1", "created_at": _utc(), "argv": command,
                             **({"binding": meta} if meta else {})})
    completed = subprocess.run(command, capture_output=True, text=True, timeout=SBATCH_TIMEOUT_SECONDS,
                               stdin=subprocess.DEVNULL)
    stdout, stderr = completed.stdout[-8192:], completed.stderr[-8192:]
    result = {"returncode": completed.returncode, "stdout": stdout, "stderr": stderr}
    value = completed.stdout.strip().split(";")[0]
    if completed.returncode or not re.fullmatch(r"[0-9]+", value):
        _exclusive(intent_path.with_name(intent_path.stem + "_FAILED.json"), result)
        raise BatchError("sbatch failed or returned ambiguous job identity; preserve intent and reconcile, do not repeat")
    result["job_id"] = value
    _exclusive(intent_path.with_name(intent_path.stem + "_RESULT.json"), result)
    return result


def _base_sbatch(plan: dict, plan_sha256: str, sbatch: str, phase: str) -> list[str]:
    profile = plan["profile"]
    names = _job_names(plan_sha256)
    if phase == "worker":
        resources = ["--cpus-per-task=" + str(profile["cpus"]), "--mem=" + str(profile["memory_mb"]) + "M",
                     "--time=" + str((profile["walltime_seconds"] + 59) // 60)]
    else:
        resources = ["--cpus-per-task=1", "--mem=512M", "--time=5"]
    return [sbatch, "--parsable", "--chdir=" + plan["code_root"], "--partition=" + profile["partition"], *resources,
            "--export=NONE", "--job-name=" + names[phase], "--comment=tmem:" + plan_sha256]


def _collector_argv(plan: dict, plan_sha256: str, sbatch: str, array_job_id: str) -> list[str]:
    root = Path(plan["root"])
    return _base_sbatch(plan, plan_sha256, sbatch, "collect") + [
        "--dependency=afterany:" + array_job_id, "--output=" + str(root / "logs/collect-%j.out"),
        "--error=" + str(root / "logs/collect-%j.err"), str(root / "collect.sbatch")]


@contextmanager
def _submit_lock(root: Path):
    lock = os.open(root / ".submit.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BatchError("Another submitter holds the plan lock") from exc
        yield
    finally:
        os.close(lock)


def submit(plan_path: str | Path, review_path: str | Path, approved_review_sha256: str, *, execute: bool = False,
           sbatch: str = "sbatch") -> dict:
    """Submit once explicitly; an uncertain prior intent is a hard reconciliation stop."""
    root, plan = _load_plan(plan_path)
    plan_path = root / "PLAN.json"
    _review(plan_path, review_path, approved_review_sha256)
    plan_sha = _sha(plan_path)
    profile = plan["profile"]
    array = _base_sbatch(plan, plan_sha, sbatch, "worker") + [
        f"--array=0-{len(plan['components']) - 1}%{profile['concurrency']}",
        "--output=" + str(root / "logs/%A_%a.out"), "--error=" + str(root / "logs/%A_%a.err"), str(root / "worker.sbatch")]
    if not execute:
        return {"status": "DRY_RUN", "array_argv": array, "collector_dependency": "afterany:<actual_array_job_id>", "submitted": False}
    with _submit_lock(root):
        plan_admission = {"schema": "tmem.nih.plan.admission.v1", "plan_sha256": plan_sha, "review": _pin(review_path)}
        admission_path = root / "PLAN_ADMISSION.json"
        if admission_path.exists():
            if _read(admission_path) != plan_admission:
                raise BatchError("Existing reviewed-plan admission differs; preserve this run")
            _admitted_plan(root)
        else:
            _exclusive(admission_path, plan_admission)
        receipt = root / "SUBMISSION.json"
        if receipt.exists():
            value = _read(receipt)
            if value["plan_sha256"] != plan_sha:
                raise BatchError("Existing submission has a different plan")
            return dict(value, reused=True)
        if any((root / name).exists() for name in ("ARRAY_INTENT.json", "COLLECTOR_INTENT.json", "COLLECTOR_RECOVERY_INTENT.json")):
            raise BatchError("Prior submission intent requires scheduler reconciliation; no blind resubmission")
        array_result = _call_sbatch(array, root / "ARRAY_INTENT.json",
                                    _submission_meta(plan, plan_sha, approved_review_sha256, "worker"))
        collected = _call_sbatch(_collector_argv(plan, plan_sha, sbatch, array_result["job_id"]), root / "COLLECTOR_INTENT.json",
                                 _submission_meta(plan, plan_sha, approved_review_sha256, "collect"))
        value = {"schema": "tmem.nih.submission.v1", "status": "SUBMITTED_NOT_COMPLETED", "plan_sha256": plan_sha,
                 "array_job_id": array_result["job_id"], "collector_job_id": collected["job_id"],
                 "collector_dependency": "afterany:" + array_result["job_id"], "mac_dependency": False,
                 "review_sha256": approved_review_sha256}
        _exclusive(receipt, value)
        return value


# ---- Read-only reconciliation of uncertain submissions ----------------------------------

def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)   # naive scheduler times are local wall-clock times


def _scheduler_time(moment: datetime) -> str:
    return moment.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def _query(argv: list[str]) -> dict:
    record = {"argv": argv}
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=SCHEDULER_QUERY_TIMEOUT_SECONDS,
                                   stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        record.update(available=False, error=f"{type(exc).__name__}: {exc}")
        return record
    record.update(returncode=completed.returncode, stdout_sha256=hashlib.sha256(completed.stdout.encode()).hexdigest(),
                  stderr=completed.stderr[-2048:], available=completed.returncode == 0)
    record["rows"] = [line.split("|") for line in completed.stdout.splitlines() if line.strip()] if record["available"] else []
    return record


def _intent(root: Path, name: str) -> dict | None:
    path = root / f"{name}.json"
    if not path.exists():
        return None
    value = _read(path)
    argv = value.get("argv", [])
    binding = value.get("binding") or {}
    option = lambda key: next((arg.split("=", 1)[1] for arg in argv if isinstance(arg, str) and arg.startswith(key + "=")), None)
    script = argv[-1] if argv else ""
    created = _parse_time(str(value.get("created_at", "")))
    result_path, failed_path = root / f"{name}_RESULT.json", root / f"{name}_FAILED.json"
    return {"name": name, "created_at": created, "argv_sha256": canonical_sha256(argv),
            "job_name": binding.get("job_name") or option("--job-name") or Path(script).name,
            "workdir": binding.get("workdir") or option("--chdir"), "user": binding.get("user"),
            "comment": binding.get("comment") or option("--comment"), "plan_sha256": binding.get("plan_sha256"),
            "recorded_job_id": _read(result_path).get("job_id") if result_path.exists() else None,
            "explicitly_rejected": failed_path.exists() and _read(failed_path).get("returncode", 0) != 0,
            "has_result": result_path.exists()}


def _rows(query: dict, kind: str) -> list[dict]:
    rows = []
    for fields in query.get("rows", []):
        if len(fields) < 7:
            continue
        if kind == "squeue":   # %F|%j|%u|%Z|%V|%k|%T
            job, name, user, workdir, submitted, comment, state = fields[:7]
        else:                  # JobID|JobName|User|WorkDir|Submit|Comment|State
            job, name, user, workdir, submitted, comment, state = fields[:7]
            job = job.split("_", 1)[0].split(".", 1)[0]
        rows.append({"job_id": job.strip(), "name": name.strip(), "user": user.strip(),
                     "workdir": workdir.strip().rstrip("/"), "submitted": _parse_time(submitted),
                     "comment": comment.strip(), "state": state.strip(), "source": kind})
    return rows


def _match(intent: dict, rows: list[dict], user: str) -> tuple[set, list[str]]:
    """Return matching job IDs and conflicts. A job name alone is never sufficient."""
    matched, conflicts = set(), []
    low = intent["created_at"].timestamp() - MATCH_WINDOW_BEFORE_SECONDS
    high = intent["created_at"].timestamp() + MATCH_WINDOW_AFTER_SECONDS
    expected_workdir = (intent["workdir"] or "").rstrip("/")
    for row in rows:
        if row["name"] != intent["job_name"] or row["user"] != (intent["user"] or user):
            continue
        if row["submitted"] is None or not low <= row["submitted"].timestamp() <= high:
            continue
        if row["workdir"] != expected_workdir:
            conflicts.append(f"{intent['name']}: job {row['job_id']} has the expected name/user/time but workdir {row['workdir']!r}")
            continue
        if row["comment"] and intent["comment"] and row["comment"] != intent["comment"]:
            conflicts.append(f"{intent['name']}: job {row['job_id']} carries a different plan comment")
            continue
        matched.add(row["job_id"])
    if intent["recorded_job_id"] and matched and matched != {intent["recorded_job_id"]}:
        conflicts.append(f"{intent['name']}: scheduler evidence {sorted(matched)} differs from recorded job {intent['recorded_job_id']}")
    return matched, conflicts


def reconcile(plan_path: str | Path, *, squeue: str = "squeue", sacct: str = "sacct",
              min_age_seconds: float = RECONCILE_MIN_AGE_SECONDS) -> dict:
    """Read-only: at most one live (squeue) and one historical (sacct) query per attempt.

    Never submits. Unresolved outcomes are explicit. Writes one RECONCILIATION-<n>.json.
    """
    supplied = Path(plan_path).absolute()
    root = supplied.parent
    with _submit_lock(root):
        prior = sorted(root.glob("RECONCILIATION-*.json"))
        queried = [p for p in prior if _read(p).get("scheduler_queries", 0) > 0]
        record = {"schema": "tmem.nih.reconciliation.v1", "created_at": _utc(), "scheduler_queries": 0,
                  "permits_collector_submission": False, "automatic_resubmission": False}
        try:
            root_, plan = _load_plan(supplied)
            _admitted_plan(root)
            plan_sha = _sha(root / "PLAN.json")
            record["plan_sha256"] = plan_sha
        except (BatchError, QueueError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            record.update(outcome="UNRESOLVED_PLAN_OR_REVIEW_UNTRUSTED", reason=f"{type(exc).__name__}: {exc}")
            return _write_reconciliation(root, prior, record)
        intents = {name: _intent(root, name) for name in ("ARRAY_INTENT", "COLLECTOR_INTENT", "COLLECTOR_RECOVERY_INTENT")}
        intents = {name: value for name, value in intents.items() if value is not None}
        if (root / "SUBMISSION.json").exists() or "ARRAY_INTENT" not in intents:
            record.update(outcome="NOTHING_TO_RECONCILE",
                          reason="SUBMISSION.json already records the submission" if (root / "SUBMISSION.json").exists()
                          else "No submission intent exists")
            return _write_reconciliation(root, prior, record)
        if any(value["created_at"] is None for value in intents.values()):
            record.update(outcome="UNRESOLVED_CONFLICTING", reason="An intent lacks a valid creation time")
            return _write_reconciliation(root, prior, record)
        for value in intents.values():
            if value["plan_sha256"] not in (None, plan_sha):
                record.update(outcome="UNRESOLVED_CONFLICTING", reason=f"{value['name']} binds a different plan")
                return _write_reconciliation(root, prior, record)
        age = datetime.now(timezone.utc).timestamp() - max(v["created_at"].timestamp() for v in intents.values())
        if age < min_age_seconds:
            record.update(outcome="UNRESOLVED_TOO_EARLY",
                          reason=f"Newest intent is {age:.0f}s old; accounting may lag. Wait at least {min_age_seconds:.0f}s.")
            return _write_reconciliation(root, prior, record)
        if len(queried) >= MAX_RECONCILIATION_QUERIES_ROUNDS:
            raise BatchError("Reconciliation bound reached; escalate to the scheduler operator, do not repeat")
        user = _user()
        names = sorted({value["job_name"] for value in intents.values()})
        start = min(v["created_at"] for v in intents.values()).timestamp() - MATCH_WINDOW_BEFORE_SECONDS
        end = max(v["created_at"] for v in intents.values()).timestamp() + MATCH_WINDOW_AFTER_SECONDS
        live = _query([squeue, "-h", "-u", user, "-n", ",".join(names), "-o", "%F|%j|%u|%Z|%V|%k|%T"])
        history = _query([sacct, "-X", "-P", "-n", "-u", user, "--name=" + ",".join(names),
                          "-S", _scheduler_time(datetime.fromtimestamp(start, timezone.utc)),
                          "-E", _scheduler_time(datetime.fromtimestamp(end, timezone.utc)),
                          "--format=JobID,JobName,User,WorkDir,Submit,Comment,State"])
        record["scheduler_queries"] = 2
        record["queries"] = [{k: v for k, v in q.items() if k != "rows"} | {"row_count": len(q.get("rows", []))}
                             for q in (live, history)]
        if not live.get("available") or not history.get("available"):
            record.update(outcome="UNRESOLVED_SCHEDULER_UNAVAILABLE",
                          reason="Live or historical accounting was unavailable; no conclusion drawn")
            return _write_reconciliation(root, prior, record)
        rows = _rows(live, "squeue") + _rows(history, "sacct")
        evidence, conflicts = {}, []
        for name, value in intents.items():
            matched, found = _match(value, rows, user)
            evidence[name] = sorted(matched)
            conflicts += found
        record["matches"] = evidence
        array_ids = set(evidence["ARRAY_INTENT"])
        collector_ids = set(evidence.get("COLLECTOR_INTENT", [])) | set(evidence.get("COLLECTOR_RECOVERY_INTENT", []))
        if conflicts:
            record.update(outcome="UNRESOLVED_CONFLICTING", conflicts=conflicts)
        elif len(array_ids) != 1:
            record.update(outcome="UNRESOLVED_ZERO_MATCHES" if not array_ids else "UNRESOLVED_MULTIPLE_MATCHES",
                          reason="Exactly one original array could not be established from the bound evidence")
        elif len(collector_ids) > 1:
            record.update(outcome="UNRESOLVED_MULTIPLE_MATCHES", array_job_id=next(iter(array_ids)),
                          reason="More than one collector matches")
        elif len(collector_ids) == 1:
            record.update(outcome="RESOLVED_SUBMITTED", array_job_id=next(iter(array_ids)),
                          collector_job_id=next(iter(collector_ids)))
            submission = root / "SUBMISSION.json"
            if not submission.exists():
                _exclusive(submission, {"schema": "tmem.nih.submission.v1", "status": "SUBMITTED_RECONCILED",
                                        "plan_sha256": plan_sha, "array_job_id": record["array_job_id"],
                                        "collector_job_id": record["collector_job_id"],
                                        "collector_dependency": "afterany:" + record["array_job_id"],
                                        "reconciled": True, "mac_dependency": False})
        else:
            uncertain = [name for name in ("COLLECTOR_INTENT", "COLLECTOR_RECOVERY_INTENT")
                         if name in intents and not intents[name]["explicitly_rejected"]]
            if uncertain:
                record.update(outcome="UNRESOLVED_COLLECTOR_UNCERTAIN", array_job_id=next(iter(array_ids)),
                              reason=f"{uncertain} has no explicit rejection; zero matches are not proof of absence")
            else:
                record.update(outcome="ARRAY_ESTABLISHED_COLLECTOR_ABSENT", array_job_id=next(iter(array_ids)),
                              permits_collector_submission="COLLECTOR_RECOVERY_INTENT" not in intents)
        return _write_reconciliation(root, prior, record)


def _write_reconciliation(root: Path, prior: list, record: dict) -> dict:
    path = root / f"RECONCILIATION-{len(prior) + 1:04d}.json"
    _exclusive(path, record)
    return dict(record, path=str(path))


def submit_collector(plan_path: str | Path, review_path: str | Path, approved_review_sha256: str, *,
                     execute: bool = False, sbatch: str = "sbatch") -> dict:
    """Explicit one-time collector submission after reconciliation established exactly one array."""
    root, plan = _load_plan(plan_path)
    plan_path = root / "PLAN.json"
    _review(plan_path, review_path, approved_review_sha256)
    _admitted_plan(root)
    plan_sha = _sha(plan_path)
    with _submit_lock(root):
        if (root / "SUBMISSION.json").exists():
            raise BatchError("Submission already recorded; no collector submission is needed")
        if (root / "COLLECTOR_RECOVERY_INTENT.json").exists():
            raise BatchError("The one-time collector submission was already attempted; reconcile it, do not repeat")
        records = sorted(root.glob("RECONCILIATION-*.json"))
        latest = _read(records[-1]) if records else {}
        if (latest.get("outcome") != "ARRAY_ESTABLISHED_COLLECTOR_ABSENT" or latest.get("permits_collector_submission") is not True
                or latest.get("plan_sha256") != plan_sha or not re.fullmatch(r"[0-9]+", str(latest.get("array_job_id", "")))):
            raise BatchError("Latest reconciliation does not establish exactly one array with an absent collector")
        array_intent = _intent(root, "ARRAY_INTENT")
        if array_intent and array_intent["recorded_job_id"] not in (None, latest["array_job_id"]):
            raise BatchError("Reconciled array differs from the recorded submission result")
        argv = _collector_argv(plan, plan_sha, sbatch, latest["array_job_id"])
        if not execute:
            return {"status": "DRY_RUN", "collector_argv": argv, "submitted": False, "reconciliation": records[-1].name}
        result = _call_sbatch(argv, root / "COLLECTOR_RECOVERY_INTENT.json",
                              dict(_submission_meta(plan, plan_sha, approved_review_sha256, "collect"),
                                   reconciliation=records[-1].name))
        value = {"schema": "tmem.nih.submission.v1", "status": "SUBMITTED_RECONCILED", "plan_sha256": plan_sha,
                 "array_job_id": latest["array_job_id"], "collector_job_id": result["job_id"],
                 "collector_dependency": "afterany:" + latest["array_job_id"], "reconciliation": records[-1].name,
                 "reconciled": True, "mac_dependency": False, "review_sha256": approved_review_sha256}
        _exclusive(root / "SUBMISSION.json", value)
        return value


def worker(plan_path: str | Path, index: int) -> dict:
    """Run each task at most once in this component; no retries are automatic."""
    root, plan = _load_plan(plan_path)
    _admitted_plan(root)
    if type(index) is not int or not 0 <= index < len(plan["components"]):
        raise BatchError("Invalid array component")
    output = root / "workers" / f"component-{index:04d}.json"
    queue = Queue(plan["manifest"]["path"], root / "queue_runs" / f"component-{index:04d}")
    if output.exists():
        value = _read(output)
        current = queue.status()
        if value.get("plan_sha256") != _sha(root / "PLAN.json") or current["invalidated"] or any(
            current["tasks"][task]["status"] != value["tasks"][task]["status"] for task in plan["components"][index]
        ):
            raise BatchError("Prior worker receipt or successful output binding differs")
        return dict(value, reused=True)
    results = {}
    for task_id in plan["components"][index]:
        current = queue.status()["tasks"][task_id]
        if current["attempts"] and current["status"] != "SUCCEEDED":
            # A Slurm restart can arrive after Queue persisted an attempt but before
            # this component wrote its receipt. Never spend a second attempt here,
            # even when the underlying software manifest permits an explicit retry.
            results[task_id] = dict(current, executed=False, dry_run=False,
                                    retry_eligible=False, batch_resume_stop=True,
                                    reason=current.get("reason", "") + "; Prior attempt preserved; no automatic batch retry")
            continue
        admission = _read(_verify_pin(plan["admissions"][task_id])) if task_id in plan["admissions"] else None
        results[task_id] = queue.run(task_id, execute=True, admission=admission)
    value = {"schema": "tmem.nih.worker.v1", "plan_sha256": _sha(root / "PLAN.json"), "component": index,
             "status": "PASS" if all(item["status"] == "SUCCEEDED" for item in results.values()) else "FAIL",
             "tasks": results, "queue_run_root": str(queue.run_root), "automatic_retries": 0}
    _exclusive(output, value)
    return value


def _failure_name() -> str:
    job = os.environ.get("SLURM_JOB_ID")
    if job and re.fullmatch(r"[0-9]+", job):
        return f"COLLECTION_FAILURE-{job}.json"
    return f"COLLECTION_FAILURE-manual-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-{os.urandom(4).hex()}.json"


def _record_collection_failure(report_dir: Path, value: dict) -> dict:
    """Exclusive failure receipt beside the launcher-supplied plan path; stderr if unwritable."""
    try:
        target = report_dir / _failure_name()
        _exclusive(target, value)
        return dict(value, receipt=str(target))
    except OSError as exc:
        print(json.dumps(dict(value, receipt_write_error=str(exc)), sort_keys=True), file=sys.stderr)
        return dict(value, receipt=None)


def collect(plan_path: str | Path) -> dict:
    """Account for every task, even if Slurm skipped, killed or failed an array member.

    The reporting directory is the parent of the plan path supplied by the reviewed
    collect.sbatch launcher. It is fixed before the plan is parsed, and no field of a
    changed or untrusted plan can redirect it. Validation failures still produce an
    honest UNTRUSTED receipt; they never yield PASS or permission to proceed.
    """
    supplied = Path(plan_path).absolute()
    report_dir = supplied.parent
    failure = {"schema": "tmem.nih.collection.failure.v1", "status": "UNTRUSTED", "plan_path_supplied": str(supplied),
               "permission_to_proceed": False, "automatic_retry": False, "scientific_accuracy_claim": False,
               "mac_dependency": False, "slurm_job_id": os.environ.get("SLURM_JOB_ID")}

    def admitted_sha():
        try:
            return _read(report_dir / "PLAN_ADMISSION.json").get("plan_sha256")
        except (OSError, ValueError, BatchError):
            return None

    def observed_sha():
        try:
            return _sha(supplied) if supplied.is_file() and not supplied.is_symlink() else None
        except OSError:
            return None

    def fail(stage: str, reason: str, roster: list | None):
        workers = sorted(p.name for p in (report_dir / "workers").glob("*.json")) if (report_dir / "workers").is_dir() else []
        prior = sorted(p.name for p in report_dir.glob("COLLECTION*.json"))
        tasks = [{"task_id": task_id, "status": "UNVERIFIED", "reason": stage} for task_id in roster] if roster else []
        value = dict(failure, failed_stage=stage, reason=reason[:4096], observed_plan_sha256=observed_sha(),
                     admitted_plan_sha256=admitted_sha(), roster_trusted=roster is not None,
                     task_count=len(roster) if roster is not None else None,
                     denominator=len(roster) if roster is not None else "UNAVAILABLE",
                     completed="UNVERIFIED", tasks=tasks, worker_receipts_present=workers,
                     existing_receipts_preserved=prior,
                     unaccounted=("Every task of the admitted plan: completion could not be verified safely"
                                  if roster is not None else
                                  "The task roster and its size: the plan could not be trusted, so no roster or denominator is reported"))
        return _record_collection_failure(report_dir, value)

    # 1. Plan identity: parse only after the reporting location is fixed.
    try:
        if supplied.is_symlink():
            raise BatchError("Launcher-supplied plan path is a symlink")
        plan = _read_plan(supplied.resolve())
        if Path(plan["root"]) != report_dir:
            raise BatchError("Plan root differs from the launcher-supplied location")
    except (BatchError, OSError, ValueError, KeyError, TypeError) as exc:
        return fail("UNTRUSTED_PLAN", f"{type(exc).__name__}: {exc}", None)
    # 2. Review/admission: the roster is trusted only for the exact admitted plan bytes.
    try:
        _admitted_plan(report_dir)
        roster = [task for group in plan["components"] for task in group]
    except (BatchError, OSError, ValueError, KeyError, TypeError) as exc:
        return fail("UNTRUSTED_REVIEW", f"{type(exc).__name__}: {exc}", None)
    # 3. Source/runtime/prerequisite bindings.
    try:
        _verify_plan_bindings(plan)
    except (BatchError, QueueError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return fail("UNTRUSTED_BINDINGS", f"{type(exc).__name__}: {exc}", roster)
    # 4. Worker evidence, task by task.
    root, plan_sha = report_dir, _sha(report_dir / "PLAN.json")
    rows = []
    for index, task_ids in enumerate(plan["components"]):
        path = root / "workers" / f"component-{index:04d}.json"
        if not path.exists():
            rows.extend({"task_id": task_id, "status": "MISSING", "reason": "No completed worker receipt"} for task_id in task_ids)
            continue
        try:
            receipt = _read(path)
            if receipt.get("plan_sha256") != plan_sha or receipt.get("component") != index:
                raise BatchError("Worker receipt binds a different plan or component")
        except (BatchError, OSError, ValueError) as exc:
            rows.extend({"task_id": task_id, "status": "FAILED", "reason": f"UNTRUSTED_WORKER_EVIDENCE: {exc}"} for task_id in task_ids)
            continue
        try:
            status = Queue(plan["manifest"]["path"], root / "queue_runs" / f"component-{index:04d}", create=False).status()
        except (QueueError, OSError, ValueError) as exc:
            rows.extend({"task_id": task_id, "status": "FAILED", "reason": f"QUEUE_STATE_UNVERIFIABLE: {exc}"} for task_id in task_ids)
            continue
        for task_id in task_ids:
            item = status["tasks"][task_id]
            if status["invalidated"]:
                state, reason = "FAILED", "Queue bindings or outputs invalidated: " + item.get("reason", "")
            elif item["status"] == "SUCCEEDED":
                worker_status = receipt.get("tasks", {}).get(task_id, {}).get("status")
                if worker_status not in {"SUCCEEDED", None} and not receipt.get("reused"):
                    state, reason = "FAILED", f"Worker receipt reports {worker_status} but queue reports SUCCEEDED"
                else:
                    state, reason = "SUCCESS", item.get("reason", "")
            elif item["status"].startswith("BLOCKED_") or item["status"] in {"NEEDS_APPROVAL", "STOPPED"}:
                state, reason = "BLOCKED", item.get("reason", "")
            else:
                state, reason = "FAILED", item.get("reason", "")
            rows.append({"task_id": task_id, "status": state, "queue_status": item["status"], "reason": reason})
    value = {"schema": "tmem.nih.collection.v1", "status": "PASS" if all(row["status"] == "SUCCESS" for row in rows) else "INCOMPLETE",
             "plan_sha256": plan_sha, "task_count": plan["task_count"], "counts": dict(Counter(row["status"] for row in rows)),
             "tasks": rows, "scientific_accuracy_claim": False, "mac_dependency": False}
    target = root / "COLLECTION.json"
    if target.exists():
        if target.read_bytes() != _bytes(value):
            return fail("PRIOR_COLLECTION_CONFLICT",
                        "An existing COLLECTION.json differs from the current accounting; it is preserved unchanged",
                        roster)
    else:
        _exclusive(target, value)
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    stage = commands.add_parser("prepare")
    stage.add_argument("manifest"); stage.add_argument("root"); stage.add_argument("--profile", required=True)
    stage.add_argument("--python", default=sys.executable)
    stage.add_argument("--prerequisite", action="append", default=[])
    stage.add_argument("--admissions", help="JSON mapping task IDs to existing reviewed admission paths")
    sub = commands.add_parser("submit")
    sub.add_argument("plan"); sub.add_argument("--review", required=True); sub.add_argument("--review-sha256", required=True)
    sub.add_argument("--execute", action="store_true")
    run = commands.add_parser("worker"); run.add_argument("plan"); run.add_argument("index", type=int)
    report = commands.add_parser("collect"); report.add_argument("plan")
    rec = commands.add_parser("reconcile", help="Read-only: one squeue and one sacct query; never submits")
    rec.add_argument("plan"); rec.add_argument("--min-age-seconds", type=float, default=RECONCILE_MIN_AGE_SECONDS)
    recovery = commands.add_parser("submit-collector", help="One-time explicit collector submission after reconciliation")
    recovery.add_argument("plan"); recovery.add_argument("--review", required=True); recovery.add_argument("--review-sha256", required=True)
    recovery.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            value = prepare(args.manifest, args.root, _read(Path(args.profile)), python=args.python,
                            prerequisite_paths=args.prerequisite, admissions=_read(Path(args.admissions)) if args.admissions else None)
        elif args.command == "submit":
            value = submit(args.plan, args.review, args.review_sha256, execute=args.execute)
        elif args.command == "worker":
            value = worker(args.plan, args.index)
        elif args.command == "collect":
            value = collect(args.plan)
        elif args.command == "reconcile":
            value = reconcile(args.plan, min_age_seconds=args.min_age_seconds)
        else:
            value = submit_collector(args.plan, args.review, args.review_sha256, execute=args.execute)
        print(json.dumps(value, sort_keys=True, indent=2))
        if value.get("status") in {"FAIL", "INCOMPLETE", "UNTRUSTED"}:
            return 1
        if args.command == "reconcile" and value.get("outcome") not in {"RESOLVED_SUBMITTED", "ARRAY_ESTABLISHED_COLLECTOR_ABSENT", "NOTHING_TO_RECONCILE"}:
            return 1
        return 0
    except (BatchError, QueueError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc), "automatic_retry": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
