"""Generated software fixtures only; no NIH, scientific inputs or scheduler used."""
from __future__ import annotations

import contextlib
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.durable_queue import nih_batch

from tools.durable_queue.nih_batch import BatchError, prepare, submit, worker, collect, reconcile, submit_collector
from tools.durable_queue.queue import Queue, canonical_sha256, task_definition_sha256, inputs_sha256


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")
    return path


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.program = self.source / "generated_worker.py"
        self.program.write_text("from pathlib import Path\nimport sys\np=Path(sys.argv[1]); p.write_text('GENERATED fixture output\\n')\n")
        subprocess.run(["git", "init", "-q", str(self.source)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.source), "add", "generated_worker.py"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Generated Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "generated fixture"], check=True, capture_output=True)
        revision = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        self.manifest = {"schema_version": 1, "queue_id": "generated-nih-test", "source_root": str(self.source),
                         "source_revision": revision, "budget_seconds": 10, "max_tasks": 3,
                         "inputs": [{"path": "generated_worker.py", "sha256": digest(self.program)}],
                         "tasks": [self.task("a"), self.task("b", ["a"]), self.task("c")]}
        self.manifest_path = dump(self.source / "manifest.json", self.manifest)
        self.profile = {"partition": "GENERATED_NOT_NIH", "cpus": 1, "memory_mb": 512, "walltime_seconds": 60,
                        "concurrency": 2, "max_tasks": 3, "max_cpu_seconds": 600}
        self.batch = self.root / "batch"

    def task(self, name, dependencies=None):
        return {"id": name, "kind": "fixture", "state": "READY", "dependencies": dependencies or [],
                "command": [sys.executable, str(self.source / "generated_worker.py"), name + ".txt"],
                "acceptance_commands": [[sys.executable, "-c", "from pathlib import Path; assert Path(" + repr(name + ".txt") + ").read_text() == 'GENERATED fixture output\\n'"]],
                "outputs": [name + ".txt"], "cwd": ".", "timeout_seconds": 2, "max_attempts": 1, "retry_on": []}

    def stage(self, **kwargs):
        dump(self.manifest_path, self.manifest)
        return prepare(self.manifest_path, self.batch, self.profile, **kwargs)

    def review(self):
        path = self.root / "review.json"
        dump(path, {"schema": "tmem.nih.batch.review.v1", "plan_sha256": digest(self.batch / "PLAN.json"),
                    "approved": True, "approved_by": "GENERATED_REVIEWER", "approval_reference": "GENERATED_TEST_ONLY"})
        return path, digest(path)

    def admit(self):
        review, sha = self.review()
        scheduler, _ = self.scheduler()
        return submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=scheduler)

    def scheduler(self, fail=False):
        counter = self.root / "calls.txt"
        path = self.root / "generated_sbatch.py"
        path.write_text("#!" + sys.executable + "\nfrom pathlib import Path\nimport sys\np=Path(" + repr(str(counter)) + ")\nn=int(p.read_text())+1 if p.exists() else 1\np.write_text(str(n))\n" + ("print('ambiguous'); sys.exit(1)\n" if fail else "print(str(12300+n))\n"))
        path.chmod(0o700)
        return str(path), counter

    def test_dependency_components_and_total_budget_are_bound(self):
        result = self.stage()
        plan = json.loads(Path(result["plan_path"]).read_text())
        self.assertEqual(plan["components"], [["a", "b"], ["c"]])
        self.assertEqual(plan["task_budget_seconds"], 6)
        self.assertLessEqual(plan["task_budget_seconds"], plan["manifest_budget_seconds"])
        self.assertEqual(prepare(self.manifest_path, self.batch, self.profile), result)

    def test_dry_submit_never_invokes_scheduler(self):
        self.stage()
        review, sha = self.review()
        result = submit(self.batch / "PLAN.json", review, sha, sbatch="/MISSING/SCHEDULER")
        self.assertFalse(result["submitted"])
        self.assertFalse((self.batch / "ARRAY_INTENT.json").exists())
        self.assertIn("--export=NONE", result["array_argv"])

    def test_generated_scheduler_submit_once_afterany_and_reuse(self):
        self.stage()
        review, sha = self.review()
        scheduler, counter = self.scheduler()
        result = submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=scheduler)
        self.assertEqual(result["array_job_id"], "12301")
        self.assertEqual(result["collector_dependency"], "afterany:12301")
        self.assertEqual(counter.read_text(), "2")
        self.assertTrue(submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=scheduler)["reused"])
        self.assertEqual(counter.read_text(), "2")

    def test_ambiguous_submission_retains_intent_and_never_repeats(self):
        self.stage()
        review, sha = self.review()
        scheduler, counter = self.scheduler(fail=True)
        with self.assertRaises(BatchError):
            submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=scheduler)
        self.assertTrue((self.batch / "ARRAY_INTENT.json").exists())
        with self.assertRaisesRegex(BatchError, "reconciliation"):
            submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=scheduler)
        self.assertEqual(counter.read_text(), "1")

    def test_review_must_bind_exact_plan_and_operator_hash(self):
        self.stage()
        review, sha = self.review()
        with self.assertRaisesRegex(BatchError, "review hash"):
            submit(self.batch / "PLAN.json", review, "a" * 64)
        value = json.loads(review.read_text()); value["plan_sha256"] = "b" * 64; dump(review, value)
        with self.assertRaisesRegex(BatchError, "exact plan"):
            submit(self.batch / "PLAN.json", review, digest(review))

    def test_generated_worker_collector_and_unchanged_success_reuse(self):
        self.stage()
        plan = self.batch / "PLAN.json"
        self.admit()
        first = worker(plan, 0)
        self.assertEqual(first["status"], "PASS")
        before = (self.source / "a.txt").stat().st_mtime_ns
        self.assertTrue(worker(plan, 0)["reused"])
        self.assertEqual((self.source / "a.txt").stat().st_mtime_ns, before)
        self.assertEqual(worker(plan, 1)["status"], "PASS")
        result = collect(plan)
        self.assertEqual(result["counts"], {"SUCCESS": 3})
        self.assertFalse(result["scientific_accuracy_claim"])
        self.assertEqual(collect(plan), result)

    def test_collector_records_missing_worker_without_pretending_success(self):
        self.stage()
        self.admit()
        worker(self.batch / "PLAN.json", 0)
        result = collect(self.batch / "PLAN.json")
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["counts"], {"SUCCESS": 2, "MISSING": 1})
        self.assertFalse((self.source / "c.txt").exists())

    def test_tampered_output_blocks_worker_reuse_and_collector(self):
        self.stage()
        plan = self.batch / "PLAN.json"
        self.admit()
        worker(plan, 0)
        (self.source / "a.txt").write_text("TAMPER")
        with self.assertRaises(BatchError):
            worker(plan, 0)
        result = collect(plan)
        self.assertEqual(result["counts"], {"FAILED": 2, "MISSING": 1})

    def test_failed_prerequisite_and_changed_receipt_stop_before_execution(self):
        receipt = dump(self.root / "prerequisite.json", {"status": "PASS", "exit_code": 0, "scope": "GENERATED"})
        self.stage(prerequisite_paths=[receipt])
        dump(receipt, {"status": "FAIL", "exit_code": 1})
        with self.assertRaisesRegex(BatchError, "Pinned file"):
            worker(self.batch / "PLAN.json", 0)
        self.assertFalse((self.source / "a.txt").exists())

    def test_global_deadline_and_scheduler_cpu_budgets_cannot_multiply(self):
        self.manifest["budget_seconds"] = 5
        with self.assertRaisesRegex(BatchError, "single reviewed"):
            self.stage()
        self.manifest["budget_seconds"] = 10
        self.profile["max_cpu_seconds"] = 100
        with self.assertRaisesRegex(BatchError, "allocation"):
            self.stage()

    def test_concurrency_and_unknown_resource_fields_rejected(self):
        self.profile["concurrency"] = 5
        with self.assertRaises(BatchError): self.stage()
        self.profile["concurrency"] = 2
        self.profile["command"] = "UNREVIEWED"
        with self.assertRaises(BatchError): self.stage()

    def test_tracked_source_change_and_new_revision_stop(self):
        self.stage()
        self.program.write_text("raise Exception('CHANGED')\n")
        with self.assertRaisesRegex(BatchError, "clean tracked"):
            worker(self.batch / "PLAN.json", 0)

    def test_scientific_task_needs_exact_pinned_admission_no_automatic_retry(self):
        self.manifest["tasks"][0]["kind"] = "scientific"
        with self.assertRaisesRegex(BatchError, "admission"):
            self.stage()
        task = self.manifest["tasks"][0]
        admission = {"schema_version": 1, "queue_id": self.manifest["queue_id"], "task_id": task["id"],
                     "task_definition_sha256": task_definition_sha256(task), "inputs_sha256": inputs_sha256(self.manifest),
                     "approved": True, "approved_by": "GENERATED_ONLY", "approval_reference": "GENERATED_TEST", "evidence": "GENERATED_NOT_BIOLOGICAL"}
        task["authorization_sha256"] = canonical_sha256(admission)
        path = dump(self.root / "admission.json", admission)
        self.stage(admissions={"a": path})
        self.admit()
        result = worker(self.batch / "PLAN.json", 0)
        self.assertEqual(result["tasks"]["a"]["status"], "SUCCEEDED")
        self.assertEqual(result["automatic_retries"], 0)

    def test_crash_after_failed_attempt_never_spends_manifest_retry(self):
        task = self.manifest["tasks"][0]
        task["command"] = [sys.executable, "-c", "from pathlib import Path; p=Path('attempt_count.txt'); p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); raise SystemExit(7)"]
        task.update(max_attempts=2, retry_on=["exit"])
        self.stage()
        self.admit()
        queue = Queue(self.manifest_path, self.batch / "queue_runs" / "component-0000")
        first = queue.run("a", execute=True)
        self.assertEqual(first["status"], "FAILED")
        self.assertTrue(first["retry_eligible"])
        self.assertFalse((self.batch / "workers" / "component-0000.json").exists())
        resumed = worker(self.batch / "PLAN.json", 0)
        self.assertEqual((self.source / "attempt_count.txt").read_text(), "1")
        self.assertEqual(len(queue.status()["tasks"]["a"]["attempts"]), 1)
        self.assertTrue(resumed["tasks"]["a"]["batch_resume_stop"])
        self.assertFalse(resumed["tasks"]["a"]["retry_eligible"])
        self.assertEqual(resumed["tasks"]["b"]["status"], "BLOCKED_SOURCE")
        self.assertEqual(collect(self.batch / "PLAN.json")["counts"], {"FAILED": 1, "BLOCKED": 1, "MISSING": 1})

    def test_package_bootstraps_are_pinned_outside_scientific_source_root(self):
        launcher = self.root / "launcher" / "tools" / "durable_queue"
        launcher.mkdir(parents=True)
        module_path = launcher / "nih_batch.py"
        module_path.write_text("# GENERATED launcher metadata fixture\n")
        (launcher / "queue.py").write_text("# GENERATED queue metadata fixture\n")
        init = launcher / "__init__.py"
        init.write_text("# GENERATED bootstrap fixture\n")
        tools_init = launcher.parent / "__init__.py"
        tools_init.write_text("# GENERATED outer bootstrap fixture\n")
        with patch.object(nih_batch, "__file__", str(module_path)):
            self.stage()
        plan_path = self.batch / "PLAN.json"
        plan = json.loads(plan_path.read_text())
        self.assertNotEqual(plan["source_root"], plan["code_root"])
        pinned = {Path(pin["path"]) for pin in plan["code_pins"]}
        self.assertIn(init, pinned)
        self.assertIn(tools_init, pinned)
        for target in (init, tools_init):
            original = target.read_bytes()
            target.write_text("# CHANGED bootstrap fixture\n")
            with self.assertRaisesRegex(BatchError, "Pinned file"):
                worker(plan_path, 0)
            target.write_bytes(original)
        self.assertFalse((self.source / "a.txt").exists())

    def test_worker_requires_reviewed_plan_not_just_staged_files(self):
        self.stage()
        with self.assertRaisesRegex(BatchError, "operator-reviewed"):
            worker(self.batch / "PLAN.json", 0)
        self.assertFalse((self.source / "a.txt").exists())

    def test_mutated_plan_and_script_cannot_change_submitted_work(self):
        self.stage()
        self.admit()
        path = self.batch / "PLAN.json"
        value = json.loads(path.read_text()); value["profile"]["concurrency"] = 1; dump(path, value)
        with self.assertRaisesRegex(BatchError, "Plan changed"):
            worker(path, 0)
        self.assertFalse((self.source / "a.txt").exists())

    def test_script_tamper_and_raw_image_inputs_are_rejected(self):
        self.stage()
        path = self.batch / "worker.sbatch"
        path.write_text(path.read_text() + "echo UNREVIEWED\n")
        review, sha = self.review()
        with self.assertRaisesRegex(BatchError, "Pinned file"):
            submit(self.batch / "PLAN.json", review, sha)
        image = self.source / "raw.nd2"; image.write_bytes(b"GENERATED_NOT_REAL_IMAGE")
        self.manifest["inputs"].append({"path": "raw.nd2", "sha256": digest(image)})
        with self.assertRaisesRegex(BatchError, "not raw images"):
            self.stage()

    def test_forged_admission_rejected_even_when_dependency_would_block(self):
        task = self.manifest["tasks"][1]
        task["kind"] = "scientific"
        task["authorization_sha256"] = "a" * 64
        admission = {"schema_version": 1, "queue_id": self.manifest["queue_id"], "task_id": task["id"],
                     "task_definition_sha256": task_definition_sha256(task), "inputs_sha256": inputs_sha256(self.manifest),
                     "approved": True, "approved_by": "FORGED", "approval_reference": "FORGED", "evidence": "FORGED"}
        path = dump(self.root / "admission.json", admission)
        with self.assertRaisesRegex(BatchError, "Admission rejected"):
            self.stage(admissions={"b": path})

    # ---- R3: failure-aware collection and bounded reconciliation --------------------------
    # GENERATED software evidence only: fake sbatch/squeue/sacct executables, no scheduler,
    # no NIH access, no scientific inputs.

    def fake_tool(self, name, responses):
        config = self.root / f"{name}.responses.json"
        config.write_text(json.dumps(responses))
        log = self.root / f"{name}.calls.jsonl"
        path = self.root / f"fake_{name}.py"
        path.write_text("#!" + sys.executable + "\nimport json,sys,time\nfrom pathlib import Path\n"
                        f"log=Path({str(log)!r})\ncalls=log.read_text().splitlines() if log.exists() else []\n"
                        f"resp=json.loads(Path({str(config)!r}).read_text())\nr=resp[min(len(calls),len(resp)-1)]\n"
                        "with log.open('a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')\n"
                        "time.sleep(r.get('sleep',0))\nsys.stdout.write(r.get('stdout',''))\nsys.stderr.write(r.get('stderr',''))\nsys.exit(r.get('rc',0))\n")
        path.chmod(0o700)
        return str(path), log

    def set_responses(self, name, responses):
        (self.root / f"{name}.responses.json").write_text(json.dumps(responses))

    @staticmethod
    def calls(log):
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def row(self, intent, job, **override):
        value = json.loads((self.batch / f"{intent}.json").read_text())
        binding = value["binding"]
        submitted = datetime.fromisoformat(value["created_at"]).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
        fields = {"job": job, "name": binding["job_name"], "user": binding["user"], "workdir": binding["workdir"],
                  "submit": submitted, "comment": binding["comment"], "state": "PENDING"}
        fields.update(override)
        return "|".join(fields[key] for key in ("job", "name", "user", "workdir", "submit", "comment", "state")) + "\n"

    def submit_with(self, responses):
        self.stage()
        review, sha = self.review()
        sbatch, log = self.fake_tool("sbatch", responses)
        try:
            submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        except BatchError:
            pass
        return review, sha, sbatch, log

    def scheduler_views(self, squeue_rows, sacct_rows, sacct_rc=0):
        squeue, qlog = self.fake_tool("squeue", [{"stdout": "".join(squeue_rows)}])
        sacct, alog = self.fake_tool("sacct", [{"stdout": "".join(sacct_rows), "rc": sacct_rc}])
        return squeue, sacct, qlog, alog

    def test_collector_submission_failure_reconciles_then_submits_collector_once(self):
        review, sha, sbatch, log = self.submit_with([{"stdout": "12301\n"}, {"rc": 1, "stderr": "sbatch: error: GENERATED rejection"},
                                                     {"stdout": "12399\n"}])
        self.assertTrue((self.batch / "ARRAY_INTENT_RESULT.json").exists())
        self.assertTrue((self.batch / "COLLECTOR_INTENT_FAILED.json").exists())
        with self.assertRaisesRegex(BatchError, "reconciliation"):
            submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        squeue, sacct, qlog, alog = self.scheduler_views([self.row("ARRAY_INTENT", "12301")],
                                                         [self.row("ARRAY_INTENT", "12301_0", state="COMPLETED")])
        result = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual(result["outcome"], "ARRAY_ESTABLISHED_COLLECTOR_ABSENT", result)
        self.assertEqual(result["array_job_id"], "12301")
        self.assertTrue(result["permits_collector_submission"])
        self.assertEqual((len(self.calls(qlog)), len(self.calls(alog)), result["scheduler_queries"]), (1, 1, 2))
        dry = submit_collector(self.batch / "PLAN.json", review, sha, sbatch=sbatch)
        self.assertIn("--dependency=afterany:12301", dry["collector_argv"])
        self.assertEqual(len(self.calls(log)), 2)
        done = submit_collector(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        self.assertEqual((done["status"], done["collector_job_id"]), ("SUBMITTED_RECONCILED", "12399"))
        with self.assertRaises(BatchError):
            submit_collector(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        self.assertTrue(submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)["reused"])
        calls = self.calls(log)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sum(any(a.startswith("--array=") for a in call) for call in calls), 1)

    def test_collector_recovery_failure_is_never_repeated(self):
        review, sha, sbatch, log = self.submit_with([{"stdout": "12301\n"}, {"rc": 1}, {"rc": 1, "stderr": "GENERATED"}])
        squeue, sacct, _, _ = self.scheduler_views([self.row("ARRAY_INTENT", "12301")], [])
        self.assertTrue(reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)["permits_collector_submission"])
        with self.assertRaises(BatchError):
            submit_collector(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        self.assertTrue((self.batch / "COLLECTOR_RECOVERY_INTENT.json").exists())
        with self.assertRaisesRegex(BatchError, "already attempted"):
            submit_collector(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        second = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual(second["outcome"], "ARRAY_ESTABLISHED_COLLECTOR_ABSENT")
        self.assertFalse(second["permits_collector_submission"])
        self.assertEqual(len(self.calls(log)), 3)

    def test_ambiguous_array_with_multiple_matches_is_unresolved(self):
        review, sha, sbatch, log = self.submit_with([{"rc": 1, "stdout": "ambiguous"}])
        rows = [self.row("ARRAY_INTENT", "500"), self.row("ARRAY_INTENT", "501")]
        squeue, sacct, _, _ = self.scheduler_views(rows, rows)
        result = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual(result["outcome"], "UNRESOLVED_MULTIPLE_MATCHES")
        self.assertFalse(result["permits_collector_submission"])
        with self.assertRaises(BatchError):
            submit_collector(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        self.assertEqual(len(self.calls(log)), 1)

    def test_zero_and_name_only_matches_are_unresolved(self):
        self.submit_with([{"rc": 1}])
        rows = [self.row("ARRAY_INTENT", "600", user="someone-else"),
                self.row("ARRAY_INTENT", "601", submit="2001-01-01T00:00:00")]
        squeue, sacct, _, _ = self.scheduler_views(rows, rows)
        result = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual(result["outcome"], "UNRESOLVED_ZERO_MATCHES")
        self.assertEqual(result["matches"]["ARRAY_INTENT"], [])

    def test_unavailable_history_is_unresolved(self):
        review, sha, sbatch, log = self.submit_with([{"stdout": "12301\n"}, {"rc": 1}])
        squeue, sacct, _, _ = self.scheduler_views([self.row("ARRAY_INTENT", "12301")], [], sacct_rc=1)
        result = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual(result["outcome"], "UNRESOLVED_SCHEDULER_UNAVAILABLE")
        with self.assertRaises(BatchError):
            submit_collector(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)

    def test_conflicting_evidence_is_unresolved(self):
        self.submit_with([{"stdout": "12301\n"}, {"rc": 1}])
        squeue, sacct, _, _ = self.scheduler_views([self.row("ARRAY_INTENT", "12301", workdir="/elsewhere")], [])
        self.assertEqual(reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)["outcome"],
                         "UNRESOLVED_CONFLICTING")
        squeue, sacct, _, _ = self.scheduler_views([self.row("ARRAY_INTENT", "77777")], [])
        result = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual(result["outcome"], "UNRESOLVED_CONFLICTING")
        self.assertIn("differs from recorded job 12301", " ".join(result["conflicts"]))

    def test_reconciliation_is_bounded_and_too_early_is_explicit(self):
        self.submit_with([{"rc": 1}])
        squeue, sacct, qlog, alog = self.scheduler_views([], [], sacct_rc=1)
        early = reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct)
        self.assertEqual((early["outcome"], early["scheduler_queries"]), ("UNRESOLVED_TOO_EARLY", 0))
        for _ in range(2):
            self.assertEqual(reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)["outcome"],
                             "UNRESOLVED_SCHEDULER_UNAVAILABLE")
        with self.assertRaisesRegex(BatchError, "bound reached"):
            reconcile(self.batch / "PLAN.json", squeue=squeue, sacct=sacct, min_age_seconds=0)
        self.assertEqual((len(self.calls(qlog)), len(self.calls(alog))), (2, 2))

    def test_sbatch_timeout_retains_intent_and_never_repeats(self):
        self.stage()
        review, sha = self.review()
        sbatch, log = self.fake_tool("sbatch", [{"stdout": "12301\n", "sleep": 3}])
        with patch.object(nih_batch, "SBATCH_TIMEOUT_SECONDS", 1):
            with self.assertRaises(subprocess.TimeoutExpired):
                submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        self.assertTrue((self.batch / "ARRAY_INTENT.json").exists())
        self.assertFalse((self.batch / "ARRAY_INTENT_RESULT.json").exists())
        with self.assertRaisesRegex(BatchError, "reconciliation"):
            submit(self.batch / "PLAN.json", review, sha, execute=True, sbatch=sbatch)
        self.assertEqual(len(self.calls(log)), 1)

    def test_binding_failure_writes_untrusted_receipt_with_admitted_roster(self):
        receipt = dump(self.root / "prerequisite.json", {"status": "PASS", "exit_code": 0, "scope": "GENERATED"})
        self.stage(prerequisite_paths=[receipt])
        self.admit()
        worker(self.batch / "PLAN.json", 0)
        dump(receipt, {"status": "FAIL", "exit_code": 1})
        result = collect(self.batch / "PLAN.json")
        self.assertEqual((result["status"], result["failed_stage"]), ("UNTRUSTED", "UNTRUSTED_BINDINGS"))
        self.assertTrue(result["roster_trusted"])
        self.assertEqual((result["task_count"], result["denominator"], result["completed"]), (3, 3, "UNVERIFIED"))
        self.assertEqual({row["status"] for row in result["tasks"]}, {"UNVERIFIED"})
        self.assertFalse(result["permission_to_proceed"])
        self.assertFalse((self.batch / "COLLECTION.json").exists())
        self.assertTrue(Path(result["receipt"]).is_file())
        self.assertEqual(result["worker_receipts_present"], ["component-0000.json"])

    def test_changed_plan_cannot_redirect_or_supply_a_roster(self):
        self.stage()
        self.admit()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        path = self.batch / "PLAN.json"
        value = json.loads(path.read_text()); value["root"] = str(elsewhere); dump(path, value)
        result = collect(path)
        self.assertEqual((result["status"], result["failed_stage"]), ("UNTRUSTED", "UNTRUSTED_PLAN"))
        self.assertFalse(result["roster_trusted"])
        self.assertEqual((result["task_count"], result["denominator"], result["tasks"]), (None, "UNAVAILABLE", []))
        self.assertEqual(Path(result["receipt"]).parent, self.batch)
        self.assertEqual(list(elsewhere.iterdir()), [])
        value["root"] = str(self.batch); value["task_count"] = 99; dump(path, value)
        changed = collect(path)
        self.assertEqual(changed["failed_stage"], "UNTRUSTED_REVIEW")
        self.assertIsNone(changed["task_count"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(nih_batch.main(["collect", str(path)]), 1)

    def test_invalid_review_is_untrusted(self):
        self.stage()
        self.admit()
        review = self.root / "review.json"
        value = json.loads(review.read_text()); value["approved_by"] = "CHANGED_AFTER_ADMISSION"; dump(review, value)
        result = collect(self.batch / "PLAN.json")
        self.assertEqual((result["status"], result["failed_stage"], result["roster_trusted"]), ("UNTRUSTED", "UNTRUSTED_REVIEW", False))

    def test_unreadable_worker_evidence_is_failed_and_preserved(self):
        self.stage()
        self.admit()
        worker(self.batch / "PLAN.json", 0)
        worker(self.batch / "PLAN.json", 1)
        corrupt = self.batch / "workers" / "component-0000.json"
        corrupt.write_text("{GENERATED corrupt receipt")
        result = collect(self.batch / "PLAN.json")
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertEqual(result["counts"], {"FAILED": 2, "SUCCESS": 1})
        self.assertEqual(corrupt.read_text(), "{GENERATED corrupt receipt")

    def test_prior_collection_is_preserved_when_accounting_changes(self):
        self.stage()
        self.admit()
        worker(self.batch / "PLAN.json", 0)
        worker(self.batch / "PLAN.json", 1)
        self.assertEqual(collect(self.batch / "PLAN.json")["status"], "PASS")
        before = (self.batch / "COLLECTION.json").read_bytes()
        (self.source / "a.txt").write_text("TAMPER")
        result = collect(self.batch / "PLAN.json")
        self.assertEqual((result["status"], result["failed_stage"]), ("UNTRUSTED", "PRIOR_COLLECTION_CONFLICT"))
        self.assertIn("COLLECTION.json", result["existing_receipts_preserved"])
        self.assertEqual((self.batch / "COLLECTION.json").read_bytes(), before)

    def test_collector_opens_queue_state_read_only(self):
        self.stage()
        self.admit()
        worker(self.batch / "PLAN.json", 0)
        moved = self.root / "moved-queue"
        (self.batch / "queue_runs" / "component-0000").rename(moved)
        result = collect(self.batch / "PLAN.json")
        self.assertEqual(result["counts"], {"FAILED": 2, "MISSING": 1})
        self.assertIn("QUEUE_STATE_UNVERIFIABLE", result["tasks"][0]["reason"])
        self.assertFalse((self.batch / "queue_runs" / "component-0000").exists())



if __name__ == "__main__":
    unittest.main()
