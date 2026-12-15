"""GENERATED metadata fixtures; no real reviewers or biological labels."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from tools.durable_queue.evidence import assess_event, ingress_signature


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.ledger = self.root / "ledger"
        self.source = "a" * 64
        self.key = b"GENERATED_INGRESS_KEY_NOT_A_REAL_CREDENTIAL_000"
        self.key_path = self.root / "ingress.key"
        self.key_path.write_bytes(self.key)
        self.registry = {"schema": "tmem.reviewer.registry.v1", "mode": "generated_fixture", "reviewers": [
            {"id": "GENERATED_REVIEWER", "approved": True, "independent": True,
             "authority_reference": "GENERATED_TEST_AUTHORITY", "roles": ["reference", "records"], "scopes": ["CASE", "MAP"]}]}
        self.artifact = {"scope_id": "CASE", "reviewer_id": "GENERATED_REVIEWER", "source_sha256": self.source,
                         "status": "FINAL", "fixture": True, "exposure_status": "GENERATED_BLINDED",
                         "annotations": [{"id": "anchor-1", "decision": "MATCH"}, {"id": "field", "decision": "UNCERTAIN"}]}
        self.policy = {"schema": "tmem.evidence.policy.v1", "mode": "generated_fixture", "registry": {}, "ingress_key_sha256": hashlib.sha256(self.key).hexdigest(),
                       "bindings": {"CASE": {"kind": "reference", "source_sha256": self.source,
                                             "required_ids": ["anchor-1", "field"], "allowed_decisions": ["MATCH", "NONE", "UNCERTAIN"],
                                             "allowed_exposure_states": ["GENERATED_BLINDED"]}},
                       "triggers": [{"task_id": "evaluate-reference", "scope_ids": ["CASE"]}]}
        self.event = {"schema": "tmem.evidence.event.v1", "event_id": "event-1", "kind": "reference", "scope_id": "CASE",
                      "reviewer_id": "GENERATED_REVIEWER", "source_sha256": self.source, "artifact": {}, "fixture": True}
        self.save()

    def tearDown(self):
        self.temp.cleanup()

    def write(self, path, value):
        path.write_text(json.dumps(value))
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def save(self):
        self.policy["registry"] = {"path": "registry.json", "sha256": self.write(self.root / "registry.json", self.registry)}
        self.event["artifact"] = {"path": "labels.json", "sha256": self.write(self.inbox / "labels.json", self.artifact)}
        self.write(self.root / "policy.json", self.policy)
        self.event["signature"] = ingress_signature(self.key, {k: v for k, v in self.event.items() if k != "signature"})
        self.write(self.root / "event.json", self.event)

    def call(self, record=False):
        return assess_event(self.root / "policy.json", self.root / "event.json", self.inbox, self.ledger, ingress_key=self.key_path, record=record)

    def test_validation_does_not_write_or_authorize_execution(self):
        result = self.call()
        self.assertEqual(result["status"], "VALIDATED_NOT_RECORDED")
        self.assertFalse(result["execution_authorized"])
        self.assertFalse(self.ledger.exists())

    def test_admitted_record_selects_only_declared_task_and_deduplicates(self):
        result = self.call(record=True)
        self.assertEqual(result["eligible_task_ids"], ["evaluate-reference"])
        self.assertFalse(result["execution_authorized"])
        self.assertTrue(self.call(record=True)["duplicate_event"])
        self.assertEqual(len(list((self.ledger / "accepted").glob("*.json"))), 1)

    def test_forged_authority_is_not_accepted(self):
        self.event["reviewer_id"] = "SELF_DECLARED_EXPERT"
        self.save()
        with self.assertRaisesRegex(ValueError, "operator-pinned"):
            self.call()

    def test_authority_registry_tamper_is_not_accepted(self):
        (self.root / "registry.json").write_text('{}')
        with self.assertRaisesRegex(ValueError, "binding changed"):
            self.call()

    def test_artifact_self_rehash_cannot_change_frozen_source(self):
        self.artifact["source_sha256"] = "b" * 64
        self.save()
        with self.assertRaisesRegex(ValueError, "unbound"):
            self.call()

    def test_partial_or_blank_reference_cannot_unblock(self):
        self.artifact["annotations"] = [{"id": "anchor-1", "decision": "MATCH"}]
        self.save()
        with self.assertRaisesRegex(ValueError, "exact frozen roster"):
            self.call()

    def test_fixture_cannot_be_promoted_to_production(self):
        self.policy["mode"] = self.registry["mode"] = "production"
        self.save()
        with self.assertRaisesRegex(ValueError, "Generated evidence"):
            self.call()

    def test_events_cannot_supply_commands(self):
        self.event["command"] = ["anything"]
        self.save()
        with self.assertRaisesRegex(ValueError, "cannot supply commands"):
            self.call()

    def test_draft_and_exposed_reference_rejected_when_blinding_required(self):
        self.artifact["exposure_status"] = "SAW_PROPOSALS"
        self.save()
        with self.assertRaisesRegex(ValueError, "exposure"):
            self.call()

    def test_inbox_path_escape_is_rejected(self):
        self.event["artifact"]["path"] = "../registry.json"
        self.event["signature"] = ingress_signature(self.key, {k: v for k, v in self.event.items() if k != "signature"})
        self.write(self.root / "event.json", self.event)
        with self.assertRaisesRegex(ValueError, "escapes"):
            self.call()

    def test_changed_recorded_event_is_preserved_and_rejected(self):
        self.call(record=True)
        self.artifact["annotations"][0]["decision"] = "NONE"
        self.save()
        with self.assertRaisesRegex(ValueError, "event ID was changed"):
            self.call(record=True)

    def test_disagreement_requires_adjudication(self):
        self.policy["bindings"]["CASE"]["required_reviewers"] = 2
        second = copy.deepcopy(self.registry["reviewers"][0])
        second["id"] = "GENERATED_REVIEWER_2"
        self.registry["reviewers"].append(second)
        self.save()
        self.assertFalse(self.call(record=True)["eligible_task_ids"])
        self.event["event_id"] = "event-2"
        self.event["reviewer_id"] = self.artifact["reviewer_id"] = second["id"]
        self.artifact["annotations"][0]["decision"] = "NONE"
        self.save()
        result = self.call(record=True)
        self.assertFalse(result["eligible_task_ids"])
        self.assertEqual(result["blocked_triggers"][0]["reasons"][0]["reason"], "NEEDS_ADJUDICATION")

    def test_existing_reviewer_cannot_be_impersonated_by_unsigned_rewrite(self):
        self.artifact["annotations"][0]["decision"] = "NONE"
        self.event["artifact"]["sha256"] = self.write(self.inbox / "labels.json", self.artifact)
        self.write(self.root / "event.json", self.event)
        with self.assertRaisesRegex(ValueError, "authenticated ingress"):
            self.call(record=True)

    def test_inserted_ledger_entry_cannot_manufacture_reviewer_quorum(self):
        self.policy["bindings"]["CASE"]["required_reviewers"] = 2
        self.save()
        result = self.call(record=True)
        self.assertFalse(result["eligible_task_ids"])
        path = next((self.ledger / "accepted").glob("*.json"))
        forged = json.loads(path.read_text())
        forged["assessment"]["reviewer_id"] = "FORGED_NOT_IN_REGISTRY"
        self.write(self.ledger / "accepted" / ("b"*64 + ".json"), forged)
        with self.assertRaisesRegex(ValueError, "authentication failed"):
            self.call(record=True)

    def test_authenticated_receipt_cannot_be_renamed_to_make_duplicate_quorum(self):
        self.call(record=True)
        path = next((self.ledger / "accepted").glob("*.json"))
        (self.ledger / "accepted" / ("b"*64 + ".json")).write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, "filename changed"):
            self.call(record=True)

    def test_missing_authenticated_ingress_stays_unconfigured(self):
        with self.assertRaisesRegex(ValueError, "not configured"):
            assess_event(self.root / "policy.json", self.root / "event.json", self.inbox, self.ledger, record=True)

    def test_empty_trigger_cannot_unblock_a_task(self):
        self.policy["triggers"][0]["scope_ids"] = []
        self.save()
        with self.assertRaisesRegex(ValueError, "nonempty"):
            self.call(record=True)


if __name__ == "__main__":
    unittest.main()
