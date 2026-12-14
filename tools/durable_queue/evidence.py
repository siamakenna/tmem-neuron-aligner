"""Admit source-bound records/reference metadata without granting execution rights.

All files are small metadata documents. No image readers, scheduler clients,
network clients or biological inference are invoked here.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
from typing import Any

MAX_METADATA_BYTES = 8 * 1024 * 1024
HEX = re.compile(r"^[0-9a-f]{64}$")
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def ingress_signature(key: bytes, event_without_signature: dict) -> str:
    """Trusted ingress signs only after verifying the actual submitter/artifact."""
    return hmac.new(key, b"tmem.evidence.event.v1:" + canonical_sha256(event_without_signature).encode(), hashlib.sha256).hexdigest()


def _signed(key: bytes, value: dict) -> dict:
    signature = hmac.new(key, b"tmem.evidence.receipt.v1:" + canonical_sha256(value).encode(), hashlib.sha256).hexdigest()
    return {"assessment": value, "hmac_sha256": signature}


def _verified_receipt(key: bytes, path: Path) -> dict:
    value, _ = _read(path)
    if set(value) != {"assessment", "hmac_sha256"} or not isinstance(value["assessment"], dict):
        raise ValueError("Unauthenticated evidence ledger receipt")
    expected = _signed(key, value["assessment"])["hmac_sha256"]
    if not hmac.compare_digest(str(value["hmac_sha256"]), expected):
        raise ValueError("Evidence ledger receipt authentication failed")
    return value["assessment"]


def _read(path: Path) -> tuple[dict, str]:
    if not path.is_file() or path.stat().st_size > MAX_METADATA_BYTES:
        raise ValueError("Missing or oversized metadata document")
    data = path.read_bytes()
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate metadata key")
            value[key] = item
        return value
    value = json.loads(data, object_pairs_hook=unique,
                       parse_constant=lambda x: (_ for _ in ()).throw(ValueError("Nonfinite JSON")))
    if not isinstance(value, dict):
        raise ValueError("Metadata must be a JSON object")
    return value, hashlib.sha256(data).hexdigest()


def _inside(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("A relative metadata path is required")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Metadata path escapes its approved directory")
    return path


def _pinned(root: Path, spec: dict) -> tuple[dict, str]:
    if set(spec) != {"path", "sha256"} or not HEX.fullmatch(str(spec["sha256"])):
        raise ValueError("An exact metadata path/hash binding is required")
    value, sha = _read(_inside(root, spec["path"]))
    if sha != spec["sha256"]:
        raise ValueError("Metadata binding changed")
    return value, sha


def _write_exclusive(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def assess_event(policy_path: str | Path, event_path: str | Path, inbox: str | Path,
                 ledger: str | Path, *, ingress_key: str | Path | None = None, record: bool = False) -> dict:
    """Validate an event against operator-pinned authority and case bindings.

    ELIGIBLE_EVIDENCE means the declared metadata contract passed. It does not
    independently verify the person's qualifications or create permission to run
    a scientific task. The registry itself is approved outside this consumer.
    """
    policy_path, event_path = Path(policy_path).resolve(), Path(event_path).resolve()
    inbox, ledger = Path(inbox).resolve(), Path(ledger).resolve()
    policy, policy_sha = _read(policy_path)
    if set(policy) != {"schema", "mode", "registry", "bindings", "triggers", "ingress_key_sha256"}:
        raise ValueError("Unknown or missing evidence-policy fields")
    if policy["schema"] != "tmem.evidence.policy.v1" or policy["mode"] not in {"production", "generated_fixture"}:
        raise ValueError("Unsupported evidence policy")
    if ingress_key is None:
        raise ValueError("Authenticated ingress is not configured; event cannot assert reviewer identity")
    key_path = Path(ingress_key).resolve()
    if key_path.is_relative_to(inbox) or key_path.is_relative_to(ledger) or not key_path.is_file() or key_path.stat().st_size > 4096:
        raise ValueError("Ingress key must be private and outside the writable inbox/ledger")
    secret = key_path.read_bytes()
    if (len(secret) < 32 or not HEX.fullmatch(str(policy["ingress_key_sha256"]))
            or hashlib.sha256(secret).hexdigest() != policy["ingress_key_sha256"]):
        raise ValueError("Authenticated ingress key does not match the operator policy")
    registry, registry_sha = _pinned(policy_path.parent, policy["registry"])
    if registry.get("schema") != "tmem.reviewer.registry.v1" or registry.get("mode") != policy["mode"]:
        raise ValueError("Authority registry mode does not match policy")
    if not isinstance(policy["bindings"], dict) or not isinstance(policy["triggers"], list):
        raise ValueError("Bindings and trigger declarations must be explicit")
    task_ids = set()
    for trigger in policy["triggers"]:
        if (not isinstance(trigger, dict) or set(trigger) != {"task_id", "scope_ids"}
                or not IDENTIFIER.fullmatch(str(trigger["task_id"])) or trigger["task_id"] in task_ids):
            raise ValueError("Trigger maps may select only unique declared task IDs, never commands")
        scopes = trigger["scope_ids"]
        if (not isinstance(scopes, list) or not scopes or any(not isinstance(x, str) for x in scopes)
                or len(set(scopes)) != len(scopes) or any(x not in policy["bindings"] for x in scopes)):
            raise ValueError("Triggers require nonempty unique known evidence scopes")
        task_ids.add(trigger["task_id"])
    reviewers = registry.get("reviewers")
    if not isinstance(reviewers, list) or len({r.get("id") for r in reviewers}) != len(reviewers):
        raise ValueError("Authority registry must contain unique reviewer identifiers")
    event, event_sha = _read(event_path)
    required = {"schema", "event_id", "kind", "scope_id", "reviewer_id", "source_sha256", "artifact", "fixture", "signature"}
    if set(event) != required or event["schema"] != "tmem.evidence.event.v1":
        raise ValueError("Unknown or missing event fields; events cannot supply commands or approval")
    unsigned = {k: v for k, v in event.items() if k != "signature"}
    if not HEX.fullmatch(str(event["signature"])) or not hmac.compare_digest(event["signature"], ingress_signature(secret, unsigned)):
        raise ValueError("Event lacks authenticated ingress; reviewer identity cannot be self-declared")
    if not IDENTIFIER.fullmatch(str(event["event_id"])) or not IDENTIFIER.fullmatch(str(event["scope_id"])):
        raise ValueError("Unsafe event or scope identifier")
    if event["kind"] not in {"records", "reference"} or type(event["fixture"]) is not bool:
        raise ValueError("Invalid evidence kind or fixture declaration")
    if event["fixture"] != (policy["mode"] == "generated_fixture"):
        raise ValueError("Generated evidence cannot be admitted as production reference")
    binding = policy["bindings"].get(event["scope_id"])
    if not isinstance(binding, dict) or binding.get("kind") != event["kind"]:
        raise ValueError("Evidence scope is not in the frozen policy")
    if not HEX.fullmatch(str(binding.get("source_sha256"))) or event["source_sha256"] != binding["source_sha256"]:
        raise ValueError("Evidence source differs from the frozen case")
    matches = [r for r in reviewers if r.get("id") == event["reviewer_id"]]
    if len(matches) != 1:
        raise ValueError("Reviewer/custodian is not in the operator-pinned registry")
    person = matches[0]
    if (person.get("approved") is not True or not person.get("authority_reference")
            or event["kind"] not in person.get("roles", [])
            or event["scope_id"] not in person.get("scopes", [])):
        raise ValueError("Reviewer/custodian lacks approved authority for this scope")
    if event["kind"] == "reference" and person.get("independent") is not True:
        raise ValueError("Independent reference review is required for this scope")
    artifact, artifact_sha = _pinned(inbox, event["artifact"])
    if artifact.get("scope_id") != event["scope_id"] or artifact.get("reviewer_id") != person["id"]:
        raise ValueError("Artifact scope/reviewer does not match its event")
    if artifact.get("source_sha256") != binding["source_sha256"] or artifact.get("status") != "FINAL":
        raise ValueError("Draft or unbound evidence cannot unblock a task")
    if artifact.get("fixture") is not event["fixture"]:
        raise ValueError("Artifact fixture declaration does not match event")
    if event["kind"] == "reference":
        rows = artifact.get("annotations")
        expected = binding.get("required_ids")
        allowed = binding.get("allowed_decisions")
        if not isinstance(expected, list) or not expected or len(set(expected)) != len(expected):
            raise ValueError("An explicit unique annotation roster is required")
        if not isinstance(rows, list) or len(rows) != len(expected) or {x.get("id") for x in rows} != set(expected):
            raise ValueError("Reference annotations do not cover the exact frozen roster")
        if not isinstance(allowed, list) or not allowed or any(x.get("decision") not in allowed for x in rows):
            raise ValueError("Unassigned or unsupported reference decision")
        if not artifact.get("exposure_status") or artifact.get("exposure_status") not in binding.get("allowed_exposure_states", []):
            raise ValueError("Reference exposure history is missing or inadmissible")
        annotations = {x["id"]: x["decision"] for x in rows}
    else:
        fields = artifact.get("records")
        required_fields = binding.get("required_fields")
        if not isinstance(fields, dict) or not isinstance(required_fields, list) or not required_fields:
            raise ValueError("An explicit record schema and record values are required")
        if any(k not in fields or fields[k] in [None, "", "UNKNOWN", "UNCONFIRMED"] for k in required_fields):
            raise ValueError("Required authoritative records remain unresolved")
        annotations = fields
    key = canonical_sha256({"scope_id": event["scope_id"], "reviewer_id": person["id"],
                            "artifact_sha256": artifact_sha, "policy_sha256": policy_sha})
    result = {"schema": "tmem.evidence.assessment.v1", "status": "ELIGIBLE_EVIDENCE",
              "event_id": event["event_id"], "event_sha256": event_sha, "evidence_key": key,
              "policy_sha256": policy_sha, "registry_sha256": registry_sha,
              "scope_id": event["scope_id"], "reviewer_id": person["id"],
              "artifact_sha256": artifact_sha, "source_sha256": event["source_sha256"],
              "annotations": annotations, "fixture": event["fixture"],
              "execution_authorized": False, "eligible_task_ids": [], "blocked_triggers": []}
    if not record:
        result["status"] = "VALIDATED_NOT_RECORDED"
        return result
    ledger.mkdir(parents=True, exist_ok=True)
    lock = ledger / ".ingest-lock"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("Another evidence consumer holds the ledger lock; inspect before retrying") from exc
    try:
        accepted = ledger / "accepted"
        events = ledger / "events"
        accepted.mkdir(exist_ok=True)
        events.mkdir(exist_ok=True)
        event_receipt = events / (event["event_id"] + ".json")
        if event_receipt.exists():
            prior = _verified_receipt(secret, event_receipt)
            if prior.get("event_sha256") != event_sha or prior.get("policy_sha256") != policy_sha:
                raise ValueError("Previously recorded event ID was changed; prior receipt preserved")
            result["duplicate_event"] = True
        old = list(accepted.glob("*.json"))
        documents = [_verified_receipt(secret, p) for p in old]
        for path, prior in zip(old, documents):
            if prior.get("policy_sha256") != policy_sha:
                raise ValueError("Use a new evidence ledger when the frozen policy changes")
            expected_key = canonical_sha256({"scope_id": prior["scope_id"], "reviewer_id": prior["reviewer_id"],
                                            "artifact_sha256": prior["artifact_sha256"], "policy_sha256": policy_sha})
            if prior.get("evidence_key") != expected_key or path.stem != expected_key:
                raise ValueError("Evidence receipt identity or filename changed")
        duplicates = [x for x in documents if x.get("evidence_key") == key]
        if duplicates:
            result["duplicate_evidence"] = True
        else:
            documents.append(result)
        for trigger in policy["triggers"]:
            if set(trigger) != {"task_id", "scope_ids"} or not IDENTIFIER.fullmatch(str(trigger["task_id"])):
                raise ValueError("Trigger maps may select only declared task IDs, never commands")
            reasons = []
            for scope in trigger["scope_ids"]:
                if scope not in policy["bindings"]:
                    raise ValueError("Trigger refers to unknown evidence scope")
                needed = policy["bindings"][scope].get("required_reviewers", 1)
                if type(needed) is not int or needed < 1:
                    raise ValueError("Positive reviewer count required")
                candidates = [x for x in documents if x["scope_id"] == scope]
                if len({x["reviewer_id"] for x in candidates}) < needed:
                    reasons.append({"scope_id": scope, "reason": "MISSING_REQUIRED_REVIEW"})
                elif len({canonical_sha256(x["annotations"]) for x in candidates}) > 1:
                    reasons.append({"scope_id": scope, "reason": "NEEDS_ADJUDICATION"})
            if reasons:
                result["blocked_triggers"].append({"task_id": trigger["task_id"], "reasons": reasons})
            else:
                result["eligible_task_ids"].append(trigger["task_id"])
        if not duplicates:
            _write_exclusive(accepted / (result["evidence_key"] + ".json"), _signed(secret, result))
        if not event_receipt.exists():
            _write_exclusive(event_receipt, _signed(secret, {"event_sha256": event_sha, "policy_sha256": policy_sha,
                                             "evidence_key": result["evidence_key"], "execution_authorized": False}))
        return result
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.rmdir()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--inbox", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--ingress-key", required=True, help="Private authenticated-ingress key file outside inbox/ledger; never commit or upload")
    parser.add_argument("--record", action="store_true", help="Record admitted metadata; never executes an analysis")
    args = parser.parse_args(argv)
    result = assess_event(args.policy, args.event, args.inbox, args.ledger, ingress_key=args.ingress_key, record=args.record)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
