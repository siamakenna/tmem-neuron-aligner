"""Bound source-only cloud-agent *proposals* without activating a paid provider.

This module records one work order at a time, at most two attempts per task,
and refuses unreviewed paths, scientific gate changes, late results and non-draft
PRs. It does not call an LLM, start a remote worker, push code, or merge a PR.
The provider is deliberately NOT_CONFIGURED. A work order can be handed to an
approved service after its authentication and spend/time enforcement are reviewed.

The deadline and zero-new-spend contract are checked when accepting a result;
they cannot kill or meter an external process this module did not start. Patch
checks validate the declared paths and bytes, not the contents or biology. An
independent source/content review remains necessary before publication.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import fcntl
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

from .queue import canonical_sha256

MAX_SECONDS = 1800
MAX_ATTEMPTS = 2
MAX_OPEN_PRS = 2
MAX_CHANGED_FILES = 40
MAX_PATCH_BYTES = 1024 * 1024
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
REVISION = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
BUILTIN_PROTECTED = (
    ".git", ".git/**", ".github/**", "AGENTS.md", "CLAUDE.md", ".env", ".env.*",
    "**/.env", "**/.env.*", "config.env", "**/config.env", "**/*.pem", "**/*.key",
    "**/*.nd2", "**/*.tif", "**/*.tiff", "**/*.npy", "**/*.npz", "**/*.png", "**/*.jpg",
    "**/*.jpeg", "**/*.mp4", "**/*.zip", "**/*.bundle", "**/*.csv", "**/*.parquet",
    "tools/durable_queue/cloud_pr.py", "tools/durable_queue/queue.py", "tools/durable_queue/evidence.py",
    "tools/durable_queue/nih_batch.py", "**/requirements*.txt", "**/*lock*", "**/model*.json",
)
SOURCE_SUFFIXES = {".py", ".md", ".rst", ".toml", ".json", ".yaml", ".yml"}


def _unique(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _read(path: Path) -> tuple[dict, str]:
    if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Missing or oversized policy/ledger document")
    data = path.read_bytes()
    value = json.loads(data, object_pairs_hook=_unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    if not isinstance(value, dict):
        raise ValueError("Expected JSON object")
    return value, hashlib.sha256(data).hexdigest()


def _write_new(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _money(value: Any) -> Decimal:
    if not isinstance(value, str):
        raise ValueError("Spend must be an explicit decimal string")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Invalid spend") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("Spend must be finite and nonnegative")
    return amount


def _path(value: str, *, pattern: bool = False) -> str:
    if (not isinstance(value, str) or not value or "\\" in value or "\x00" in value
            or ":" in value or "//" in value or value.startswith("/")
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ValueError("An unambiguous repository-relative path is required")
    if not pattern and any(char in value for char in "*?[]"):
        raise ValueError("Changed paths cannot contain glob characters")
    return value


def _patterns(values: Any, name: str) -> list[str]:
    if not isinstance(values, list) or not values or len(values) > 100:
        raise ValueError(f"{name} must be a nonempty bounded list")
    if len(set(values)) != len(values):
        raise ValueError(f"Duplicate {name}")
    return [_path(value, pattern=True) for value in values]


def _matches(path: str, patterns: list | tuple) -> bool:
    # fnmatch deliberately treats ** like *. Patterns are repository paths, not
    # shell arguments, and both policy and per-task scopes must match separately.
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _bounded_int(value: Any, name: str, maximum: int) -> None:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer in 1..{maximum}")


class CloudPR:
    """Durable proposal ledger with operator-owned policy and a frozen backlog."""

    def __init__(self, policy_path: str | Path, backlog_path: str | Path, ledger_root: str | Path):
        self.policy_path = Path(policy_path).resolve()
        self.backlog_path = Path(backlog_path).resolve()
        self.root = Path(ledger_root).resolve()
        self.policy, policy_sha = _read(self.policy_path)
        self.backlog, backlog_sha = _read(self.backlog_path)
        required = {
            "schema_version", "provider", "repository", "base_branch", "branch_prefix",
            "max_active_items", "max_attempts_per_task", "max_runtime_seconds", "max_open_prs",
            "max_new_paid_usd", "max_changed_files", "max_patch_bytes", "allowed_paths", "protected_paths",
        }
        if (set(self.policy) != required or type(self.policy["schema_version"]) is not int
                or self.policy["schema_version"] != 1):
            raise ValueError("Unsupported cloud proposal policy")
        if self.policy["provider"] != "NOT_CONFIGURED":
            raise ValueError("No approved execution provider is configured in this implementation")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(self.policy["repository"])):
            raise ValueError("Invalid repository")
        if self.policy["base_branch"] != "main":
            raise ValueError("Only reviewed main-based feature branches are supported")
        prefix = self.policy["branch_prefix"]
        if (not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*/", prefix)):
            raise ValueError("A dedicated feature-branch prefix is required")
        for name, maximum in [
            ("max_active_items", 1), ("max_attempts_per_task", MAX_ATTEMPTS),
            ("max_runtime_seconds", MAX_SECONDS), ("max_open_prs", MAX_OPEN_PRS),
            ("max_changed_files", MAX_CHANGED_FILES), ("max_patch_bytes", MAX_PATCH_BYTES),
        ]:
            _bounded_int(self.policy[name], name, maximum)
        if _money(self.policy["max_new_paid_usd"]) != 0:
            raise ValueError("New paid-service spending is not authorized")
        _patterns(self.policy["allowed_paths"], "allowed_paths")
        if not isinstance(self.policy["protected_paths"], list):
            raise ValueError("protected_paths must be a list")
        for pattern in self.policy["protected_paths"]:
            _path(pattern, pattern=True)
        if (type(self.backlog.get("schema_version")) is not int or self.backlog.get("schema_version") != 1
                or not isinstance(self.backlog.get("tasks"), list)):
            raise ValueError("Backlog must have schema_version 1 and a tasks list")
        tasks = self.backlog["tasks"]
        if len(tasks) > 1000 or any(not isinstance(task, dict) for task in tasks):
            raise ValueError("Backlog must contain at most 1000 task objects")
        ids = [task.get("id") for task in tasks]
        if (any(not isinstance(name, str) or not ID.fullmatch(name) for name in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Backlog IDs must be unique portable identifiers")
        self.tasks = {task["id"]: task for task in tasks}
        self.binding = {"schema": "tmem.cloud_proposal.bindings.v1", "policy_sha256": policy_sha,
                        "backlog_sha256": backlog_sha}

    def _check_live_inputs(self) -> None:
        if (_read(self.policy_path)[1] != self.binding["policy_sha256"]
                or _read(self.backlog_path)[1] != self.binding["backlog_sha256"]):
            raise ValueError("Policy/backlog changed after opening; use a reviewed new ledger")

    @contextmanager
    def _lock(self):
        self._check_live_inputs()
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".proposal.lock").open("a") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Another cloud proposal operation owns this ledger") from exc
            try:
                pins = self.root / "BINDINGS.json"
                if pins.exists():
                    if _read(pins)[0] != self.binding:
                        raise ValueError("Existing ledger belongs to another policy/backlog")
                else:
                    _write_new(pins, self.binding)
                for name in ("orders", "results", "patch_checks"):
                    (self.root / name).mkdir(exist_ok=True)
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _orders(self) -> list[dict]:
        orders = []
        if not self.root.exists():
            return orders
        pins = self.root / "BINDINGS.json"
        if pins.exists() and _read(pins)[0] != self.binding:
            raise ValueError("Existing ledger belongs to another policy/backlog")
        for path in sorted((self.root / "orders").glob("*.json")):
            value, _ = _read(path)
            check = {key: val for key, val in value.items() if key != "work_order_sha256"}
            if (canonical_sha256(check) != value.get("work_order_sha256")
                    or value.get("policy_sha256") != self.binding["policy_sha256"]
                    or value.get("backlog_sha256") != self.binding["backlog_sha256"]
                    or path.stem != value.get("work_order_id")):
                raise ValueError("Work-order binding changed")
            task = self.tasks.get(value.get("task_id"))
            if not task or canonical_sha256(task) != value.get("task_sha256"):
                raise ValueError("Work-order task changed")
            # Hashes detect accidental corruption, not a caller supplying its own
            # replacement hash. Rebuild authority-bearing fields from policy/task.
            created = datetime.fromisoformat(value["created_utc"])
            deadline = datetime.fromisoformat(value["deadline_utc"])
            if (value.get("schema") != "tmem.cloud_proposal.order.v1"
                    or value.get("repository") != self.policy["repository"]
                    or value.get("base_branch") != self.policy["base_branch"]
                    or value.get("branch_name") != self.policy["branch_prefix"] + value["work_order_id"]
                    or value.get("allowed_paths") != task.get("allowed_paths")
                    or value.get("acceptance_test") != task.get("acceptance_test")
                    or value.get("max_runtime_seconds") != self.policy["max_runtime_seconds"]
                    or value.get("max_new_paid_usd") != "0.00"
                    or created.tzinfo is None or deadline.tzinfo is None
                    or (deadline - created).total_seconds() != self.policy["max_runtime_seconds"]
                    or value.get("provider") != "NOT_CONFIGURED"
                    or value.get("execution_authorized") is not False
                    or value.get("draft_pr_required") is not True
                    or value.get("merge_authorized") is not False
                    or value.get("force_push_authorized") is not False
                    or not REVISION.fullmatch(str(value.get("source_revision", "")))
                    or value.get("state") != "PROPOSAL_RESERVED"):
                raise ValueError("Work order differs from the frozen proposal policy/task")
            orders.append(value)
        if len(orders) > len(self.tasks) * self.policy["max_attempts_per_task"]:
            raise ValueError("Ledger contains more orders than the bounded backlog permits")
        return orders

    def _result(self, order: dict) -> dict | None:
        path = self.root / "results" / (order["work_order_id"] + ".json")
        if not path.exists():
            return None
        value, _ = _read(path)
        body = {key: val for key, val in value.items() if key != "result_sha256"}
        if (value.get("work_order_sha256") != order["work_order_sha256"]
                or canonical_sha256(body) != value.get("result_sha256")):
            raise ValueError("Result binding changed")
        return value

    def status(self) -> dict:
        self._check_live_inputs()
        orders = self._orders()
        active = []
        attempts = {name: 0 for name in self.tasks}
        results = []
        for order in orders:
            attempts[order["task_id"]] += 1
            result = self._result(order)
            if result is None:
                active.append({"work_order_id": order["work_order_id"], "task_id": order["task_id"],
                               "deadline_expired": _now() > datetime.fromisoformat(order["deadline_utc"])})
            else:
                results.append(result)
        return {"schema": "tmem.cloud_proposal.status.v1", "provider": "NOT_CONFIGURED",
                "execution_authorized": False, "active": active, "attempts": attempts,
                "results": results, "remaining_activation":
                "An approved provider/authentication and hard spend/runtime controls are not configured."}

    def prepare(self, task_id: str, *, source_revision: str, open_pr_count: int,
                record: bool = False) -> dict:
        """Validate/reserve a bounded proposal. Default is a filesystem-free dry run."""
        if not isinstance(source_revision, str) or not REVISION.fullmatch(source_revision):
            raise ValueError("An exact source commit SHA is required")
        if type(open_pr_count) is not int or open_pr_count < 0:
            raise ValueError("A fresh nonnegative open PR count is required")
        if type(record) is not bool:
            raise ValueError("record must be boolean")
        if not record:
            return self._prepare(task_id, source_revision, open_pr_count, False)
        with self._lock():
            return self._prepare(task_id, source_revision, open_pr_count, True)

    def _prepare(self, task_id: str, source_revision: str, open_pr_count: int, record: bool) -> dict:
        self._check_live_inputs()
        task = self.tasks.get(task_id)
        if task is None:
            raise ValueError("Unknown work item")
        if task.get("state") != "READY" or task.get("kind") not in {"software", "fixture"}:
            raise ValueError("Only READY software/fixture work may become a cloud proposal")
        if task.get("changes_scientific_gates") is not False:
            raise ValueError("Work must explicitly exclude scientific gate changes")
        if not isinstance(task.get("acceptance_test"), str) or not task["acceptance_test"].strip():
            raise ValueError("A concrete acceptance test is required")
        task_scope = _patterns(task.get("allowed_paths"), "task.allowed_paths")
        if open_pr_count >= self.policy["max_open_prs"]:
            raise ValueError("Open-PR cap reached; reconcile existing PRs first")
        orders = self._orders()
        status = self.status()
        if any(result["outcome"] == "SPEND_CONTRACT_VIOLATION" for result in status["results"]):
            raise ValueError("Prior spend-contract violation requires operator review before any new work")
        if len(status["active"]) >= self.policy["max_active_items"]:
            raise ValueError("Active work-order cap reached; reconcile the existing result")
        prior = [order for order in orders if order["task_id"] == task_id]
        if any(self._result(order).get("outcome") == "SUCCEEDED" for order in prior if self._result(order)):
            raise ValueError("Task already has a successful proposal; do not duplicate it")
        if any(order["source_revision"] != source_revision for order in prior):
            raise ValueError("Source changed within an issue's attempt history; review a new backlog/ledger")
        if len(prior) >= self.policy["max_attempts_per_task"]:
            raise ValueError("Repeated-failure stop: attempt cap reached")
        now = _now()
        order_id = f"{task_id}.attempt-{len(prior) + 1}"
        order = {
            "schema": "tmem.cloud_proposal.order.v1", "work_order_id": order_id, "task_id": task_id,
            **self.binding, "task_sha256": canonical_sha256(task), "source_revision": source_revision,
            "repository": self.policy["repository"], "base_branch": self.policy["base_branch"],
            "branch_name": self.policy["branch_prefix"] + order_id,
            "created_utc": now.isoformat(),
            "deadline_utc": (now + timedelta(seconds=self.policy["max_runtime_seconds"])).isoformat(),
            "max_runtime_seconds": self.policy["max_runtime_seconds"], "max_new_paid_usd": "0.00",
            "acceptance_test": task["acceptance_test"], "allowed_paths": task_scope,
            "provider": "NOT_CONFIGURED", "execution_authorized": False,
            "draft_pr_required": True, "merge_authorized": False, "force_push_authorized": False,
            "observed_open_pr_count": open_pr_count, "github_state_verified": False,
            "state": "PROPOSAL_RESERVED" if record else "DRY_RUN_NOT_RESERVED",
            "scope_limit": "Source path checks require separate content review; no scientific execution.",
        }
        # binding's schema is for the pin object; the order has its own schema.
        order["schema"] = "tmem.cloud_proposal.order.v1"
        order["work_order_sha256"] = canonical_sha256(order)
        if record:
            _write_new(self.root / "orders" / (order_id + ".json"), order)
        return order

    def _order(self, work_order_id: str) -> dict:
        if not isinstance(work_order_id, str) or not ID.fullmatch(work_order_id):
            raise ValueError("Invalid work-order identifier")
        matches = [item for item in self._orders() if item["work_order_id"] == work_order_id]
        if len(matches) != 1:
            raise ValueError("Recorded work order not found")
        if self._result(matches[0]) is not None:
            raise ValueError("Work order already closed; preserve its receipt")
        return matches[0]

    def validate_patch(self, work_order_id: str, changed_paths: list[str], *, branch_name: str,
                       draft: bool, force_push: bool = False, merge: bool = False,
                       patch_bytes: int = 0, record: bool = False) -> dict:
        """Check a proposed changed-file list. Never push, merge or approve contents."""
        if record:
            with self._lock():
                return self._validate_patch(work_order_id, changed_paths, branch_name=branch_name,
                                            draft=draft, force_push=force_push, merge=merge,
                                            patch_bytes=patch_bytes, record=True)
        self._check_live_inputs()
        return self._validate_patch(work_order_id, changed_paths, branch_name=branch_name,
                                    draft=draft, force_push=force_push, merge=merge,
                                    patch_bytes=patch_bytes, record=False)

    def _validate_patch(self, work_order_id: str, changed_paths: list[str], *, branch_name: str,
                        draft: bool, force_push: bool, merge: bool, patch_bytes: int, record: bool) -> dict:
        order = self._order(work_order_id)
        if _now() > datetime.fromisoformat(order["deadline_utc"]):
            raise ValueError("Proposal deadline expired; record timeout before another attempt")
        if draft is not True or force_push is not False or merge is not False:
            raise ValueError("Only a draft PR with normal push and no merge is permitted")
        if branch_name != order["branch_name"] or branch_name == self.policy["base_branch"]:
            raise ValueError("Only the reserved feature branch may be used")
        if (not isinstance(changed_paths, list) or not changed_paths
                or len(changed_paths) > self.policy["max_changed_files"]
                or len(set(changed_paths)) != len(changed_paths)):
            raise ValueError("Changed-file list must be nonempty, unique and within its cap")
        if type(patch_bytes) is not int or not 1 <= patch_bytes <= self.policy["max_patch_bytes"]:
            raise ValueError("Patch-byte cap exceeded or invalid")
        for name in changed_paths:
            _path(name)
            if PurePosixPath(name).suffix.lower() not in SOURCE_SUFFIXES:
                raise ValueError("Only reviewed text source/document formats may be proposed")
            if (_matches(name, BUILTIN_PROTECTED) or _matches(name, self.policy["protected_paths"])
                    or not _matches(name, self.policy["allowed_paths"])
                    or not _matches(name, order["allowed_paths"])):
                raise ValueError("Changed path is protected or outside the policy/task source allowlist")
        result = {"schema": "tmem.cloud_proposal.patch_check.v1", "status": "PATHS_VALIDATED",
                  "work_order_id": work_order_id, "work_order_sha256": order["work_order_sha256"],
                  "changed_paths": sorted(changed_paths), "patch_bytes": patch_bytes,
                  "branch_name": branch_name, "draft": True, "force_push": False, "merge": False,
                  "contents_approved": False, "scientific_execution_authorized": False}
        result["patch_check_sha256"] = canonical_sha256(result)
        if record:
            destination = self.root / "patch_checks" / (work_order_id + ".json")
            if destination.exists():
                if _read(destination)[0] != result:
                    raise ValueError("A different checked patch already exists; preserve it")
            else:
                _write_new(destination, result)
        return result

    def finish(self, work_order_id: str, *, outcome: str, elapsed_seconds: float,
               paid_usd: str = "0.00", draft_pr_url: str | None = None, note: str = "") -> dict:
        """Reconcile a proposal result; every call is explicit, never an automatic retry."""
        if outcome not in {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"}:
            raise ValueError("Unknown proposal outcome")
        if (isinstance(elapsed_seconds, bool) or not isinstance(elapsed_seconds, (int, float))
                or not math.isfinite(elapsed_seconds) or elapsed_seconds < 0):
            raise ValueError("Elapsed seconds must be finite and nonnegative")
        spend = _money(paid_usd)
        if not isinstance(note, str) or len(note) > 4096:
            raise ValueError("Result note must be bounded text")
        with self._lock():
            order = self._order(work_order_id)
            actual_outcome = outcome
            if spend != 0:
                actual_outcome = "SPEND_CONTRACT_VIOLATION"
            elif (elapsed_seconds > order["max_runtime_seconds"]
                  or _now() > datetime.fromisoformat(order["deadline_utc"])):
                actual_outcome = "TIMED_OUT"
            patch_sha = None
            if actual_outcome == "SUCCEEDED":
                pattern = r"https://github\.com/" + re.escape(self.policy["repository"]) + r"/pull/[1-9][0-9]*"
                if not isinstance(draft_pr_url, str) or not re.fullmatch(pattern, draft_pr_url):
                    raise ValueError("A canonical draft PR URL in the declared repository is required")
                patch, _ = _read(self.root / "patch_checks" / (work_order_id + ".json"))
                body = {key: value for key, value in patch.items() if key != "patch_check_sha256"}
                if (patch.get("work_order_sha256") != order["work_order_sha256"]
                        or patch.get("status") != "PATHS_VALIDATED"
                        or canonical_sha256(body) != patch.get("patch_check_sha256")):
                    raise ValueError("A recorded unchanged path check is required")
                rebuilt = self._validate_patch(work_order_id, patch.get("changed_paths"),
                                               branch_name=patch.get("branch_name"),
                                               draft=patch.get("draft"), force_push=patch.get("force_push"),
                                               merge=patch.get("merge"), patch_bytes=patch.get("patch_bytes"),
                                               record=False)
                if rebuilt != patch:
                    raise ValueError("Recorded patch check differs from its rebuilt policy decision")
                patch_sha = patch["patch_check_sha256"]
            result = {"schema": "tmem.cloud_proposal.result.v1", "work_order_id": work_order_id,
                      "work_order_sha256": order["work_order_sha256"], "outcome": actual_outcome,
                      "reported_outcome": outcome, "reported_elapsed_seconds": elapsed_seconds,
                      "reported_paid_usd": paid_usd, "closed_utc": _now().isoformat(),
                      "draft_pr_url": draft_pr_url if actual_outcome == "SUCCEEDED" else None,
                      "patch_check_sha256": patch_sha, "note": note,
                      "external_execution_metering_verified": False, "merge_authorized": False,
                      "acceptance_evaluated": False, "github_pr_state_verified": False,
                      "execution_provider": "NOT_CONFIGURED"}
            result["result_sha256"] = canonical_sha256(result)
            _write_new(self.root / "results" / (work_order_id + ".json"), result)
            return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--backlog", required=True)
    parser.add_argument("--ledger", required=True)
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("status")
    prepare = commands.add_parser("prepare")
    prepare.add_argument("task_id")
    prepare.add_argument("--source-revision", required=True)
    prepare.add_argument("--open-pr-count", required=True, type=int)
    prepare.add_argument("--record", action="store_true")
    check = commands.add_parser("check-patch")
    check.add_argument("work_order_id")
    check.add_argument("--paths-json", required=True, help="Small JSON array of repository-relative changed paths")
    check.add_argument("--branch-name", required=True)
    check.add_argument("--draft", action="store_true", help="Required: the proposed PR is a draft")
    check.add_argument("--patch-bytes", type=int, required=True)
    check.add_argument("--record", action="store_true")
    finish = commands.add_parser("finish")
    finish.add_argument("work_order_id")
    finish.add_argument("--outcome", choices=["SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"], required=True)
    finish.add_argument("--elapsed-seconds", required=True, type=float)
    finish.add_argument("--paid-usd", default="0.00")
    finish.add_argument("--draft-pr-url")
    finish.add_argument("--note", default="")
    args = parser.parse_args(argv)
    cloud = CloudPR(args.policy, args.backlog, args.ledger)
    if args.operation == "status":
        result = cloud.status()
    elif args.operation == "prepare":
        result = cloud.prepare(args.task_id, source_revision=args.source_revision,
                               open_pr_count=args.open_pr_count, record=args.record)
    elif args.operation == "check-patch":
        path = Path(args.paths_json)
        if not path.is_file() or path.stat().st_size > 65536:
            raise ValueError("Missing or oversized changed-path list")
        paths = json.loads(path.read_text(encoding="utf-8"))
        result = cloud.validate_patch(args.work_order_id, paths, branch_name=args.branch_name,
                                      draft=args.draft, patch_bytes=args.patch_bytes, record=args.record)
    else:
        result = cloud.finish(args.work_order_id, outcome=args.outcome, elapsed_seconds=args.elapsed_seconds,
                              paid_usd=args.paid_usd, draft_pr_url=args.draft_pr_url, note=args.note)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
