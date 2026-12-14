"""GENERATED signed metadata and real subprocess reports, never lab data."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

from tools.durable_queue.continuation import advance
from tools.durable_queue.evidence import ingress_signature


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "inbox").mkdir()
        self.key = b"GENERATED_PRIVATE_INGRESS_FIXTURE_NOT_A_REAL_CREDENTIAL"
        (self.root / "key").write_bytes(self.key)
        (self.root / "worker.py").write_text(
            "import json,sys\nfrom pathlib import Path\n"
            "name=sys.argv[1]; p=Path(name+'.count')\n"
            "p.write_text(str(int(p.read_text())+1)if p.exists()else'1')\n"
            "settings=json.loads(Path('settings.json').read_text())\n"
            "if settings['fail']:raise SystemExit(1)\n"
            "rows=json.loads(Path('inbox/REVIEWER_1.json').read_text())['annotations']\n"
            "Path(name+'.json').write_text(json.dumps({'scope':'GENERATED','decisions':len(rows)}))\n")
        self.write("settings.json", {"fail": False})
        self.registry = {"schema": "tmem.reviewer.registry.v1", "mode": "generated_fixture", "reviewers": [
            {"id": person, "approved": True, "independent": True, "authority_reference": "GENERATED_AUTHORITY",
             "roles": ["reference"], "scopes": ["CASE", "OTHER"]} for person in ("REVIEWER_1", "REVIEWER_2")]}
        binding = {"kind": "reference", "source_sha256": "a"*64, "required_ids": ["n1"],
                   "allowed_decisions": ["MATCH", "NONE"], "allowed_exposure_states": ["GENERATED_BLINDED"]}
        self.policy = {"schema": "tmem.evidence.policy.v1", "mode": "generated_fixture", "registry": {},
                       "ingress_key_sha256": hashlib.sha256(self.key).hexdigest(),
                       "bindings": {"CASE": binding, "OTHER": copy.deepcopy(binding)},
                       "triggers": [{"task_id": "report", "scope_ids": ["CASE"]},
                                    {"task_id": "unrelated", "scope_ids": ["OTHER"]}]}
        self.artifact = {"scope_id": "CASE", "reviewer_id": "REVIEWER_1", "source_sha256": "a"*64,
                         "status": "FINAL", "fixture": True, "exposure_status": "GENERATED_BLINDED",
                         "annotations": [{"id": "n1", "decision": "MATCH"}]}
        self.event = {"schema": "tmem.evidence.event.v1", "event_id": "event-1", "kind": "reference",
                      "scope_id": "CASE", "reviewer_id": "REVIEWER_1", "source_sha256": "a"*64,
                      "artifact": {}, "fixture": True}
        self.save_event()
        self.manifest = {"schema_version": 1, "queue_id": "GENERATED_CONTINUATION", "source_root": ".",
                         "source_revision": "GENERATED_FROZEN_SOURCE", "budget_seconds": 20, "max_tasks": 2,
                         "inputs": [], "tasks": [self.task(name) for name in ("report", "unrelated")]}
        self.backlog = {"schema_version": 1, "tasks": [
            {"id": "report", "kind": "fixture", "state": "BLOCKED_REFERENCE", "acceptance_test": "GENERATED report contract"},
            {"id": "unrelated", "kind": "fixture", "state": "READY", "acceptance_test": "GENERATED unrelated contract"}]}
        self.config = {"schema": "tmem.continuation.v1", "backlog": {}, "policy": {}, "manifest": {},
                       "source_revision": "GENERATED_FROZEN_SOURCE", "task_ids": ["report", "unrelated"],
                       "inbox": "inbox", "evidence_ledger": "evidence", "run_root": "continuation", "admissions": {}}
        self.save_config()

    def task(self, name):
        return {"id": name, "kind": "fixture", "state": "READY", "dependencies": [], "cwd": ".",
                "command": [sys.executable, "worker.py", name],
                "acceptance_commands": [[sys.executable, "-c", "import json;assert json.load(open('"+name+".json'))=={'scope':'GENERATED','decisions':1}"]],
                "outputs": [name+".json", name+".count"], "timeout_seconds": 4,
                "max_attempts": 1, "retry_on": []}

    def write(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, sort_keys=True))
        return {"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def save_event(self):
        self.event["artifact"] = self.write("inbox/"+self.artifact["reviewer_id"]+".json", self.artifact)
        self.event["artifact"]["path"] = Path(self.event["artifact"]["path"]).name
        self.event["signature"] = ingress_signature(self.key, {k:v for k,v in self.event.items() if k != "signature"})
        self.write("event.json", self.event)

    def save_config(self):
        self.policy["registry"] = self.write("registry.json", self.registry)
        self.config["policy"] = self.write("policy.json", self.policy)
        self.config["backlog"] = self.write("backlog.json", self.backlog)
        self.manifest["inputs"] = [{"path": n, "sha256": hashlib.sha256((self.root/n).read_bytes()).hexdigest()}
                                   for n in ("worker.py", "settings.json", "inbox/REVIEWER_1.json")]
        self.config["manifest"] = self.write("manifest.json", self.manifest)
        self.config_sha = self.write("config.json", self.config)["sha256"]

    def call(self, execute=True):
        return advance(self.root/"config.json", self.root/"event.json", ingress_key=self.root/"key",
                       execute=execute, config_sha256=self.config_sha if execute else None)

    def test_dry_run_has_no_writes_or_quorum_claim(self):
        result = self.call(execute=False)
        self.assertEqual(result["status"], "DRY_RUN")
        self.assertFalse(result["eligible_task_ids"])
        self.assertFalse((self.root/"evidence").exists())
        self.assertFalse((self.root/"continuation").exists())

    def test_exact_generated_event_runs_only_affected_report_and_reuses(self):
        backlog_before = (self.root/"backlog.json").read_bytes()
        result = self.call()
        self.assertEqual(result["status"], "COMPLETE", result)
        self.assertEqual(result["eligible_task_ids"], ["report"])
        self.assertFalse((self.root/"unrelated.count").exists())
        report = self.root/"report.json"
        before = report.read_bytes(), report.stat().st_mtime_ns
        replay = self.call()
        self.assertTrue(replay["reused"])
        self.assertFalse(replay["executed"])
        self.assertEqual((self.root/"report.count").read_text(), "1")
        self.assertEqual(before, (report.read_bytes(), report.stat().st_mtime_ns))
        self.assertEqual(backlog_before, (self.root/"backlog.json").read_bytes())

    def test_execution_requires_independently_supplied_review_hash(self):
        with self.assertRaisesRegex(ValueError, "operator-reviewed"):
            advance(self.root/"config.json", self.root/"event.json", ingress_key=self.root/"key", execute=True)
        self.assertFalse((self.root/"report.count").exists())

    def test_unsigned_event_does_not_execute(self):
        self.event["reviewer_id"] = "REVIEWER_2"
        self.write("event.json", self.event)
        with self.assertRaisesRegex(ValueError, "authenticated ingress"):
            self.call()
        self.assertFalse((self.root/"report.count").exists())

    def test_blank_reference_does_not_execute(self):
        self.artifact["annotations"] = []
        self.save_event()
        with self.assertRaisesRegex(ValueError, "exact frozen roster"):
            self.call()

    def test_unknown_trigger_target_is_rejected(self):
        self.policy["triggers"][0]["task_id"] = "not-in-queue"
        self.save_config()
        with self.assertRaisesRegex(ValueError, "undeclared"):
            self.call()

    def test_unknown_source_scope_is_rejected(self):
        self.event["scope_id"] = self.artifact["scope_id"] = "UNKNOWN"
        self.save_event()
        with self.assertRaisesRegex(ValueError, "frozen policy"):
            self.call()

    def test_changed_manifest_is_rejected(self):
        self.write("manifest.json", {"tampered": True})
        with self.assertRaisesRegex(ValueError, "Pinned continuation input changed"):
            self.call()

    def test_writable_state_directories_must_not_overlap(self):
        for inbox, ledger, run_root in [("continuation/events", "evidence", "continuation"),
                                        ("inbox", "continuation/evidence", "continuation"),
                                        ("inbox", "evidence", "evidence/continuation")]:
            with self.subTest(inbox=inbox, ledger=ledger, run_root=run_root):
                self.config.update(inbox=inbox, evidence_ledger=ledger, run_root=run_root)
                self.config_sha = self.write("config.json", self.config)["sha256"]
                with self.assertRaisesRegex(ValueError, "must not overlap"):
                    self.call()

    def test_control_file_cannot_be_placed_in_writable_inbox(self):
        policy_pin = self.write("inbox/policy.json", self.policy)
        self.config["policy"] = policy_pin
        self.config_sha = self.write("config.json", self.config)["sha256"]
        with self.assertRaisesRegex(ValueError, "control files"):
            self.call()

    def test_private_ingress_key_cannot_be_in_run_root(self):
        (self.root/"continuation").mkdir()
        key = self.root/"continuation/key"
        key.write_bytes(self.key)
        with self.assertRaisesRegex(ValueError, "outside the continuation run root"):
            advance(self.root/"config.json", self.root/"event.json", ingress_key=key,
                    execute=True, config_sha256=self.config_sha)

    def test_blocked_manifest_needs_review_instead_of_state_change(self):
        self.manifest["tasks"][0].update(state="BLOCKED_REFERENCE", reason="GENERATED unresolved contract")
        self.save_config()
        before = (self.root/"manifest.json").read_bytes()
        result = self.call()
        self.assertEqual(result["status"], "NEEDS_REVIEWED_MANIFEST")
        self.assertFalse(result["executed"])
        self.assertEqual(before, (self.root/"manifest.json").read_bytes())

    def test_unapproved_science_does_not_execute(self):
        self.manifest["tasks"][0]["kind"] = "scientific"
        self.save_config()
        result = self.call()
        self.assertEqual(result["tasks"]["report"]["queue_status"], "NEEDS_APPROVAL")
        self.assertFalse(result["executed"])

    def test_edited_receipt_cannot_promote_blocked_manifest_to_complete(self):
        self.manifest["tasks"][0].update(state="BLOCKED_REFERENCE", reason="GENERATED unresolved contract")
        self.save_config()
        self.assertEqual(self.call()["status"], "NEEDS_REVIEWED_MANIFEST")
        path = next((self.root/"continuation/events").glob("*.json"))
        forged = json.loads(path.read_text())
        forged["status"] = "COMPLETE"
        path.write_text(json.dumps(forged))
        with self.assertRaisesRegex(ValueError, "differs from the bound queue state"):
            self.call()
        self.assertFalse((self.root/"report.count").exists())

    def test_failed_attempt_is_not_retried_after_partial_closeout(self):
        self.write("settings.json", {"fail": True})
        self.manifest["tasks"][0].update(max_attempts=2, retry_on=["exit"])
        self.save_config()
        self.assertEqual(self.call()["status"], "INCOMPLETE")
        for receipt in (self.root/"continuation/events").glob("*.json"):
            receipt.unlink()  # Simulate crash after queue receipt but before dispatch closeout.
        result = self.call()
        self.assertEqual(result["tasks"]["report"]["attempts"], 1)
        self.assertFalse(result["executed"])
        self.assertEqual((self.root/"report.count").read_text(), "1")

    def test_disagreement_never_executes(self):
        self.policy["bindings"]["CASE"]["required_reviewers"] = 2
        self.save_config()
        self.assertEqual(self.call()["status"], "WAITING_EVIDENCE")
        self.event.update(event_id="event-2", reviewer_id="REVIEWER_2")
        self.artifact["reviewer_id"] = "REVIEWER_2"
        self.artifact["annotations"][0]["decision"] = "NONE"
        self.save_event()
        result = self.call()
        self.assertEqual(result["status"], "WAITING_EVIDENCE")
        self.assertEqual(result["blocked_triggers"][0]["reasons"][0]["reason"], "NEEDS_ADJUDICATION")
        self.assertFalse((self.root/"report.count").exists())


if __name__ == "__main__":
    unittest.main()
