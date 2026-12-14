"""GENERATED local text fixtures only: no patient/lab records or native pixels."""

import copy
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tools.durable_queue.queue import (
    ManifestError,
    Queue,
    QueueBusy,
    QueueError,
    canonical_sha256,
    inputs_sha256,
    load_manifest,
    task_definition_sha256,
)


def _run_fixture_queue(manifest, run_root):
    Queue(manifest, run_root).run("generated", execute=True)


def _lock_opens(callable_):
    """Count opens of a .queue.lock file while ``callable_`` runs (GENERATED test helper)."""
    real_open = os.open
    opened = []

    def counting_open(path, *args, **kwargs):
        if str(path).endswith(".queue.lock"):
            opened.append(str(path))
        return real_open(path, *args, **kwargs)

    with mock.patch("tools.durable_queue.queue.os.open", side_effect=counting_open):
        result = callable_()
    return result, opened


class DurableQueueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="generated-queue-", dir=Path.cwd())
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.manifest_path = self.base / "manifest.json"
        self.run_root = self.base / "run"
        self.worker = self.source / "worker.py"
        self.config = self.source / "config.json"
        self.config.write_text('{"provenance":"GENERATED test fixture"}\n')
        self.worker.write_text(
            "from pathlib import Path\n"
            "p=Path('counter.txt')\n"
            "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
            "Path('result.txt').write_text('GENERATED fixture result')\n"
            "print('fixture stdout')\n"
            "import sys; print('fixture stderr',file=sys.stderr)\n"
        )

    def manifest(self, **changes):
        task = {
            "id": "generated", "kind": "fixture", "dependencies": [], "state": "READY",
            "description": "GENERATED text fixture; no scientific result",
            "command": [sys.executable, "worker.py"], "cwd": ".",
            "acceptance_commands": [[sys.executable, "-c", "from pathlib import Path; assert Path('result.txt').read_text() == 'GENERATED fixture result'"]],
            "outputs": ["result.txt", "counter.txt"], "timeout_seconds": 2,
            "max_attempts": 1, "retry_on": [],
        }
        manifest = {
            "schema_version": 1, "queue_id": "generated-fixture-queue", "source_root": "source",
            "source_revision": "GENERATED local fixture", "budget_seconds": 10, "max_tasks": 4,
            "max_log_bytes": 1024,
            "inputs": [{"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                       for path in (self.worker, self.config)], "tasks": [task],
        }
        manifest.update(changes)
        return manifest

    def write(self, manifest):
        self.manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        return Queue(self.manifest_path, self.run_root)

    def admission(self, manifest):
        task = manifest["tasks"][0]
        admission = {
            "schema_version": 1, "queue_id": manifest["queue_id"], "task_id": task["id"],
            "task_definition_sha256": task_definition_sha256(task), "inputs_sha256": inputs_sha256(manifest),
            "approved": True, "approved_by": "GENERATED fixture operator",
            "approval_reference": "GENERATED approval test only", "evidence": "GENERATED evidence test only",
        }
        task["authorization_sha256"] = canonical_sha256(admission)
        return admission

    def test_dry_run_success_and_hash_checked_idempotence(self):
        queue = self.write(self.manifest())
        self.assertEqual(load_manifest(self.manifest_path)["source_root"], "source")
        self.assertEqual(queue.status()["tasks"]["generated"]["status"], "READY")
        self.assertTrue(queue.run("generated")["dry_run"])
        self.assertFalse((self.source / "result.txt").exists())
        first = queue.run("generated", execute=True)
        self.assertEqual(first["status"], "SUCCEEDED")
        self.assertTrue(first["executed"])
        second = Queue(self.manifest_path, self.run_root).run("generated", execute=True)
        self.assertTrue(second["reused"])
        self.assertFalse(second["executed"])
        self.assertEqual((self.source / "counter.txt").read_text(), "1")
        self.assertEqual(len(second["attempts"]), 1)
        self.assertIn("fixture stdout", (self.run_root / second["attempts"][0]["commands"][0]["stdout_log"]).read_text())
        self.assertIn("fixture stderr", (self.run_root / second["attempts"][0]["commands"][0]["stderr_log"]).read_text())

    def test_tampered_successful_output_invalidates_without_rerun(self):
        queue = self.write(self.manifest())
        queue.run("generated", execute=True)
        original_receipt = (self.run_root / "attempts/generated/attempt-0001/receipt.json").read_bytes()
        (self.source / "result.txt").write_text("tampered")
        report = queue.status()
        self.assertTrue(report["invalidated"])
        self.assertIn("output hash changed", ";".join(report["invalidation_reasons"]))
        self.assertFalse(queue.run("generated", execute=True)["executed"])
        self.assertEqual((self.source / "counter.txt").read_text(), "1")
        self.assertEqual((self.run_root / "attempts/generated/attempt-0001/receipt.json").read_bytes(), original_receipt)

    def fresh_case(self, name):
        """Independent GENERATED source/manifest/run tree for one subtest."""
        case = self.base / name
        (case / "source").mkdir(parents=True)
        for attribute in ("worker", "config"):
            target = case / "source" / getattr(self, attribute).name
            target.write_bytes(getattr(self, attribute).read_bytes())
            setattr(self, attribute, target)
        self.source, self.manifest_path, self.run_root = case / "source", case / "manifest.json", case / "run"

    def test_source_and_config_changes_do_not_reset_history(self):
        for filename in ("worker.py", "config.json"):
            with self.subTest(filename=filename):
                # R2 setup correction: each subtest gets its own source tree. The original
                # second subtest opened a new run root over the first subtest's existing output
                # files, i.e. a cross-run output collision that R2 now refuses before execution.
                self.fresh_case("case-" + filename)
                queue = self.write(self.manifest())
                queue.run("generated", execute=True)
                path = self.source / filename
                original = path.read_bytes()
                path.write_bytes(original + b"\n# changed input\n")
                reopened = Queue(self.manifest_path, self.run_root)
                self.assertTrue(reopened.status()["invalidated"])
                result = reopened.run("generated", execute=True)
                self.assertFalse(result["executed"])
                self.assertEqual(len(result["attempts"]), 1)
                path.write_bytes(original)

    def test_manifest_change_invalidates_reuse(self):
        manifest = self.manifest()
        queue = self.write(manifest)
        queue.run("generated", execute=True)
        manifest["budget_seconds"] = 9
        reopened = self.write(manifest)
        self.assertTrue(reopened.status()["invalidated"])
        self.assertFalse(reopened.run("generated", execute=True)["executed"])
        self.assertEqual(len(reopened.status()["tasks"]["generated"]["attempts"]), 1)

    def test_in_memory_manifest_change_cannot_execute_unbound_command(self):
        queue = self.write(self.manifest())
        queue.manifest["tasks"][0]["command"] = [sys.executable, "-c", "from pathlib import Path; Path('forged').write_text('unbound')"]
        self.assertTrue(queue.status()["invalidated"])
        self.assertFalse(queue.run("generated", execute=True)["executed"])
        self.assertFalse((self.source / "forged").exists())

    def test_receipt_tampering_is_not_success(self):
        queue = self.write(self.manifest())
        queue.run("generated", execute=True)
        receipt = self.run_root / "attempts/generated/attempt-0001/receipt.json"
        receipt.write_text("{}\n")
        self.assertTrue(queue.status()["invalidated"])
        self.assertFalse(queue.run("generated", execute=True)["executed"])

    def test_concurrent_executor_cannot_claim_same_task(self):
        self.worker.write_text("from pathlib import Path\nimport time\nPath('started').write_text('GENERATED')\ntime.sleep(.4)\nPath('result.txt').write_text('GENERATED fixture result')\nPath('counter.txt').write_text('1')\n")
        queue = self.write(self.manifest())
        process = multiprocessing.get_context("fork").Process(target=_run_fixture_queue, args=(self.manifest_path, self.run_root))
        process.start()
        try:
            deadline = time.monotonic() + 3
            while not (self.source / "started").exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue((self.source / "started").exists())
            self.assertEqual(queue.status()["tasks"]["generated"]["status"], "RUNNING")
            with self.assertRaises(QueueBusy):
                queue.run("generated", execute=True)
            process.join(4)
            self.assertEqual(process.exitcode, 0)
            self.assertEqual(len(queue.status()["tasks"]["generated"]["attempts"]), 1)
        finally:
            if process.is_alive():
                process.terminate()
                process.join(2)

    def test_interrupted_executor_is_stopped_charged_and_not_retried(self):
        self.worker.write_text("from pathlib import Path\nimport time\nPath('started').write_text('GENERATED')\ntime.sleep(5)\nPath('result.txt').write_text('unexpected late result')\n")
        manifest = self.manifest()
        manifest["tasks"][0]["timeout_seconds"] = .5
        queue = self.write(manifest)
        process = multiprocessing.get_context("fork").Process(target=_run_fixture_queue, args=(self.manifest_path, self.run_root))
        process.start()
        worker_pid = None
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state = json.loads((self.run_root / "state.json").read_text())
                attempts = state["tasks"]["generated"]["attempts"]
                if (self.source / "started").exists() and attempts and attempts[0].get("process"):
                    worker_pid = attempts[0]["process"]["pid"]
                    break
                time.sleep(.01)
            self.assertIsNotNone(worker_pid)
            process.kill()
            process.join(2)
            # The child's kernel alarm must retain its deadline without a live
            # queue executor or a recovery call.
            deadline = time.monotonic() + 2
            child_state = "R"
            while time.monotonic() < deadline:
                if sys.platform.startswith("linux"):
                    try:
                        child_state = Path(f"/proc/{worker_pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
                    except FileNotFoundError:
                        child_state = "gone"
                else:
                    # macOS has no /proc. Signal zero checks for the fixture's
                    # process group without terminating it or changing its state.
                    try:
                        os.killpg(worker_pid, 0)
                    except ProcessLookupError:
                        child_state = "gone"
                if child_state in {"Z", "X", "gone"}:
                    break
                time.sleep(.01)
            self.assertIn(child_state, {"Z", "X", "gone"})
            self.assertEqual(queue.status()["tasks"]["generated"]["status"], "STOPPED")
            result = queue.run("generated", execute=True)
            self.assertFalse(result["executed"])
            self.assertEqual(result["status"], "STOPPED")
            self.assertEqual(len(result["attempts"]), 1)
            self.assertEqual(result["attempts"][0]["failure_type"], "interrupted")
            self.assertEqual(queue.status()["consumed_seconds"], .5)
            self.assertFalse((self.source / "result.txt").exists())
        finally:
            if process.is_alive():
                process.kill()
                process.join(2)
            if worker_pid is not None:
                try:
                    os.killpg(worker_pid, 9)
                except ProcessLookupError:
                    pass

    def test_crash_after_final_receipt_adopts_it_without_overwriting(self):
        queue = self.write(self.manifest())
        completed = queue.run("generated", execute=True)
        receipt_path = self.run_root / "attempts/generated/attempt-0001/receipt.json"
        receipt_bytes = receipt_path.read_bytes()
        state_path = self.run_root / "state.json"
        state = json.loads(state_path.read_text())
        state["consumed_seconds"] = 0
        state["tasks"]["generated"].update(status="RUNNING", attempts=[json.loads(receipt_bytes)])
        state_path.write_text(json.dumps(state))
        result = queue.run("generated", execute=True)
        self.assertTrue(result["reused"])
        self.assertEqual(receipt_path.read_bytes(), receipt_bytes)
        self.assertEqual(queue.status()["consumed_seconds"], completed["attempts"][0]["elapsed_seconds"])
        self.assertEqual((self.source / "counter.txt").read_text(), "1")

    def test_unverifiable_interrupted_claim_preserves_partial_evidence_and_blocks(self):
        queue = self.write(self.manifest())
        directory = self.run_root / "attempts/generated/attempt-0001"
        directory.mkdir(parents=True)
        partial = directory / "receipt.json"
        partial.write_text('{"provenance":"GENERATED incomplete receipt"}\n')
        original = partial.read_bytes()
        state_path = self.run_root / "state.json"
        state = json.loads(state_path.read_text())
        state["tasks"]["generated"].update(status="RUNNING", attempts=[{
            "directory": "attempts/generated/attempt-0001", "allocated_seconds": 2,
            "task_id": "generated", "attempt": 1,
        }])
        state_path.write_text(json.dumps(state))
        result = queue.run("generated", execute=True)
        self.assertFalse(result["executed"])
        self.assertEqual(result["status"], "BLOCKED_SOURCE")
        self.assertIn("operator process review", result["reason"])
        self.assertEqual(partial.read_bytes(), original)
        self.assertTrue((directory / "recovery-receipt.json").exists())

    def test_command_cannot_leave_process_group_descendants_running(self):
        self.worker.write_text("import subprocess,sys\nfrom pathlib import Path\nsubprocess.Popen([sys.executable,'-c',\"import time; from pathlib import Path; time.sleep(.5); Path('late-descendant').write_text('unexpected')\"])\nPath('result.txt').write_text('GENERATED fixture result')\nPath('counter.txt').write_text('1')\n")
        queue = self.write(self.manifest())
        self.assertEqual(queue.run("generated", execute=True)["status"], "SUCCEEDED")
        time.sleep(.6)
        self.assertFalse((self.source / "late-descendant").exists())

    def test_failed_dependency_blocks_downstream_task(self):
        manifest = self.manifest()
        parent = copy.deepcopy(manifest["tasks"][0])
        parent.update(id="upstream", command=[sys.executable, "-c", "raise SystemExit(3)"], outputs=[])
        manifest["tasks"][0]["dependencies"] = ["upstream"]
        manifest["tasks"].insert(0, parent)
        queue = self.write(manifest)
        self.assertEqual(queue.run("upstream", execute=True)["status"], "FAILED")
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "BLOCKED_SOURCE")
        self.assertIn("upstream=FAILED", result["reason"])
        self.assertFalse(result["executed"])
        self.assertFalse((self.source / "result.txt").exists())

    def test_explicit_transient_retry_is_capped_and_preserves_failed_receipt(self):
        # R2 setup correction: the attempt counter lives in an undeclared scratch file. The
        # original fixture made attempt 2 succeed by reading attempt 1's partial *output*
        # counter.txt, which is exactly the stale-output reuse R2 forbids. Assertions unchanged.
        self.worker.write_text("from pathlib import Path\np=Path('attempt-state.txt')\nn=int(p.read_text())+1 if p.exists() else 1\np.write_text(str(n))\nPath('counter.txt').write_text(str(n))\nif n==1: raise SystemExit(2)\nPath('result.txt').write_text('GENERATED fixture result')\n")
        manifest = self.manifest()
        manifest["tasks"][0].update(max_attempts=2, retry_on=["exit"])
        queue = self.write(manifest)
        first = queue.run("generated", execute=True)
        self.assertEqual(first["status"], "FAILED")
        self.assertTrue(first["retry_eligible"])
        failed_receipt = (self.run_root / "attempts/generated/attempt-0001/receipt.json").read_bytes()
        second = queue.run("generated", execute=True)
        self.assertEqual(second["status"], "SUCCEEDED")
        self.assertEqual(len(second["attempts"]), 2)
        self.assertEqual(second["attempts"][0]["status"], "FAILED")
        self.assertEqual((self.run_root / "attempts/generated/attempt-0001/receipt.json").read_bytes(), failed_receipt)
        self.assertTrue(queue.run("generated", execute=True)["reused"])

    def test_timeout_attempt_cap(self):
        self.worker.write_text("import time\ntime.sleep(5)\n")
        manifest = self.manifest()
        manifest["tasks"][0].update(timeout_seconds=.12, max_attempts=2, retry_on=["timeout"])
        queue = self.write(manifest)
        started = time.monotonic()
        self.assertEqual(queue.run("generated", execute=True)["attempts"][0]["failure_type"], "timeout")
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(len(result["attempts"]), 2)
        self.assertFalse(result["retry_eligible"])
        self.assertFalse(queue.run("generated", execute=True)["executed"])
        self.assertLess(time.monotonic() - started, 3)

    def test_budget_is_cumulative_and_not_reset_by_reopen(self):
        self.worker.write_text("import time\ntime.sleep(5)\n")
        manifest = self.manifest(budget_seconds=.12)
        manifest["tasks"][0].update(timeout_seconds=.12, max_attempts=2, retry_on=["timeout"])
        queue = self.write(manifest)
        queue.run("generated", execute=True)
        reopened = Queue(self.manifest_path, self.run_root)
        self.assertGreaterEqual(reopened.status()["consumed_seconds"], .12)
        self.assertEqual(reopened.status()["remaining_seconds"], 0)
        result = reopened.run("generated", execute=True)
        self.assertEqual(result["status"], "STOPPED")
        self.assertFalse(result["executed"])
        self.assertEqual(len(result["attempts"]), 1)

    def test_gate_failure_never_retries(self):
        manifest = self.manifest()
        manifest["tasks"][0].update(max_attempts=2, retry_on=["exit", "timeout"],
                                   acceptance_commands=[[sys.executable, "-c", "raise SystemExit(1)"]])
        queue = self.write(manifest)
        result = queue.run("generated", execute=True)
        self.assertEqual(result["attempts"][0]["failure_type"], "gate")
        self.assertFalse(result["retry_eligible"])
        self.assertFalse(queue.run("generated", execute=True)["executed"])
        self.assertEqual((self.source / "counter.txt").read_text(), "1")

    def test_scientific_forged_approved_dict_has_no_authority(self):
        manifest = self.manifest()
        manifest["tasks"][0]["kind"] = "scientific"
        queue = self.write(manifest)
        result = queue.run("generated", execute=True, admission={"approved": True})
        self.assertEqual(result["status"], "NEEDS_APPROVAL")
        self.assertFalse(result["executed"])
        self.assertIn("no operator-pinned", result["reason"])
        self.assertFalse((self.source / "result.txt").exists())

    def test_scientific_exact_pinned_admission_can_run_generated_fixture(self):
        manifest = self.manifest()
        manifest["tasks"][0]["kind"] = "scientific"
        admission = self.admission(manifest)
        queue = self.write(manifest)
        self.assertFalse(queue.run("generated", execute=True)["executed"])
        forged = dict(admission, approved_by="different event sender")
        self.assertFalse(queue.run("generated", execute=True, admission=forged)["executed"])
        result = queue.run("generated", execute=True, admission=admission)
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["attempts"][0]["admission_sha256"], canonical_sha256(admission))

    def test_scientific_failure_has_no_second_attempt(self):
        self.worker.write_text("raise SystemExit(2)\n")
        manifest = self.manifest()
        manifest["tasks"][0]["kind"] = "scientific"
        admission = self.admission(manifest)
        queue = self.write(manifest)
        self.assertEqual(queue.run("generated", execute=True, admission=admission)["status"], "FAILED")
        result = queue.run("generated", execute=True, admission=admission)
        self.assertFalse(result["executed"])
        self.assertFalse(result["retry_eligible"])
        self.assertEqual(len(result["attempts"]), 1)

    def test_admission_cannot_be_rebound_to_changed_task_or_input(self):
        for change in ("task", "input"):
            with self.subTest(change=change):
                manifest = self.manifest()
                manifest["tasks"][0]["kind"] = "scientific"
                admission = self.admission(manifest)
                if change == "task":
                    manifest["tasks"][0]["timeout_seconds"] = 1
                else:
                    self.config.write_text('{"provenance":"GENERATED changed fixture"}\n')
                    manifest["inputs"][1]["sha256"] = hashlib.sha256(self.config.read_bytes()).hexdigest()
                queue = self.write(manifest)
                result = queue.run("generated", execute=True, admission=admission)
                self.assertFalse(result["executed"])
                self.assertEqual(result["status"], "NEEDS_APPROVAL")
                self.assertIn("does not bind", result["reason"])
                self.run_root = self.base / "run-next"

    def test_blocked_tasks_do_not_execute_even_with_pinned_admission(self):
        for state in ("BLOCKED_RECORDS", "BLOCKED_REFERENCE", "BLOCKED_SOURCE"):
            with self.subTest(state=state):
                manifest = self.manifest()
                manifest["tasks"][0].update(state=state, reason="GENERATED missing prerequisite", kind="scientific")
                admission = self.admission(manifest)
                queue = self.write(manifest)
                result = queue.run("generated", execute=True, admission=admission)
                self.assertEqual(result["status"], state)
                self.assertFalse(result["executed"])
                self.run_root = self.base / ("run-" + state)
        self.assertFalse((self.source / "result.txt").exists())

    def test_approval_gated_software_requires_exact_pinned_admission(self):
        manifest = self.manifest()
        manifest["tasks"][0]["state"] = "NEEDS_APPROVAL"
        admission = self.admission(manifest)
        queue = self.write(manifest)
        self.assertFalse(queue.run("generated", execute=True)["executed"])
        self.assertEqual(queue.run("generated", execute=True, admission=admission)["status"], "SUCCEEDED")

    def test_unknown_event_commands_and_shells_rejected(self):
        cases = []
        manifest = self.manifest()
        manifest["events"] = [{"command": [sys.executable, "-c", "print('forged')"]}]
        cases.append(manifest)
        manifest = self.manifest()
        manifest["tasks"][0]["event_command"] = [sys.executable, "-c", "print('forged')"]
        cases.append(manifest)
        manifest = self.manifest()
        manifest["tasks"][0]["command"] = ["/bin/sh", "-c", "touch forged"]
        cases.append(manifest)
        for index, manifest in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(ManifestError):
                    self.write(manifest)

    def test_literal_shell_characters_are_never_expanded(self):
        literal = "$(touch forbidden) ; $HOME > forbidden"
        self.worker.write_text("from pathlib import Path\nimport sys\nPath('result.txt').write_text(sys.argv[1])\n")
        manifest = self.manifest()
        manifest["tasks"][0].update(command=[sys.executable, "worker.py", literal], outputs=["result.txt"],
                                   acceptance_commands=[[sys.executable, "-c", "from pathlib import Path; import sys; assert Path('result.txt').read_text()==sys.argv[1]", literal]])
        queue = self.write(manifest)
        self.assertEqual(queue.run("generated", execute=True)["status"], "SUCCEEDED")
        self.assertFalse((self.source / "forbidden").exists())

    def test_cwd_and_output_symlink_escapes_are_blocked_before_execution(self):
        outside = self.base / "outside"
        outside.mkdir()
        (self.source / "escape").symlink_to(outside, target_is_directory=True)
        for field, value in (("cwd", "escape"), ("outputs", ["escape/result.txt"])):
            with self.subTest(field=field):
                manifest = self.manifest()
                manifest["tasks"][0][field] = value
                queue = self.write(manifest)
                self.assertTrue(queue.status()["invalidated"])
                self.assertFalse(queue.run("generated", execute=True)["executed"])
                self.run_root = self.base / "run-next"
        self.assertFalse((self.source / "counter.txt").exists())

    def test_stdout_and_stderr_logs_are_durable_and_bounded(self):
        self.worker.write_text("import os\nfrom pathlib import Path\nos.write(1,b'x'*10000)\nos.write(2,b'y'*10000)\nPath('result.txt').write_text('GENERATED fixture result')\nPath('counter.txt').write_text('1')\n")
        queue = self.write(self.manifest(max_log_bytes=128))
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "SUCCEEDED")
        command = result["attempts"][0]["commands"][0]
        for stream in ("stdout", "stderr"):
            self.assertTrue(command[stream + "_truncated"])
            self.assertEqual(command[stream + "_bytes"], 10000)
            self.assertEqual((self.run_root / command[stream + "_log"]).stat().st_size, 128)
        self.assertTrue(Queue(self.manifest_path, self.run_root).run("generated", execute=True)["reused"])

    def test_modified_input_during_execution_cannot_succeed(self):
        self.worker.write_text("from pathlib import Path\nPath('config.json').write_text('changed')\nPath('result.txt').write_text('GENERATED fixture result')\nPath('counter.txt').write_text('1')\n")
        queue = self.write(self.manifest())
        result = queue.run("generated", execute=True)
        self.assertEqual(result["attempts"][0]["status"], "FAILED")
        self.assertEqual(result["attempts"][0]["failure_type"], "gate")
        self.assertTrue(queue.status()["invalidated"])
        self.assertFalse(queue.run("generated", execute=True)["executed"])

    def test_invalid_declarations_are_rejected(self):
        cases = []
        for field, value in (("cwd", "../outside"), ("max_attempts", 3), ("dependencies", ["unknown"]),
                             ("acceptance_commands", []), ("command", "python worker.py")):
            manifest = self.manifest()
            manifest["tasks"][0][field] = value
            cases.append(manifest)
        manifest = self.manifest(max_tasks=0)
        cases.append(manifest)
        manifest = self.manifest()
        manifest["tasks"][0].update(kind="scientific", max_attempts=2)
        cases.append(manifest)
        manifest = self.manifest()
        manifest["tasks"][0]["dependencies"] = ["generated"]
        cases.append(manifest)
        for index, manifest in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(ManifestError):
                    self.write(manifest)

    def test_execution_flag_requires_boolean_true(self):
        queue = self.write(self.manifest())
        with self.assertRaises(QueueError):
            queue.run("generated", execute="false")
        self.assertFalse((self.source / "result.txt").exists())

    def test_missing_output_is_terminal_gate_failure(self):
        manifest = self.manifest()
        manifest["tasks"][0].update(outputs=["never-created"], max_attempts=2, retry_on=["exit", "timeout"])
        queue = self.write(manifest)
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual(result["attempts"][0]["failure_type"], "gate")
        self.assertFalse(queue.run("generated", execute=True)["executed"])

    def test_cli_validate_default_dry_run_and_explicit_execution(self):
        self.write(self.manifest())
        prefix = [sys.executable, "-m", "tools.durable_queue.queue"]
        for args in (["validate", str(self.manifest_path)], ["run", str(self.manifest_path), str(self.run_root), "generated"]):
            result = subprocess.run(prefix + args, check=True, capture_output=True, text=True)
            self.assertFalse(json.loads(result.stdout)["executed"])
        self.assertFalse((self.source / "result.txt").exists())
        result = subprocess.run(prefix + ["run", str(self.manifest_path), str(self.run_root), "generated", "--execute"],
                                check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout)["status"], "SUCCEEDED")

    # ---- R1: single lock ownership (GENERATED software evidence; local filesystem only) ----

    def test_run_owns_one_lock_descriptor_without_nested_probe(self):
        queue = self.write(self.manifest())
        result, opened = _lock_opens(lambda: queue.run("generated", execute=True))
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(len(opened), 1, opened)
        reused, opened = _lock_opens(lambda: queue.run("generated", execute=True))
        self.assertTrue(reused["reused"])
        self.assertEqual(len(opened), 1, opened)

    def test_status_inside_owned_claim_reports_active_without_reopening(self):
        queue = self.write(self.manifest())
        other = Queue(self.manifest_path, self.run_root)
        with queue._lock():
            report, opened = _lock_opens(queue.status)
            self.assertTrue(report["claim_active"])
            self.assertEqual(opened, [])
            second, opened = _lock_opens(other.status)
            self.assertTrue(second["claim_active"])
            self.assertEqual(opened, [])
            with self.assertRaisesRegex(QueueError, "Nested queue claim"):
                with other._lock():
                    pass
        report, opened = _lock_opens(queue.status)
        self.assertFalse(report["claim_active"])
        self.assertEqual(len(opened), 1)

    def test_external_status_never_changes_task_state(self):
        queue = self.write(self.manifest())
        before = (self.run_root / "state.json").read_bytes()
        self.assertEqual(queue.status()["tasks"]["generated"]["status"], "READY")
        self.assertEqual((self.run_root / "state.json").read_bytes(), before)

    # ---- R2: output ownership and attempt-bound freshness (GENERATED software evidence) ----

    def test_stale_output_is_not_accepted_after_a_successful_command(self):
        (self.source / "result.txt").write_text("GENERATED fixture result")
        (self.source / "counter.txt").write_text("stale")
        self.worker.write_text("pass\n")  # succeeds without producing anything
        queue = self.write(self.manifest())
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "BLOCKED_SOURCE")
        self.assertIn("PREEXISTING_OUTPUT", result["reason"])
        self.assertFalse(result["executed"])
        self.assertEqual(queue.status()["tasks"]["generated"]["attempts"], [])
        self.assertEqual((self.source / "counter.txt").read_text(), "stale")
        self.assertFalse((self.source / ".tmem-output-leases" / "result.txt.lease.json").exists())

    def test_separate_run_roots_cannot_write_the_same_outputs(self):
        first = self.write(self.manifest())
        self.assertEqual(first.run("generated", execute=True)["status"], "SUCCEEDED")
        output = self.source / "result.txt"
        before = output.stat().st_mtime_ns, output.read_bytes()
        second = Queue(self.manifest_path, self.base / "run-other")
        result = second.run("generated", execute=True)
        self.assertEqual(result["status"], "BLOCKED_SOURCE")
        self.assertIn("OUTPUT_OWNED_BY_OTHER_RUN", result["reason"])
        self.assertEqual((self.source / "counter.txt").read_text(), "1")
        self.assertEqual(before, (output.stat().st_mtime_ns, output.read_bytes()))
        self.assertTrue(first.run("generated", execute=True)["reused"])

    def test_path_aliases_resolve_to_one_owner(self):
        (self.source / "sub").mkdir()
        writer = self.source / "write.py"
        writer.write_text("import sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text('GENERATED alias output')\n")
        (self.base / "alias").symlink_to(self.source, target_is_directory=True)

        def manifest(source_root, cwd, output, script):
            return {"schema_version": 1, "queue_id": "generated-alias", "source_root": source_root,
                    "budget_seconds": 10, "max_tasks": 1, "inputs": [{"path": script, "sha256": hashlib.sha256(writer.read_bytes()).hexdigest()}],
                    "tasks": [{"id": "generated", "kind": "fixture", "state": "READY", "dependencies": [], "cwd": cwd,
                               "command": [sys.executable, str(writer), output],
                               "acceptance_commands": [[sys.executable, "-c", "from pathlib import Path; import sys; assert Path(sys.argv[1]).read_text() == 'GENERATED alias output'", output]],
                               "outputs": [output], "timeout_seconds": 2}]}

        cases = [("A", "source", ".", "sub/r.txt", "write.py"),           # owner
                 ("B", "alias", ".", "sub/r.txt", "write.py"),            # aliased source_root
                 ("C", str(self.source / "sub"), ".", "r.txt", "../write.py")]  # nested source_root
        results = {}
        for name, root, cwd, output, script in cases:
            path = self.base / f"manifest-{name}.json"
            body = manifest(root, cwd, output, script)
            if name == "C":
                body["inputs"] = []
            path.write_text(json.dumps(body))
            results[name] = Queue(path, self.base / f"run-{name}").run("generated", execute=True)
        self.assertEqual(results["A"]["status"], "SUCCEEDED")
        for name in ("B", "C"):
            self.assertEqual(results[name]["status"], "BLOCKED_SOURCE", results[name])
            self.assertIn("OUTPUT_OWNED_BY_OTHER_RUN", results[name]["reason"])
            self.assertFalse(results[name]["executed"])

    def test_concurrent_run_roots_cannot_both_claim_outputs(self):
        self.worker.write_text("from pathlib import Path\nimport time\nPath('started').write_text('GENERATED')\ntime.sleep(.6)\nPath('result.txt').write_text('GENERATED fixture result')\nPath('counter.txt').write_text('1')\n")
        self.write(self.manifest())
        process = multiprocessing.get_context("fork").Process(target=_run_fixture_queue, args=(self.manifest_path, self.run_root))
        process.start()
        try:
            deadline = time.monotonic() + 3
            while not (self.source / "started").exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue((self.source / "started").exists())
            result = Queue(self.manifest_path, self.base / "run-other").run("generated", execute=True)
            self.assertEqual(result["status"], "BLOCKED_SOURCE")
            self.assertIn("OUTPUT_OWNED_BY_OTHER_RUN", result["reason"])
            process.join(4)
            self.assertEqual(process.exitcode, 0)
            self.assertEqual(Queue(self.manifest_path, self.run_root).status()["tasks"]["generated"]["status"], "SUCCEEDED")
            self.assertEqual((self.source / "counter.txt").read_text(), "1")
        finally:
            if process.is_alive():
                process.terminate()
                process.join(2)

    def test_interrupted_ownership_stays_with_the_interrupted_run(self):
        self.worker.write_text("from pathlib import Path\nimport time\nPath('result.txt').write_text('PARTIAL')\nPath('started').write_text('GENERATED')\ntime.sleep(5)\n")
        manifest = self.manifest()
        manifest["tasks"][0]["timeout_seconds"] = .5
        queue = self.write(manifest)
        process = multiprocessing.get_context("fork").Process(target=_run_fixture_queue, args=(self.manifest_path, self.run_root))
        process.start()
        worker_pid = None
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                attempts = json.loads((self.run_root / "state.json").read_text())["tasks"]["generated"]["attempts"]
                if (self.source / "started").exists() and attempts and attempts[0].get("process"):
                    worker_pid = attempts[0]["process"]["pid"]
                    break
                time.sleep(.01)
            self.assertIsNotNone(worker_pid)
            process.kill()  # executor dies holding its output leases
            process.join(2)
            time.sleep(.6)  # the child's own deadline guard ends it
            lease = self.source / ".tmem-output-leases" / "result.txt.lease.json"
            lease_bytes = lease.read_bytes()
            other = Queue(self.manifest_path, self.base / "run-other").run("generated", execute=True)
            self.assertEqual(other["status"], "BLOCKED_SOURCE")
            self.assertIn("OUTPUT_OWNED_BY_OTHER_RUN", other["reason"])
            resumed = queue.run("generated", execute=True)
            self.assertFalse(resumed["executed"])
            self.assertEqual(resumed["status"], "STOPPED")
            self.assertEqual((self.source / "result.txt").read_text(), "PARTIAL")
            self.assertEqual(lease.read_bytes(), lease_bytes)
        finally:
            if process.is_alive():
                process.kill()
                process.join(2)
            if worker_pid is not None:
                try:
                    os.killpg(worker_pid, 9)
                except ProcessLookupError:
                    pass

    def test_unreadable_or_foreign_lease_blocks_and_is_preserved(self):
        leases = self.source / ".tmem-output-leases"
        leases.mkdir()
        (leases / ".lease-tmp-GENERATEDstray").write_text("not a lease")  # abandoned temp file does not count
        corrupt = leases / "result.txt.lease.json"
        corrupt.write_text("{not json")
        queue = self.write(self.manifest())
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "BLOCKED_SOURCE")
        self.assertIn("OUTPUT_LEASE_UNVERIFIABLE", result["reason"])
        self.assertEqual(corrupt.read_text(), "{not json")
        self.assertFalse((self.source / "result.txt").exists())
        self.assertFalse((leases / "counter.txt.lease.json").exists())  # incomplete set released; nothing ran

    def retry_manifest(self, second_attempt_writes_result=True):
        tail = "Path('result.txt').write_text('GENERATED fixture result')\n" if second_attempt_writes_result else ""
        self.worker.write_text("from pathlib import Path\np=Path('attempt-state.txt')\nn=int(p.read_text())+1 if p.exists() else 1\np.write_text(str(n))\n"
                               "if n==1:\n    Path('result.txt').write_text('PARTIAL from attempt 1')\n    raise SystemExit(2)\n"
                               "Path('counter.txt').write_text(str(n))\n" + tail)
        manifest = self.manifest()
        manifest["tasks"][0].update(max_attempts=2, retry_on=["exit"])
        return self.write(manifest)

    def test_retry_preserves_partial_output_owned_by_failed_attempt(self):
        queue = self.retry_manifest()
        first = queue.run("generated", execute=True)
        self.assertEqual(first["status"], "FAILED")
        observed = first["attempts"][0]["post_attempt_outputs"]["result.txt"]
        self.assertTrue(observed["present"])
        second = queue.run("generated", execute=True)
        self.assertEqual(second["status"], "SUCCEEDED", second)
        prepared = second["attempts"][1]["pre_attempt_outputs"]["result.txt"]
        self.assertEqual(prepared["state"], "preserved_from_attempt")
        self.assertEqual((prepared["sha256"], prepared["st_ino"]), (observed["sha256"], observed["st_ino"]))
        self.assertEqual(Path(prepared["preserved_path"]).read_text(), "PARTIAL from attempt 1")
        self.assertEqual((self.source / "result.txt").read_text(), "GENERATED fixture result")
        self.assertEqual(second["attempts"][1]["pre_attempt_outputs"]["counter.txt"]["state"], "absent")

    def test_retry_refuses_partial_output_changed_after_failed_attempt(self):
        queue = self.retry_manifest()
        self.assertEqual(queue.run("generated", execute=True)["status"], "FAILED")
        (self.source / "result.txt").write_text("CHANGED by someone else")
        result = queue.run("generated", execute=True)
        self.assertEqual(result["status"], "BLOCKED_SOURCE")
        self.assertIn("OUTPUT_CHANGED_SINCE_FAILED_ATTEMPT", result["reason"])
        self.assertEqual(len(queue.status()["tasks"]["generated"]["attempts"]), 1)
        self.assertEqual((self.source / "result.txt").read_text(), "CHANGED by someone else")

    def test_retry_cannot_succeed_on_a_preserved_partial_output(self):
        queue = self.retry_manifest(second_attempt_writes_result=False)
        self.assertEqual(queue.run("generated", execute=True)["status"], "FAILED")
        second = queue.run("generated", execute=True)
        self.assertEqual(second["status"], "FAILED")
        self.assertEqual(second["attempts"][1]["failure_type"], "gate")
        self.assertFalse((self.source / "result.txt").exists())

    def test_success_is_bound_to_its_attempt_and_resume_is_unchanged(self):
        self.worker.write_text("import os\nfrom pathlib import Path\nPath('result.txt').write_text('GENERATED fixture result')\nPath('counter.txt').write_text(os.environ['TMEM_QUEUE_ATTEMPT_NONCE'])\n")
        queue = self.write(self.manifest())
        first = queue.run("generated", execute=True)
        self.assertEqual(first["status"], "SUCCEEDED")
        attempt = first["attempts"][0]
        self.assertEqual((self.source / "counter.txt").read_text(), attempt["attempt_nonce"])
        self.assertEqual(attempt["pre_attempt_outputs"], {"counter.txt": {"state": "absent"}, "result.txt": {"state": "absent"}})
        identity = attempt["output_identity"]["result.txt"]
        self.assertEqual(identity["st_ino"], os.stat(self.source / "result.txt").st_ino)
        self.assertEqual(identity["sha256"], attempt["output_sha256"]["result.txt"])
        before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in (self.source / "result.txt", self.source / "counter.txt")]
        resumed = Queue(self.manifest_path, self.run_root).run("generated", execute=True)
        self.assertTrue(resumed["reused"])
        self.assertFalse(resumed["executed"])
        self.assertEqual(len(resumed["attempts"]), 1)
        self.assertEqual(before, [(p.stat().st_mtime_ns, p.read_bytes()) for p in (self.source / "result.txt", self.source / "counter.txt")])

    def test_output_inside_lease_directory_is_rejected(self):
        manifest = self.manifest()
        manifest["tasks"][0]["outputs"] = [".tmem-output-leases/result.txt"]
        with self.assertRaises(ManifestError):
            self.write(manifest)



if __name__ == "__main__":
    unittest.main()
