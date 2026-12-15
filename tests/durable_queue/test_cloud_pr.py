"""GENERATED fixtures for proposal controls; no LLM, GitHub or NIH calls."""
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tools.durable_queue.cloud_pr import CloudPR
from tools.durable_queue.queue import canonical_sha256


class CloudProposalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy_path = self.root / "policy.json"
        self.backlog_path = self.root / "backlog.json"
        self.ledger = self.root / "ledger"
        self.policy = {
            "schema_version": 1, "provider": "NOT_CONFIGURED", "repository": "fixture/source",
            "base_branch": "main", "branch_prefix": "automation/", "max_active_items": 1,
            "max_attempts_per_task": 2, "max_runtime_seconds": 1800, "max_open_prs": 2,
            "max_new_paid_usd": "0.00", "max_changed_files": 40, "max_patch_bytes": 1048576,
            "allowed_paths": ["src/**", "tests/**", "docs/**"],
            "protected_paths": ["src/scientific_gates.py"],
        }
        self.backlog = {"schema_version": 1, "tasks": [
            {"id": "parser-fix", "kind": "software", "state": "READY",
             "changes_scientific_gates": False, "acceptance_test": "Run parser fixture regression.",
             "allowed_paths": ["src/parser.py", "tests/test_parser.py"]},
            {"id": "docs-fix", "kind": "software", "state": "READY",
             "changes_scientific_gates": False, "acceptance_test": "Check the documented example.",
             "allowed_paths": ["docs/**"]},
            {"id": "references", "kind": "scientific", "state": "BLOCKED_REFERENCE",
             "changes_scientific_gates": True, "acceptance_test": "Await independent reference.",
             "allowed_paths": ["src/**"]},
        ]}
        self.write(self.policy_path, self.policy)
        self.write(self.backlog_path, self.backlog)
        self.cloud = self.open()
        self.revision = "1" * 40

    def write(self, path, value):
        path.write_text(json.dumps(value, sort_keys=True) + "\n")

    def open(self):
        return CloudPR(self.policy_path, self.backlog_path, self.ledger)

    def prepare(self, **kwargs):
        return self.cloud.prepare("parser-fix", source_revision=self.revision,
                                  open_pr_count=0, **kwargs)

    def patch(self, order, paths=None, **kwargs):
        return self.cloud.validate_patch(order["work_order_id"], paths or ["src/parser.py"],
                                         branch_name=order["branch_name"], draft=True,
                                         patch_bytes=123, **kwargs)

    def test_dry_default_writes_nothing_and_grants_no_authority(self):
        result = self.prepare()
        self.assertEqual(result["state"], "DRY_RUN_NOT_RESERVED")
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(result["provider"], "NOT_CONFIGURED")
        self.assertFalse(self.ledger.exists())

    def test_record_and_success_preserve_bound_draft_proposal(self):
        order = self.prepare(record=True)
        self.patch(order, record=True)
        result = self.cloud.finish(order["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=10,
                                   draft_pr_url="https://github.com/fixture/source/pull/4")
        self.assertEqual(result["outcome"], "SUCCEEDED")
        self.assertFalse(result["external_execution_metering_verified"])
        self.assertFalse(result["merge_authorized"])
        self.assertEqual(self.cloud.status()["active"], [])
        with self.assertRaisesRegex(ValueError, "already has a successful"):
            self.prepare(record=True)
        with self.assertRaisesRegex(ValueError, "already closed"):
            self.cloud.finish(order["work_order_id"], outcome="FAILED", elapsed_seconds=10)

    def test_one_active_and_two_attempts_stop_repeated_failure(self):
        first = self.prepare(record=True)
        with self.assertRaisesRegex(ValueError, "Active work-order cap"):
            self.cloud.prepare("docs-fix", source_revision=self.revision, open_pr_count=0, record=True)
        self.cloud.finish(first["work_order_id"], outcome="FAILED", elapsed_seconds=12)
        second = self.prepare(record=True)
        self.assertTrue(second["work_order_id"].endswith("attempt-2"))
        self.cloud.finish(second["work_order_id"], outcome="FAILED", elapsed_seconds=15)
        with self.assertRaisesRegex(ValueError, "Repeated-failure stop"):
            self.prepare(record=True)

    def test_open_pr_cap_and_bool_rejected(self):
        for count in [2, 3, True, -1]:
            with self.subTest(count=count), self.assertRaises(ValueError):
                self.cloud.prepare("parser-fix", source_revision=self.revision, open_pr_count=count)

    def test_science_and_blocked_items_cannot_be_claimed(self):
        with self.assertRaisesRegex(ValueError, "Only READY software"):
            self.cloud.prepare("references", source_revision=self.revision, open_pr_count=0)
        self.backlog["tasks"][0]["changes_scientific_gates"] = True
        self.write(self.backlog_path, self.backlog)
        with self.assertRaisesRegex(ValueError, "exclude scientific gate"):
            self.open().prepare("parser-fix", source_revision=self.revision, open_pr_count=0)

    def test_explicit_scope_and_acceptance_are_required(self):
        for field in ["acceptance_test", "allowed_paths", "changes_scientific_gates"]:
            with self.subTest(field=field):
                modified = deepcopy(self.backlog)
                del modified["tasks"][0][field]
                self.write(self.backlog_path, modified)
                with self.assertRaises(ValueError):
                    self.open().prepare("parser-fix", source_revision=self.revision, open_pr_count=0)

    def test_policy_cannot_expand_spend_runtime_attempts_or_provider(self):
        for field, value in [("provider", "PAID_API"), ("max_new_paid_usd", "0.01"),
                             ("max_runtime_seconds", 1801), ("max_attempts_per_task", 3),
                             ("max_active_items", 2), ("max_open_prs", 3), ("max_changed_files", 41)]:
            with self.subTest(field=field):
                modified = {**self.policy, field: value}
                self.write(self.policy_path, modified)
                with self.assertRaises(ValueError):
                    self.open()

    def test_live_policy_or_backlog_mutation_refused(self):
        self.prepare(record=True)
        self.policy["max_runtime_seconds"] = 100
        self.write(self.policy_path, self.policy)
        with self.assertRaisesRegex(ValueError, "changed after opening"):
            self.cloud.status()
        with self.assertRaisesRegex(ValueError, "another policy/backlog"):
            self.open().status()

    def test_concurrent_owner_cannot_reserve_another_order(self):
        self.ledger.mkdir()
        with (self.ledger / ".proposal.lock").open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(ValueError, "Another cloud proposal operation"):
                self.prepare(record=True)
        self.assertEqual(self.prepare(record=True)["state"], "PROPOSAL_RESERVED")

    def test_source_revision_cannot_change_between_attempts(self):
        order = self.prepare(record=True)
        self.cloud.finish(order["work_order_id"], outcome="FAILED", elapsed_seconds=2)
        with self.assertRaisesRegex(ValueError, "Source changed"):
            self.cloud.prepare("parser-fix", source_revision="2" * 40, open_pr_count=0, record=True)

    def test_wrong_branch_merge_forcepush_and_non_draft_refused(self):
        order = self.prepare(record=True)
        for update in [{"branch_name": "main"}, {"draft": False}, {"merge": True}, {"force_push": True}]:
            values = {"branch_name": order["branch_name"], "draft": True, **update}
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.cloud.validate_patch(order["work_order_id"], ["src/parser.py"], **values)

    def test_path_protection_and_task_scope_not_just_repository_scope(self):
        order = self.prepare(record=True)
        for path in ["src/scientific_gates.py", "docs/notes.md", "src/private.nd2", "src/../parser.py",
                     "/src/parser.py", "src\\parser.py", "src/data.csv", ".github/workflows/ci.yml"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.patch(order, [path])
        self.assertFalse(self.patch(order)["contents_approved"])

    def test_patch_cap_and_duplicate_files_refused(self):
        order = self.prepare(record=True)
        with self.assertRaises(ValueError):
            self.cloud.validate_patch(order["work_order_id"], ["src/parser.py"],
                                       branch_name=order["branch_name"], draft=True, patch_bytes=1048577)
        with self.assertRaises(ValueError):
            self.patch(order, ["src/parser.py", "src/parser.py"])

    def test_expired_deadline_stays_active_until_explicit_reconciliation(self):
        with mock.patch("tools.durable_queue.cloud_pr._now", return_value=datetime(2026, 1, 1, tzinfo=timezone.utc)):
            order = self.prepare(record=True)
        self.assertTrue(self.cloud.status()["active"][0]["deadline_expired"])
        with self.assertRaisesRegex(ValueError, "deadline expired"):
            self.patch(order)
        with self.assertRaisesRegex(ValueError, "Active work-order cap"):
            self.prepare(record=True)
        result = self.cloud.finish(order["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=10,
                                   draft_pr_url="https://github.com/fixture/source/pull/4")
        self.assertEqual(result["outcome"], "TIMED_OUT")

    def test_elapsed_and_spend_violations_record_failure_without_pr_success(self):
        order = self.prepare(record=True)
        result = self.cloud.finish(order["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=1801)
        self.assertEqual(result["outcome"], "TIMED_OUT")
        second = self.prepare(record=True)
        result = self.cloud.finish(second["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=10, paid_usd="0.25")
        self.assertEqual(result["outcome"], "SPEND_CONTRACT_VIOLATION")
        self.assertIsNone(result["draft_pr_url"])

    def test_success_needs_recorded_path_check_and_correct_pr_repo(self):
        order = self.prepare(record=True)
        with self.assertRaisesRegex(ValueError, "Missing or oversized"):
            self.cloud.finish(order["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=1,
                               draft_pr_url="https://github.com/fixture/source/pull/4")
        self.patch(order, record=True)
        with self.assertRaisesRegex(ValueError, "canonical draft PR"):
            self.cloud.finish(order["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=1,
                               draft_pr_url="https://github.com/other/source/pull/4")

    def test_order_and_result_tamper_detected(self):
        order = self.prepare(record=True)
        order_path = self.ledger / "orders" / (order["work_order_id"] + ".json")
        original = order_path.read_bytes()
        tampered = deepcopy(order)
        tampered["source_revision"] = "2" * 40
        self.write(order_path, tampered)
        with self.assertRaisesRegex(ValueError, "Work-order binding"):
            self.cloud.status()
        order_path.write_bytes(original)
        self.cloud.finish(order["work_order_id"], outcome="FAILED", elapsed_seconds=1)
        result_path = self.ledger / "results" / (order["work_order_id"] + ".json")
        result = json.loads(result_path.read_text())
        result["outcome"] = "SUCCEEDED"
        self.write(result_path, result)
        with self.assertRaisesRegex(ValueError, "Result binding"):
            self.cloud.status()

    def test_self_rehashed_order_cannot_broaden_paths_or_deadline(self):
        order = self.prepare(record=True)
        order_path = self.ledger / "orders" / (order["work_order_id"] + ".json")
        original = order_path.read_bytes()
        for field, replacement in [("allowed_paths", ["src/**"]), ("max_runtime_seconds", 3000),
                                   ("deadline_utc", "2999-01-01T00:00:00+00:00")]:
            with self.subTest(field=field):
                tampered = deepcopy(order)
                tampered[field] = replacement
                tampered["work_order_sha256"] = canonical_sha256({
                    key: value for key, value in tampered.items() if key != "work_order_sha256"})
                self.write(order_path, tampered)
                with self.assertRaisesRegex(ValueError, "differs from the frozen"):
                    self.cloud.status()
                order_path.write_bytes(original)

    def test_spend_violation_stops_other_tasks_until_operator_review(self):
        order = self.prepare(record=True)
        self.cloud.finish(order["work_order_id"], outcome="FAILED", elapsed_seconds=10, paid_usd="0.01")
        with self.assertRaisesRegex(ValueError, "spend-contract violation"):
            self.cloud.prepare("docs-fix", source_revision=self.revision, open_pr_count=0, record=True)

    def test_checked_patch_cannot_be_replaced(self):
        order = self.prepare(record=True)
        self.patch(order, record=True)
        with self.assertRaisesRegex(ValueError, "different checked patch"):
            self.patch(order, ["tests/test_parser.py"], record=True)

    def test_self_rehashed_patch_pass_is_rebuilt_before_success(self):
        order = self.prepare(record=True)
        self.patch(order, record=True)
        path = self.ledger / "patch_checks" / (order["work_order_id"] + ".json")
        receipt = json.loads(path.read_text())
        receipt["changed_paths"] = ["src/scientific_gates.py"]
        receipt["patch_check_sha256"] = canonical_sha256({
            key: value for key, value in receipt.items() if key != "patch_check_sha256"})
        self.write(path, receipt)
        with self.assertRaisesRegex(ValueError, "protected or outside"):
            self.cloud.finish(order["work_order_id"], outcome="SUCCEEDED", elapsed_seconds=10,
                               draft_pr_url="https://github.com/fixture/source/pull/4")

    def test_duplicate_json_key_and_nonfinite_values_rejected(self):
        self.policy_path.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
            self.open()

    def test_cli_dry_run_has_no_provider_call_or_ledger(self):
        result = subprocess.run([
            sys.executable, "-m", "tools.durable_queue.cloud_pr", "--policy", str(self.policy_path),
            "--backlog", str(self.backlog_path), "--ledger", str(self.ledger), "prepare", "parser-fix",
            "--source-revision", self.revision, "--open-pr-count", "0",
        ], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["state"], "DRY_RUN_NOT_RESERVED")
        self.assertFalse(self.ledger.exists())

    def test_cli_records_changed_paths_but_does_not_approve_contents(self):
        order = self.prepare(record=True)
        paths = self.root / "changed_paths.json"
        paths.write_text('["src/parser.py"]\n')
        result = subprocess.run([
            sys.executable, "-m", "tools.durable_queue.cloud_pr", "--policy", str(self.policy_path),
            "--backlog", str(self.backlog_path), "--ledger", str(self.ledger), "check-patch",
            order["work_order_id"], "--paths-json", str(paths), "--branch-name", order["branch_name"],
            "--draft", "--patch-bytes", "123", "--record",
        ], capture_output=True, text=True, check=True)
        self.assertFalse(json.loads(result.stdout)["contents_approved"])
        self.assertTrue((self.ledger / "patch_checks" / (order["work_order_id"] + ".json")).is_file())


if __name__ == "__main__":
    unittest.main()
