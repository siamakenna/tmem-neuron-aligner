"""Finite authenticated-evidence dispatch into an already reviewed queue.

No daemon, network client, new approval, manifest edit or automatic retry is
provided. Dry runs validate evidence without recording it or claiming quorum.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re

from tools.durable_queue.evidence import assess_event
from tools.durable_queue.queue import Queue, canonical_sha256, load_manifest

SHA = re.compile(r"[a-f0-9]{64}\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")


def _read(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Missing or oversized continuation metadata")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate continuation metadata key")
            result[key] = value
        return result
    data = path.read_bytes()
    value = json.loads(data, object_pairs_hook=unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite metadata")))
    if not isinstance(value, dict):
        raise ValueError("Continuation metadata must be an object")
    return value, hashlib.sha256(data).hexdigest()


def _path(base, value):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("An explicit continuation path is required")
    path = Path(value)
    return (path if path.is_absolute() else base / path).resolve()


def _pin(base, spec):
    if not isinstance(spec, dict) or set(spec) != {"path", "sha256"} or not SHA.fullmatch(str(spec["sha256"])):
        raise ValueError("An exact continuation path/hash pin is required")
    path = _path(base, spec["path"])
    value, digest = _read(path)
    if digest != spec["sha256"]:
        raise ValueError("Pinned continuation input changed")
    return path, value


def _exclusive(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        import os
        os.fsync(stream.fileno())


def advance(config_path, event_path, *, ingress_key, execute=False, config_sha256=None):
    """Run only event-affected, eligible, predeclared tasks at most once.

    ``config_sha256`` must be supplied independently by the operator for an
    execution request. Incoming evidence never provides that configuration,
    executable argv or scientific admission. Blocked backlog descriptions are
    retained; a separately reviewed executable manifest governs dispatch.
    """
    config_path = Path(config_path).resolve()
    config, digest = _read(config_path)
    fields = {"schema", "backlog", "policy", "manifest", "source_revision", "task_ids",
              "inbox", "evidence_ledger", "run_root", "admissions"}
    if set(config) != fields or config["schema"] != "tmem.continuation.v1":
        raise ValueError("Unknown or missing continuation configuration fields")
    if execute and (not SHA.fullmatch(str(config_sha256)) or config_sha256 != digest):
        raise ValueError("Execution requires the exact operator-reviewed configuration SHA")
    base = config_path.parent
    backlog_path, backlog = _pin(base, config["backlog"])
    policy_path, policy = _pin(base, config["policy"])
    manifest_path, _ = _pin(base, config["manifest"])
    manifest = load_manifest(manifest_path)
    if config["source_revision"] != manifest.get("source_revision") or not config["source_revision"]:
        raise ValueError("Continuation source revision does not match the reviewed manifest")
    ids = config["task_ids"]
    if (not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not IDENTIFIER.fullmatch(x) for x in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Explicit unique continuation task IDs are required")
    if backlog.get("schema_version") != 1 or not isinstance(backlog.get("tasks"), list):
        raise ValueError("Unsupported pinned backlog")
    backlog_ids = [item.get("id") for item in backlog["tasks"] if isinstance(item, dict)]
    tasks = {task["id"]: task for task in manifest["tasks"]}
    if len(backlog_ids) != len(backlog["tasks"]) or len(set(backlog_ids)) != len(backlog_ids):
        raise ValueError("Pinned backlog has invalid or duplicate task IDs")
    if any(task not in tasks or task not in backlog_ids for task in ids):
        raise ValueError("Continuation task must exist in both reviewed manifest and backlog")
    triggers = policy.get("triggers")
    if not isinstance(triggers, list) or any(not isinstance(t, dict) or t.get("task_id") not in ids for t in triggers):
        raise ValueError("Evidence policy targets an undeclared continuation task")
    if not isinstance(config["admissions"], dict) or set(config["admissions"]) - set(ids):
        raise ValueError("Admissions may cover only declared continuation tasks")
    admission_pins = {task: _pin(base, spec) for task, spec in config["admissions"].items()}
    admissions = {task: pin[1] for task, pin in admission_pins.items()}
    inbox = _path(base, config["inbox"])
    ledger = _path(base, config["evidence_ledger"])
    root = _path(base, config["run_root"])
    directories = [root, ledger, inbox]
    if any(a.is_relative_to(b) or b.is_relative_to(a) for i, a in enumerate(directories) for b in directories[i+1:]):
        raise ValueError("Inbox, evidence ledger and continuation run root must not overlap")
    controls = [config_path, backlog_path, policy_path, manifest_path] + [pin[0] for pin in admission_pins.values()]
    if any(path.is_relative_to(inbox) for path in controls):
        raise ValueError("Continuation control files must not be in the writable event inbox")
    if Path(ingress_key).resolve().is_relative_to(root):
        raise ValueError("Private ingress key must remain outside the continuation run root")
    if not execute:
        evidence = assess_event(policy_path, event_path, inbox, ledger, ingress_key=ingress_key, record=False)
        return {"schema": "tmem.continuation.result.v1", "status": "DRY_RUN", "executed": False,
                "config_sha256": digest, "evidence_status": evidence["status"],
                "candidate_task_ids": ids, "eligible_task_ids": [], "tasks": {},
                "reason": "Evidence validated without recording; quorum/dispatch not claimed"}
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".continuation.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another finite continuation holds this run lock") from exc
        binding_path = root / "CONFIG_BINDING.json"
        binding = {"schema": "tmem.continuation.binding.v1", "config_sha256": digest}
        if binding_path.exists():
            if _read(binding_path)[0] != binding:
                raise ValueError("Bound continuation configuration changed; preserve this run")
        else:
            _exclusive(binding_path, binding)
        evidence = assess_event(policy_path, event_path, inbox, ledger, ingress_key=ingress_key, record=True)
        affected = {t["task_id"] for t in triggers if evidence["scope_id"] in t["scope_ids"]}
        selected = set(evidence["eligible_task_ids"]) & affected
        if selected - set(ids):
            raise ValueError("Evidence selected an unknown continuation task")
        queue = Queue(manifest_path, root / "queue")
        status = queue.status()
        if status["invalidated"]:
            raise ValueError("Queue bindings or successful outputs were invalidated")
        key = canonical_sha256({"event_sha256": evidence["event_sha256"], "selected": sorted(selected),
                                "blocked_triggers": evidence["blocked_triggers"]})
        receipts = root / "events"
        receipts.mkdir(exist_ok=True)
        receipt_path = receipts / (key + ".json")
        if receipt_path.exists():
            prior = _read(receipt_path)[0]
            expected_states = {task: ("NEEDS_REVIEWED_MANIFEST" if tasks[task]["state"].startswith("BLOCKED_")
                                      else status["tasks"][task]["status"]) for task in selected}
            expected = ("NEEDS_REVIEWED_MANIFEST" if "NEEDS_REVIEWED_MANIFEST" in expected_states.values()
                        else "COMPLETE" if selected and all(state == "SUCCEEDED" for state in expected_states.values())
                        else "INCOMPLETE" if selected else "WAITING_EVIDENCE")
            if (prior.get("schema") != "tmem.continuation.result.v1" or prior.get("config_sha256") != digest
                    or prior.get("event_sha256") != evidence["event_sha256"] or prior.get("scope_id") != evidence["scope_id"]
                    or prior.get("status") != expected or prior.get("scientific_authorization_created") is not False
                    or type(prior.get("automatic_retries")) is not int or prior["automatic_retries"] != 0
                    or set(prior.get("tasks", {})) != selected
                    or any(status["tasks"][task]["status"] != prior["tasks"][task].get("queue_status")
                           or expected_states[task] != prior["tasks"][task].get("continuation_status")
                           or len(status["tasks"][task]["attempts"]) != prior["tasks"][task].get("attempts")
                           for task in selected)):
                raise ValueError("Prior continuation receipt differs from the bound queue state")
            return dict(prior, reused=True, executed=False)
        results, pending = {}, set(selected)
        while pending:
            ready = sorted(task for task in pending if not (set(tasks[task]["dependencies"]) & pending))
            if not ready:
                raise ValueError("Continuation dependency ordering is invalid")
            for task_id in ready:
                current = queue.status()["tasks"][task_id]
                if tasks[task_id]["state"].startswith("BLOCKED_"):
                    item = dict(current, executed=False, continuation_status="NEEDS_REVIEWED_MANIFEST")
                elif current["attempts"] and current["status"] != "SUCCEEDED":
                    item = dict(current, executed=False, retry_eligible=False, continuation_resume_stop=True)
                else:
                    item = queue.run(task_id, execute=True, admission=admissions.get(task_id))
                results[task_id] = {"queue_status": item["status"], "executed": item.get("executed", False),
                                    "reused": item.get("reused", False), "reason": item.get("reason", ""),
                                    "attempts": len(item["attempts"]),
                                    "continuation_status": item.get("continuation_status", item["status"])}
                pending.remove(task_id)
        complete = bool(results) and all(item["queue_status"] == "SUCCEEDED" for item in results.values())
        state = "COMPLETE" if complete else "INCOMPLETE" if results else "WAITING_EVIDENCE"
        if any(item["continuation_status"] == "NEEDS_REVIEWED_MANIFEST" for item in results.values()):
            state = "NEEDS_REVIEWED_MANIFEST"
        result = {"schema": "tmem.continuation.result.v1", "status": state,
                  "config_sha256": digest, "event_sha256": evidence["event_sha256"],
                  "scope_id": evidence["scope_id"], "eligible_task_ids": sorted(selected),
                  "blocked_triggers": evidence["blocked_triggers"], "tasks": results,
                  "executed": any(item["executed"] for item in results.values()),
                  "scientific_authorization_created": False, "automatic_retries": 0}
        _exclusive(receipt_path, result)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config")
    parser.add_argument("event")
    parser.add_argument("--ingress-key", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--config-sha256")
    args = parser.parse_args(argv)
    result = advance(args.config, args.event, ingress_key=args.ingress_key,
                     execute=args.execute, config_sha256=args.config_sha256)
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result["status"] in {"COMPLETE", "DRY_RUN", "WAITING_EVIDENCE"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
